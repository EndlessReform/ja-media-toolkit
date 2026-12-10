"""Hermetic FastAPI forced-alignment adapter for Cohere Transcribe 2.0.

Implements the HTTP contract expected by ``ja_media_inference``'s
``ForcedAlignmentAdapterClient`` (``/healthz``, ``/audio/cache``, ``/align``,
``/align/batch``, ``/align/distributions``), running
``CohereLabs/cohere-transcribe-2.0`` in encoder-only forced-alignment mode on
the local CUDA GPU.
"""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from contextlib import ExitStack
import os
from pathlib import Path
import subprocess
from threading import Lock
import time
from typing import Any

from fastapi import FastAPI, HTTPException
import torch
from transformers import AutoModelForSpeechSeq2Seq, AutoProcessor

from audio_cache import AudioCache, decode_crop_file, decoded_crop, probe_audio_duration_s
from batching import (
    concat_alignment_logits,
    iter_chunk_slices,
    pad_and_concat_features,
    slice_alignment_logits,
)
from contracts import (
    AlignmentDistributionsResponse,
    AlignmentRequest,
    AlignmentResponse,
    AlignmentTokenRequest,
    AudioCacheRequest,
    AudioCacheResponse,
    BatchAlignmentRequest,
    BatchAlignmentResponse,
    HealthResponse,
    TokenAlignmentResponse,
)
from ctc_posteriors import encode_rows_fp16_zlib, extract_cohere_distributions
from span_mapping import map_chunks_to_tokens

MODEL_ID = os.environ.get("COHERE_MODEL_ID", "CohereLabs/cohere-transcribe-2.0")
DEFAULT_MAX_BATCH_CHUNKS = int(os.environ.get("COHERE_MAX_BATCH_CHUNKS", "128"))


