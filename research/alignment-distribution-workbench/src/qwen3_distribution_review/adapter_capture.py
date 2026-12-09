"""Opt-in raw-row capture route layered over the compact adapter."""

from __future__ import annotations

import os
from pathlib import Path
import time
from typing import Any

from fastapi import FastAPI, HTTPException
import httpx
import numpy as np
from pydantic import Field
from dotenv import load_dotenv

from ja_media_inference.forced_alignment.adapter_app import create_app, _upstream_ready
from ja_media_inference.forced_alignment.adapter_audio import (
    AdapterSettings,
    AudioCache,
    S3AudioObjectStore,
    decoded_crop,
)
from ja_media_inference.forced_alignment.adapter_contracts import (
    AlignmentRequest,
    AlignmentResponse,
)
from ja_media_inference.forced_alignment.pooling_rows import select_timestamp_rows
from ja_media_inference.forced_alignment.pooling_transport import (
    build_pooling_payload,
    post_pooling_binary_profiled,
)
from ja_media_inference.forced_alignment.qwen3_vllm import (
    Qwen3VllmForcedAligner,
    build_prompt_plan,
)
from ja_media_inference.forced_alignment.audio_probe import probe_audio_duration
from ja_media_inference.forced_alignment.text_units import AlignmentToken, TokenAlignment

from .distributions import derive_rows
from .capture_artifacts import (
    check_quota,
    validate_matrix,
    validate_planned_request,
    validated_previous,
    write_capture,
)
from .capture_audio import resolve_capture_audio
from .io import (
    fingerprint,
    read_json,
    request_lock,
    require_safe_id,
)
from .resources import available_memory, estimate_working_bytes


class CaptureRequest(AlignmentRequest):
    """Normal alignment request plus immutable campaign identities."""

    campaign_id: str = Field(pattern=r"^[A-Za-z0-9][A-Za-z0-9_.-]{0,127}$")
    request_id: str = Field(pattern=r"^[A-Za-z0-9][A-Za-z0-9_.-]{0,127}$")
    cue_id: str = Field(min_length=1, max_length=256)
    placement_id: str = Field(pattern=r"^[A-Za-z0-9][A-Za-z0-9_.-]{0,127}$")


class CapturingAligner(Qwen3VllmForcedAligner):
    """Expose timestamp rows without changing the normal compact method."""

    def capture_tokens(
        self, *, audio_path: Path, tokens: list[AlignmentToken]
    ) -> tuple[np.ndarray, Any, dict[str, float | int]]:
        started = time.perf_counter()
        plan = build_prompt_plan(tokens, layout=self.prompt_layout)
        payload = build_pooling_payload(
            model=self.model,
            prompt=plan.prompt,
            audio_path=audio_path,
            include_chat_template=self.trust_request_chat_template,
            encoding_format="bytes",
        )
        matrix, timings = post_pooling_binary_profiled(
            f"{self.base_url}/pooling", payload, timeout_s=self.timeout_s
        )
        tokenizer = self._load_tokenizer()
        timestamp_token_id, step_ms = self._load_timestamp_config()
        local_ids = tokenizer(plan.prompt, add_special_tokens=False)["input_ids"]
        audio_pad_token_id = tokenizer.convert_tokens_to_ids("<|audio_pad|>")
        selected = np.asarray(
            select_timestamp_rows(
                logits=matrix,
                local_ids=local_ids,
                timestamp_token_id=timestamp_token_id,
                audio_pad_token_id=audio_pad_token_id,
            ),
            dtype="<f2",
        )
        if selected.shape != (len(tokens) * 2, matrix.shape[1]):
            raise RuntimeError(
                f"expected {len(tokens) * 2} timestamp rows, received {selected.shape}"
            )
        return selected, plan, {
            **timings,
            "capture_prepare_s": time.perf_counter() - started,
            "timestamp_step_ms": float(step_ms),
        }


