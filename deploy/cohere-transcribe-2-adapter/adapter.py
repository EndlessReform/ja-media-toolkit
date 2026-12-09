"""Hermetic FastAPI forced-alignment adapter for Cohere Transcribe 2.0.

Implements the exact HTTP contract expected by ``ja_media_inference``'s
``ForcedAlignmentAdapterClient`` (``/healthz``, ``/audio/cache``, ``/align``),
running ``CohereLabs/cohere-transcribe-2.0`` in encoder-only forced-alignment
mode on the local CUDA GPU.
"""

from __future__ import annotations

from contextlib import contextmanager
import hashlib
import os
from pathlib import Path
import subprocess
import tempfile
from threading import Lock
import time
import tomllib
from typing import Any, Iterator

import boto3
from botocore.config import Config
from botocore.exceptions import BotoCoreError, ClientError
from fastapi import FastAPI, HTTPException
from pydantic import BaseModel, ConfigDict, Field, model_validator
import torch
from transformers import AutoModelForSpeechSeq2Seq, AutoProcessor

from ctc_posteriors import (
    TIMESTAMP_CLASSES,
    TIMESTAMP_STEP_MS,
    encode_rows_fp16_zlib,
    extract_cohere_distributions,
)
from span_mapping import map_chunks_to_tokens

MODEL_ID = os.environ.get("COHERE_MODEL_ID", "CohereLabs/cohere-transcribe-2.0")


class _Contract(BaseModel):
    model_config = ConfigDict(extra="forbid")


class AudioCacheRequest(_Contract):
    object_bucket: str = Field(min_length=1)
    object_key: str = Field(min_length=1)
    sha256: str = Field(pattern=r"^[0-9a-f]{64}$")
    codec: str = Field(pattern=r"^[a-z0-9]{1,8}$")


class AudioCacheResponse(_Contract):
    audio_id: str
    cached: bool
    byte_count: int


class AlignmentTokenRequest(_Contract):
    id: str = Field(min_length=1)
    text: str = Field(min_length=1)
    group_id: str = Field(min_length=1)
    group_index: int = Field(ge=0)
    char_start: int | None = Field(default=None, ge=0)
    char_end: int | None = Field(default=None, ge=0)


class AlignmentRequest(_Contract):
    audio_id: str = Field(pattern=r"^[0-9a-f]{64}$")
    crop_start_s: float = Field(ge=0)
    crop_end_s: float = Field(gt=0)
    tokens: list[AlignmentTokenRequest] = Field(min_length=1)

    @model_validator(mode="after")
    def validate_crop(self) -> AlignmentRequest:
        if self.crop_end_s <= self.crop_start_s:
            raise ValueError("crop end must follow crop start")
        if len({t.id for t in self.tokens}) != len(self.tokens):
            raise ValueError("alignment token IDs must be unique")
        return self


class TokenAlignmentResponse(_Contract):
    token_id: str
    start_s: float
    end_s: float
    confidence: float | None = None
    metadata: dict[str, Any] = Field(default_factory=dict)


class AlignmentResponse(_Contract):
    audio_id: str
    crop_start_s: float
    crop_end_s: float
    alignments: list[TokenAlignmentResponse]
    profile: dict[str, float | int] = Field(default_factory=dict)


class AlignmentDistributionsResponse(AlignmentResponse):
    model: str
    prompt_layout: str = "cohere-ctc-posteriors-v1"
    step_ms: float = TIMESTAMP_STEP_MS
    num_classes: int = TIMESTAMP_CLASSES
    shape: list[int]
    rows_fp16_zlib_b64: str


class HealthResponse(_Contract):
    status: str
    vllm_base_url: str
    audio_cache_dir: str