class CohereForcedAligner:
    """Encoder-only Cohere Transcribe 2.0 forced aligner with batch support."""

    def __init__(self, model_id: str = MODEL_ID) -> None:
        self.model_id = model_id
        self._lock = Lock()
        self.processor = AutoProcessor.from_pretrained(model_id)
        self.model = AutoModelForSpeechSeq2Seq.from_pretrained(
            model_id, dtype=torch.bfloat16, device_map="cuda"
        )
        self.model.eval()

    def _prepare_item(
        self, audio_path: Path, tokens: list[AlignmentTokenRequest]
    ) -> dict[str, Any]:
        full_text = "".join(tok.text for tok in tokens)
        words, labels, _repeats = self.processor._alignment_targets(full_text, "ja")
        piece_offsets: list[tuple[int, int]] | None = None
        try:
            encoded = self.processor.tokenizer(
                full_text, add_special_tokens=False, return_offsets_mapping=True
            )
            piece_offsets = [
                (int(start), int(end)) for start, end in encoded["offset_mapping"]
            ]
        except (KeyError, NotImplementedError, TypeError, ValueError):
            piece_offsets = None
        inputs = self.processor.apply_transcription_request(
            str(audio_path), language="ja"
        )
        return {
            "tokens": tokens,
            "full_text": full_text,
            "words": words,
            "labels": labels,
            "piece_offsets": piece_offsets,
            "inputs": inputs,
        }

    def _run_encoder_subbatches(
        self,
        features: torch.Tensor,
        attention_mask: torch.Tensor,
        *,
        max_chunks: int,
    ) -> tuple[Any, float, int]:
        total_chunks = int(features.shape[0])
        outputs: list[Any] = []
        passes = 0
        with self._lock, torch.inference_mode():
            enc_t0 = time.perf_counter()
            for start, end in iter_chunk_slices(total_chunks, max_chunks):
                sub_feat = features[start:end].to(self.model.device, dtype=self.model.dtype)
                sub_mask = attention_mask[start:end].to(self.model.device)
                enc_out = self.model.model.encoder(
                    sub_feat, attention_mask=sub_mask, output_hidden_states=True
                )
                outputs.append(self.model.get_alignment_logits(enc_out, sub_feat, sub_mask))
                passes += 1
            if torch.cuda.is_available():
                torch.cuda.synchronize()
            enc_s = time.perf_counter() - enc_t0
        return concat_alignment_logits(outputs), enc_s, passes

    def _finalize_item(
        self,
        prepared: dict[str, Any],
        alignment_logits: Any,
        attention_mask: torch.Tensor,
        *,
        include_distributions: bool = False,
    ) -> tuple[list[TokenAlignmentResponse], dict[str, float | int], Any | None]:
        align_t0 = time.perf_counter()
        result = self.processor.align_word_timestamps(
            prepared["full_text"],
            alignment_logits,
            attention_mask,
            language="ja",
            audio_chunk_index=prepared["inputs"]["audio_chunk_index"],
        )
        align_s = time.perf_counter() - align_t0
        chunks: list[dict[str, Any]] = result["chunks"]
        alignment_error = result.get("alignment_error")
        mapped = map_chunks_to_tokens(
            token_texts=[tok.text for tok in prepared["tokens"]],
            token_group_ids=[tok.group_id for tok in prepared["tokens"]],
            words=prepared["words"],
            chunks=chunks,
            piece_offsets=prepared["piece_offsets"],
        )
        responses: list[TokenAlignmentResponse] = []
        for tok, timing in zip(prepared["tokens"], mapped, strict=True):
            meta: dict[str, Any] = {"cohere_subtokens": timing.cohere_subtokens}
            if timing.cohere_dropped:
                meta["cohere_dropped"] = True
            if alignment_error:
                meta["alignment_error"] = alignment_error
            responses.append(
                TokenAlignmentResponse(
                    token_id=tok.id, start_s=timing.start_s, end_s=timing.end_s, metadata=meta
                )
            )
        rows_fp16 = None
        post_s = 0.0
        if include_distributions:
            post_t0 = time.perf_counter()
            rows_fp16 = extract_cohere_distributions(
                processor=self.processor,
                alignment_logits=alignment_logits,
                attention_mask=attention_mask,
                words=prepared["words"],
                labels=prepared["labels"],
                mapped_timings=mapped,
            )
            post_s = time.perf_counter() - post_t0
        profile: dict[str, float | int] = {
            "cohere_align_s": align_s,
            "cohere_chunks": len(chunks),
            "cohere_unaligned": len(result.get("unaligned_words", [])),
        }
        if include_distributions:
            profile["cohere_posteriors_s"] = post_s
        return responses, profile, rows_fp16

    def align_tokens(
        self,
        *,
        audio_path: Path,
        tokens: list[AlignmentTokenRequest],
        include_distributions: bool = False,
    ) -> tuple[list[TokenAlignmentResponse], dict[str, float | int], Any | None]:
        t0 = time.perf_counter()
        prepared = self._prepare_item(audio_path, tokens)
        inputs = prepared["inputs"]
        logits, enc_s, _passes = self._run_encoder_subbatches(
            inputs["input_features"],
            inputs["attention_mask"],
            max_chunks=max(1, int(inputs["input_features"].shape[0])),
        )
        mask = inputs["attention_mask"].to(self.model.device)
        responses, item_profile, rows_fp16 = self._finalize_item(
            prepared, logits, mask, include_distributions=include_distributions
        )
        profile = {"cohere_encoder_s": enc_s, **item_profile, "cohere_total_s": time.perf_counter() - t0}
        return responses, profile, rows_fp16

    def align_tokens_batch(
        self,
        items: list[tuple[Path, list[AlignmentTokenRequest]]],
        *,
        max_chunks_per_forward: int | None = None,
    ) -> tuple[list[tuple[list[TokenAlignmentResponse], dict[str, float | int]]], dict[str, float | int]]:
        t0 = time.perf_counter()
        prepared_items = [self._prepare_item(path, toks) for path, toks in items]
        batched_feat, batched_mask, slices = pad_and_concat_features(
            [p["inputs"]["input_features"] for p in prepared_items],
            [p["inputs"]["attention_mask"] for p in prepared_items],
        )
        total_chunks = int(batched_feat.shape[0])
        max_chunks = max_chunks_per_forward or DEFAULT_MAX_BATCH_CHUNKS
        logits, enc_s, passes = self._run_encoder_subbatches(
            batched_feat, batched_mask, max_chunks=max_chunks
        )
        results: list[tuple[list[TokenAlignmentResponse], dict[str, float | int]]] = []
        align_total_s = 0.0
        for prepared, (start, end) in zip(prepared_items, slices, strict=True):
            item_logits = slice_alignment_logits(
                logits, start=start, end=end, total_chunks=total_chunks
            )
            item_mask = batched_mask[start:end].to(self.model.device)
            responses, item_profile, _ = self._finalize_item(prepared, item_logits, item_mask)
            align_total_s += float(item_profile["cohere_align_s"])
            results.append((responses, item_profile))
        batch_profile: dict[str, float | int] = {
            "batch_items": len(items),
            "batch_total_chunks": total_chunks,
            "batch_max_chunks_per_forward": max_chunks,
            "batch_forward_passes": passes,
            "cohere_encoder_s": enc_s,
            "cohere_align_s": align_total_s,
            "cohere_total_s": time.perf_counter() - t0,
        }
        return results, batch_profile