def create_experimental_app() -> FastAPI:
    """Build the normal adapter plus a separately named experimental route."""

    settings = AdapterSettings.from_environment()
    cache = AudioCache(
        root=settings.audio_cache_dir,
        allowed_bucket=settings.bronze_bucket,
        allowed_prefix=settings.bronze_prefix,
        store=S3AudioObjectStore(settings),
    )
    aligner = CapturingAligner(base_url=settings.vllm_base_url)
    health_client = httpx.Client(timeout=2.0, trust_env=False)
    app = create_app(
        cache=cache,
        aligner=aligner,
        settings=settings,
        upstream_ready=lambda: _upstream_ready(health_client, settings.vllm_base_url),
    )
    root_setting = os.environ.get("ALIGNER_EXPERIMENT_ROOT", "").strip()
    quota_bytes = int(os.environ.get("ALIGNER_EXPERIMENT_MAX_BYTES", "0"))
    max_working_override = int(os.environ.get("ALIGNER_EXPERIMENT_MAX_WORKING_BYTES", "0"))
    source_root_setting = os.environ.get("ALIGNER_EXPERIMENT_SOURCE_ROOT", "").strip()
    local_source_root = Path(source_root_setting) if source_root_setting else None

    @app.post(
        "/experimental/distributions/capture", response_model=AlignmentResponse
    )
    def capture(request: CaptureRequest) -> AlignmentResponse:
        if not root_setting:
            raise HTTPException(status_code=404, detail="raw capture is disabled")
        try:
            campaign_id = require_safe_id(request.campaign_id, "campaign ID")
            request_id = require_safe_id(request.request_id, "request ID")
            experiment_root = Path(root_setting).resolve()
            campaign = (experiment_root / campaign_id).resolve()
            if campaign.parent != experiment_root:
                raise ValueError("campaign identity leaves the experiment root")
            request_value = request.model_dump(mode="json")
            request_hash = fingerprint(request_value)
            validate_planned_request(campaign, request, CaptureRequest)
            index_path = campaign / "rows" / f"{request_id}.index.json"
            with request_lock(campaign / ".locks" / f"{request_id}.lock"):
                if index_path.exists():
                    previous = validated_previous(campaign, request_id, request_hash)
                    return AlignmentResponse.model_validate(previous["alignment_response"])
                source = resolve_capture_audio(
                    cache,
                    campaign,
                    request.audio_id,
                    local_source_root=local_source_root,
                )
                tokens = [_token_from_request(token) for token in request.tokens]
                projected_raw = len(tokens) * 2 * 5000 * 2
                projected_working = estimate_working_bytes(projected_raw)
                manifest = read_json(campaign / "manifest.json")
                working_limit = min(
                    int(manifest["capture_limits"]["max_working_bytes"]),
                    int(available_memory()["available_bytes"] * 0.5),
                    32_000_000_000,
                )
                if max_working_override:
                    working_limit = min(working_limit, max_working_override)
                if projected_working > working_limit:
                    raise ValueError(
                        "capture request exceeds the configured working-memory ceiling"
                    )
                check_quota(campaign, projected_raw, quota_bytes)
                with decoded_crop(
                    source, start_s=request.crop_start_s, end_s=request.crop_end_s
                ) as crop:
                    rows, plan, profile = aligner.capture_tokens(
                        audio_path=Path(crop), tokens=tokens
                    )
                    validate_matrix(rows)
                    expected_bytes = int(rows.size * rows.dtype.itemsize)
                    check_quota(campaign, expected_bytes, quota_bytes)
                    compact = derive_rows(
                        rows, step_ms=float(profile["timestamp_step_ms"])
                    )
                    results = _alignments_from_compact(
                        plan.tokens,
                        compact,
                        audio_duration_s=probe_audio_duration(Path(crop)),
                        step_ms=float(profile["timestamp_step_ms"]),
                        class_count=rows.shape[1],
                        prompt_layout=aligner.prompt_layout,
                    )
                    profile["compact_recomputed_from_saved_rows"] = 1
                response = AlignmentResponse(
                    audio_id=request.audio_id,
                    crop_start_s=round(request.crop_start_s, 3),
                    crop_end_s=round(request.crop_end_s, 3),
                    alignments=[
                        {
                            "token_id": result.token.id,
                            "start_s": result.start_s,
                            "end_s": result.end_s,
                            "confidence": result.confidence,
                            "metadata": result.metadata,
                        }
                        for result in results
                    ],
                    profile=profile,
                )
                write_capture(
                    campaign=campaign,
                    request=request,
                    request_hash=request_hash,
                    rows=rows,
                    compact=compact,
                    response=response,
                    model=aligner.model,
                    prompt_layout=aligner.prompt_layout,
                )
                return response
        except FileNotFoundError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        except ValueError as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc
        except (OSError, RuntimeError) as exc:
            raise HTTPException(status_code=502, detail=str(exc)) from exc

    return app


def _token_from_request(token: Any) -> AlignmentToken:
    return AlignmentToken(
        id=token.id,
        text=token.text,
        group_id=token.group_id,
        group_index=token.group_index,
        char_start=token.char_start,
        char_end=token.char_end,
    )


def _alignments_from_compact(
    tokens: tuple[AlignmentToken, ...],
    compact: list[dict[str, Any]],
    *,
    audio_duration_s: float,
    step_ms: float,
    class_count: int,
    prompt_layout: str,
) -> list[TokenAlignment]:
    """Build the normal response without expanding the whole matrix to float32."""

    results = []
    for index, token in enumerate(tokens):
        endpoint_rows = []
        for summary in compact[index * 2 : index * 2 + 2]:
            time_s = float(summary["argmax_s"])
            endpoint_rows.append({
                **summary,
                "time_s": time_s,
                "distribution_edge_distance_s": min(
                    int(summary["argmax_index"]),
                    class_count - 1 - int(summary["argmax_index"]),
                ) * step_ms / 1000,
                "edge_distance_s": min(time_s, max(0.0, audio_duration_s - time_s)),
            })
        start, end = endpoint_rows
        results.append(TokenAlignment(
            token=token,
            start_s=start["time_s"],
            end_s=end["time_s"],
            confidence=min(start["max_probability"], end["max_probability"]),
            metadata={
                "prompt_layout": prompt_layout,
                "start_distribution": start,
                "end_distribution": end,
            },
        ))
    return results


_experimental_env = os.environ.get("ALIGNER_EXPERIMENT_ENV_FILE")
if _experimental_env:
    load_dotenv(_experimental_env, override=True)

app = create_experimental_app()