class _AudioCache:
    def __init__(self, root: Path, data_config_path: Path) -> None:
        self.root = root
        self.root.mkdir(parents=True, exist_ok=True)
        bronze = tomllib.loads(data_config_path.read_text(encoding="utf-8")).get("bronze", {})
        self._bucket = str(bronze.get("bucket", ""))
        self._prefix = str(bronze.get("prefix", "")).strip("/")
        self._s3 = boto3.client(
            "s3",
            endpoint_url=str(bronze["endpoint_url"]),
            aws_access_key_id=os.environ.get("JA_MEDIA_BRONZE__ACCESS_KEY_ID") or None,
            aws_secret_access_key=os.environ.get("JA_MEDIA_BRONZE__SECRET_ACCESS_KEY") or None,
            config=Config(
                s3={"addressing_style": str(bronze.get("addressing_style", "path"))},
                response_checksum_validation="when_required",
            ),
        )

    def ensure(self, req: AudioCacheRequest) -> tuple[Path, bool]:
        if req.object_bucket != self._bucket:
            raise ValueError(f"unexpected bucket: {req.object_bucket}")
        if self._prefix and not req.object_key.startswith(f"{self._prefix}/"):
            raise ValueError(f"object key outside prefix: {req.object_key}")
        target = self.root / f"{req.sha256}.{req.codec}"
        if target.is_file():
            return target, True
        tmp = self.root / f".{req.sha256}.{os.getpid()}.tmp"
        try:
            self._s3.download_file(self._bucket, req.object_key, str(tmp))
            digest = hashlib.sha256(tmp.read_bytes()).hexdigest()
            if digest != req.sha256:
                raise ValueError(f"sha256 mismatch: expected {req.sha256}, got {digest}")
            tmp.replace(target)
        except (BotoCoreError, ClientError) as exc:
            tmp.unlink(missing_ok=True)
            raise RuntimeError(f"S3 download failed: {exc}") from exc
        except Exception:
            tmp.unlink(missing_ok=True)
            raise
        return target, False

    def resolve(self, audio_id: str) -> Path:
        matches = sorted(self.root.glob(f"{audio_id}.*"))
        if not matches:
            raise FileNotFoundError(f"audio not cached: {audio_id}")
        return matches[0]


@contextmanager
def _decoded_crop(source: Path, *, start_s: float, end_s: float) -> Iterator[Path]:
    with tempfile.NamedTemporaryFile(suffix=".wav", delete=False) as handle:
        out_path = Path(handle.name)
    try:
        cmd = [
            "ffmpeg", "-nostdin", "-hide_banner", "-loglevel", "error", "-y",
            "-ss", f"{start_s:.6f}", "-to", f"{end_s:.6f}",
            "-i", str(source),
            "-ac", "1", "-ar", "16000", "-c:a", "pcm_s16le",
            str(out_path),
        ]
        subprocess.run(cmd, check=True)
        yield out_path
    finally:
        out_path.unlink(missing_ok=True)


class CohereForcedAligner:
    """Encoder-only Cohere Transcribe 2.0 forced aligner."""

    def __init__(self, model_id: str = MODEL_ID) -> None:
        self.model_id = model_id
        self._lock = Lock()
        self.processor = AutoProcessor.from_pretrained(model_id)
        self.model = AutoModelForSpeechSeq2Seq.from_pretrained(
            model_id, dtype=torch.bfloat16, device_map="cuda"
        )
        self.model.eval()

    def align_tokens(
        self,
        *,
        audio_path: Path,
        tokens: list[AlignmentTokenRequest],
        include_distributions: bool = False,
    ) -> tuple[list[TokenAlignmentResponse], dict[str, float | int], Any | None]:
        t0 = time.perf_counter()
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
        ).to(self.model.device, dtype=self.model.dtype)

        with self._lock, torch.inference_mode():
            enc_t0 = time.perf_counter()
            encoder_outputs = self.model.model.encoder(
                inputs["input_features"],
                attention_mask=inputs["attention_mask"],
                output_hidden_states=True,
            )
            alignment_logits = self.model.get_alignment_logits(
                encoder_outputs, inputs["input_features"], inputs["attention_mask"]
            )
            torch.cuda.synchronize()
            enc_s = time.perf_counter() - enc_t0

        align_t0 = time.perf_counter()
        result = self.processor.align_word_timestamps(
            full_text,
            alignment_logits,
            inputs["attention_mask"],
            language="ja",
            audio_chunk_index=inputs["audio_chunk_index"],
        )
        align_s = time.perf_counter() - align_t0

        chunks: list[dict[str, Any]] = result["chunks"]
        alignment_error = result.get("alignment_error")
        unaligned_count = len(result.get("unaligned_words", []))

        mapped = map_chunks_to_tokens(
            token_texts=[tok.text for tok in tokens],
            token_group_ids=[tok.group_id for tok in tokens],
            words=words,
            chunks=chunks,
            piece_offsets=piece_offsets,
        )
        responses: list[TokenAlignmentResponse] = []
        for tok, timing in zip(tokens, mapped, strict=True):
            meta: dict[str, Any] = {"cohere_subtokens": timing.cohere_subtokens}
            if timing.cohere_dropped:
                meta["cohere_dropped"] = True
            if alignment_error:
                meta["alignment_error"] = alignment_error
            responses.append(
                TokenAlignmentResponse(
                    token_id=tok.id,
                    start_s=timing.start_s,
                    end_s=timing.end_s,
                    metadata=meta,
                )
            )

        rows_fp16 = None
        post_s = 0.0
        if include_distributions:
            post_t0 = time.perf_counter()
            rows_fp16 = extract_cohere_distributions(
                processor=self.processor,
                alignment_logits=alignment_logits,
                attention_mask=inputs["attention_mask"],
                words=words,
                labels=labels,
                mapped_timings=mapped,
            )
            post_s = time.perf_counter() - post_t0

        profile: dict[str, float | int] = {
            "cohere_encoder_s": enc_s,
            "cohere_align_s": align_s,
            "cohere_total_s": time.perf_counter() - t0,
            "cohere_chunks": len(chunks),
            "cohere_unaligned": unaligned_count,
        }
        if include_distributions:
            profile["cohere_posteriors_s"] = post_s
        return responses, profile, rows_fp16


