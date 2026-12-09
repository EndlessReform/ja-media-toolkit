"""Stateless HTTP capture client for adapters exposing ``/align/distributions``.

Unlike Qwen3's colocated ``adapter_capture.py`` (which writes directly into a
shared campaign volume from inside the adapter container), adapters such as
``cohere-transcribe-2-adapter`` can expose a pure stateless
``POST /align/distributions`` route returning zlib-compressed fp16 posterior
rows. This module consumes that route and commits the exact same crash-safe
campaign artifacts (``rows/*.fp16``, ``compact/*.json``, ``rows/*.index.json``)
locally so every downstream workbench view works unchanged.
"""

from __future__ import annotations

import base64
from dataclasses import dataclass
from pathlib import Path
from types import SimpleNamespace
from typing import Any
import zlib

import httpx
import numpy as np

from .capture_artifacts import check_quota, validate_matrix, write_capture
from .distributions import derive_rows
from .io import fingerprint, request_lock, require_safe_id


@dataclass(frozen=True)
class _RawResponseDump:
    payload: dict[str, Any]

    def model_dump(self, mode: str = "json") -> dict[str, Any]:  # noqa: ARG002
        return self.payload


def supports_stateless_distributions(
    client: httpx.Client, adapter_url: str
) -> bool:
    """Return True when the adapter advertises ``POST /align/distributions``."""

    try:
        response = client.get(f"{adapter_url.rstrip('/')}/openapi.json", timeout=10)
    except httpx.HTTPError:
        return False
    if response.status_code != 200:
        return False
    try:
        paths = response.json().get("paths", {})
    except ValueError:
        return False
    return isinstance(paths, dict) and "/align/distributions" in paths


def capture_stateless_request(
    *,
    client: httpx.Client,
    adapter_url: str,
    campaign: Path,
    campaign_id: str,
    request: dict[str, Any],
    quota_bytes: int = 0,
) -> tuple[str, int, str]:
    """Call ``POST /align/distributions`` and write verified campaign artifacts."""

    request_id = require_safe_id(str(request["request_id"]), "request ID")
    align_payload = {
        "audio_id": request["audio_id"],
        "crop_start_s": request["crop_start_s"],
        "crop_end_s": request["crop_end_s"],
        "tokens": request["tokens"],
    }
    response = client.post(
        f"{adapter_url.rstrip('/')}/align/distributions",
        json=align_payload,
    )
    if response.status_code != 200:
        return request_id, response.status_code, response.text

    body = response.json()
    rows = decode_rows_fp16_zlib(body["rows_fp16_zlib_b64"], body["shape"])
    validate_matrix(rows)
    expected_rows = len(request["tokens"]) * 2
    if rows.shape[0] != expected_rows:
        return (
            request_id,
            502,
            f"expected {expected_rows} posterior rows, received {rows.shape[0]}",
        )

    step_ms = float(body.get("step_ms", 80.0))
    compact = derive_rows(rows, step_ms=step_ms)
    alignment_response = {
        "audio_id": body["audio_id"],
        "crop_start_s": body["crop_start_s"],
        "crop_end_s": body["crop_end_s"],
        "alignments": body["alignments"],
        "profile": {
            **body.get("profile", {}),
            "timestamp_step_ms": step_ms,
            "compact_recomputed_from_saved_rows": 1,
        },
    }
    request_hash = fingerprint({"campaign_id": campaign_id, **request})
    request_obj = _request_namespace(campaign_id=campaign_id, request=request)
    with request_lock(campaign / ".locks" / f"{request_id}.lock"):
        check_quota(campaign, int(rows.size * rows.dtype.itemsize), quota_bytes)
        write_capture(
            campaign=campaign,
            request=request_obj,
            request_hash=request_hash,
            rows=rows,
            compact=compact,
            response=_RawResponseDump(alignment_response),
            model=str(body.get("model", "unknown")),
            prompt_layout=str(body.get("prompt_layout", "stateless-distributions-v1")),
        )
    return request_id, 200, "ok"


def decode_rows_fp16_zlib(encoded: str, shape: list[int]) -> np.ndarray:
    """Decode a zlib-compressed base64 float16 matrix into a 2D array."""

    raw = zlib.decompress(base64.b64decode(encoded))
    expected_bytes = int(np.prod(shape)) * 2
    if len(raw) != expected_bytes:
        raise ValueError(
            f"decoded fp16 payload has {len(raw)} bytes, expected {expected_bytes}"
        )
    return np.frombuffer(raw, dtype="<f2").reshape(tuple(shape)).copy()


def _request_namespace(
    *, campaign_id: str, request: dict[str, Any]
) -> SimpleNamespace:
    tokens = [
        SimpleNamespace(
            id=str(tok["id"]),
            text=str(tok["text"]),
            group_id=str(tok["group_id"]),
            group_index=int(tok["group_index"]),
        )
        for tok in request["tokens"]
    ]
    return SimpleNamespace(
        campaign_id=campaign_id,
        request_id=str(request["request_id"]),
        cue_id=str(request["cue_id"]),
        placement_id=str(request["placement_id"]),
        audio_id=str(request["audio_id"]),
        crop_start_s=float(request["crop_start_s"]),
        crop_end_s=float(request["crop_end_s"]),
        tokens=tokens,
    )