def create_configured_app() -> FastAPI:
    data_config = Path(
        os.environ.get("JA_MEDIA_DATA_CONFIG", "../../packages/data/config.dev.toml")
    )
    cache_dir = Path(os.environ.get("ALIGNER_AUDIO_CACHE_DIR", "/tmp/cohere-audio-cache"))
    cache = AudioCache(root=cache_dir, data_config_path=data_config)
    aligner = CohereForcedAligner()
    app = FastAPI(title="Cohere Transcribe 2.0 forced-alignment adapter", version="0.2.0")

    @app.get("/healthz", response_model=HealthResponse)
    def health() -> HealthResponse:
        return HealthResponse(
            status="ok",
            vllm_base_url=f"local-cuda:{aligner.model_id}",
            audio_cache_dir=str(cache.root),
        )

    @app.post("/audio/cache", response_model=AudioCacheResponse)
    def cache_audio(request: AudioCacheRequest) -> AudioCacheResponse:
        try:
            path, audio_id, already_cached = cache.ensure(request)
        except ValueError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc
        except (OSError, RuntimeError) as exc:
            raise HTTPException(status_code=502, detail=str(exc)) from exc
        return AudioCacheResponse(
            audio_id=audio_id,
            cached=already_cached,
            byte_count=path.stat().st_size,
            duration_s=probe_audio_duration_s(path),
        )

    @app.post("/align", response_model=AlignmentResponse)
    def align(request: AlignmentRequest) -> AlignmentResponse:
        started = time.perf_counter()
        try:
            source = cache.resolve(request.audio_id)
            decode_t0 = time.perf_counter()
            with decoded_crop(source, start_s=request.crop_start_s, end_s=request.crop_end_s) as crop:
                decode_s = time.perf_counter() - decode_t0
                alignments, profile, _ = aligner.align_tokens(audio_path=crop, tokens=request.tokens)
        except FileNotFoundError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        except (OSError, RuntimeError, subprocess.CalledProcessError) as exc:
            raise HTTPException(status_code=502, detail=str(exc)) from exc
        return AlignmentResponse(
            audio_id=request.audio_id,
            crop_start_s=request.crop_start_s,
            crop_end_s=request.crop_end_s,
            alignments=alignments,
            profile={"adapter_decode_s": decode_s, **profile, "adapter_before_response_s": time.perf_counter() - started},
        )

    @app.post("/align/batch", response_model=BatchAlignmentResponse)
    def align_batch(request: BatchAlignmentRequest) -> BatchAlignmentResponse:
        started = time.perf_counter()
        try:
            sources = [cache.resolve(item.audio_id) for item in request.items]
            decode_t0 = time.perf_counter()
            with ExitStack() as stack:
                with ThreadPoolExecutor(max_workers=min(4, len(request.items))) as pool:
                    crops = list(
                        pool.map(
                            lambda pair: decode_crop_file(
                                pair[0], start_s=pair[1].crop_start_s, end_s=pair[1].crop_end_s
                            ),
                            zip(sources, request.items, strict=True),
                        )
                    )
                for crop in crops:
                    stack.callback(crop.unlink, True)
                decode_s = time.perf_counter() - decode_t0
                item_results, batch_profile = aligner.align_tokens_batch(
                    [(crop, item.tokens) for crop, item in zip(crops, request.items, strict=True)],
                    max_chunks_per_forward=request.max_chunks_per_forward,
                )
        except FileNotFoundError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        except (OSError, RuntimeError, subprocess.CalledProcessError) as exc:
            raise HTTPException(status_code=502, detail=str(exc)) from exc
        responses = [
            AlignmentResponse(
                audio_id=item.audio_id,
                crop_start_s=item.crop_start_s,
                crop_end_s=item.crop_end_s,
                alignments=alignments,
                profile=item_profile,
            )
            for item, (alignments, item_profile) in zip(request.items, item_results, strict=True)
        ]
        return BatchAlignmentResponse(
            items=responses,
            profile={"adapter_decode_s": decode_s, **batch_profile, "adapter_before_response_s": time.perf_counter() - started},
        )

    @app.post("/align/distributions", response_model=AlignmentDistributionsResponse)
    def align_distributions(request: AlignmentRequest) -> AlignmentDistributionsResponse:
        started = time.perf_counter()
        try:
            source = cache.resolve(request.audio_id)
            decode_t0 = time.perf_counter()
            with decoded_crop(source, start_s=request.crop_start_s, end_s=request.crop_end_s) as crop:
                decode_s = time.perf_counter() - decode_t0
                alignments, profile, rows_fp16 = aligner.align_tokens(
                    audio_path=crop, tokens=request.tokens, include_distributions=True
                )
        except FileNotFoundError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        except (OSError, RuntimeError, subprocess.CalledProcessError) as exc:
            raise HTTPException(status_code=502, detail=str(exc)) from exc
        assert rows_fp16 is not None
        return AlignmentDistributionsResponse(
            audio_id=request.audio_id,
            crop_start_s=request.crop_start_s,
            crop_end_s=request.crop_end_s,
            alignments=alignments,
            profile={"adapter_decode_s": decode_s, **profile, "adapter_before_response_s": time.perf_counter() - started},
            model=aligner.model_id,
            shape=list(rows_fp16.shape),
            rows_fp16_zlib_b64=encode_rows_fp16_zlib(rows_fp16),
        )

    return app