def create_configured_app() -> FastAPI:
    data_config = Path(
        os.environ.get("JA_MEDIA_DATA_CONFIG", "../../packages/data/config.dev.toml")
    )
    cache_dir = Path(os.environ.get("ALIGNER_AUDIO_CACHE_DIR", "/tmp/cohere-audio-cache"))
    cache = _AudioCache(root=cache_dir, data_config_path=data_config)
    aligner = CohereForcedAligner()

    app = FastAPI(title="Cohere Transcribe 2.0 forced-alignment adapter", version="0.1.0")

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
            path, already_cached = cache.ensure(request)
        except ValueError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc
        except (OSError, RuntimeError) as exc:
            raise HTTPException(status_code=502, detail=str(exc)) from exc
        return AudioCacheResponse(
            audio_id=request.sha256,
            cached=already_cached,
            byte_count=path.stat().st_size,
        )

    @app.post("/align", response_model=AlignmentResponse)
    def align(request: AlignmentRequest) -> AlignmentResponse:
        started = time.perf_counter()
        try:
            source = cache.resolve(request.audio_id)
            decode_t0 = time.perf_counter()
            with _decoded_crop(
                source, start_s=request.crop_start_s, end_s=request.crop_end_s
            ) as crop:
                decode_s = time.perf_counter() - decode_t0
                alignments, profile, _ = aligner.align_tokens(
                    audio_path=crop, tokens=request.tokens
                )
        except FileNotFoundError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        except (OSError, RuntimeError, subprocess.CalledProcessError) as exc:
            raise HTTPException(status_code=502, detail=str(exc)) from exc
        return AlignmentResponse(
            audio_id=request.audio_id,
            crop_start_s=request.crop_start_s,
            crop_end_s=request.crop_end_s,
            alignments=alignments,
            profile={
                "adapter_decode_s": decode_s,
                **profile,
                "adapter_before_response_s": time.perf_counter() - started,
            },
        )

    @app.post("/align/distributions", response_model=AlignmentDistributionsResponse)
    def align_distributions(request: AlignmentRequest) -> AlignmentDistributionsResponse:
        started = time.perf_counter()
        try:
            source = cache.resolve(request.audio_id)
            decode_t0 = time.perf_counter()
            with _decoded_crop(
                source, start_s=request.crop_start_s, end_s=request.crop_end_s
            ) as crop:
                decode_s = time.perf_counter() - decode_t0
                alignments, profile, rows_fp16 = aligner.align_tokens(
                    audio_path=crop,
                    tokens=request.tokens,
                    include_distributions=True,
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
            profile={
                "adapter_decode_s": decode_s,
                **profile,
                "adapter_before_response_s": time.perf_counter() - started,
            },
            model=aligner.model_id,
            shape=list(rows_fp16.shape),
            rows_fp16_zlib_b64=encode_rows_fp16_zlib(rows_fp16),
        )

    return app
