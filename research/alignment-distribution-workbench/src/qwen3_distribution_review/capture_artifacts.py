"""Validation and crash-safe persistence for one captured request."""

from __future__ import annotations

import hashlib
import json
from pathlib import Path
import shutil
import time
from typing import Any

import numpy as np

from .io import fingerprint, read_json, write_bytes_atomic, write_json_atomic


def write_capture(
    *,
    campaign: Path,
    request: Any,
    request_hash: str,
    rows: np.ndarray,
    compact: list[dict[str, Any]],
    response: Any,
    model: str,
    prompt_layout: str,
) -> None:
    """Commit fp16 first and its verified completion index last."""

    request_id = request.request_id
    started = time.perf_counter()
    raw = np.asarray(rows, dtype="<f2").tobytes(order="C")
    write_bytes_atomic(campaign / "rows" / f"{request_id}.fp16", raw)
    endpoints: list[dict[str, Any]] = []
    row_index: list[dict[str, Any]] = []
    for row_number, summary in enumerate(compact):
        token = request.tokens[row_number // 2]
        endpoint = "start" if row_number % 2 == 0 else "end"
        record = {
            "row": row_number,
            "token_id": token.id,
            "token_text": token.text,
            "token_group_id": token.group_id,
            "target_cue": token.group_id == request.cue_id,
            "cue_id": request.cue_id,
            "endpoint": endpoint,
            "placement_id": request.placement_id,
            "crop_start_s": request.crop_start_s,
            "episode_argmax_s": request.crop_start_s + summary["argmax_s"],
            **summary,
        }
        row_index.append({key: record[key] for key in (
            "row", "token_id", "cue_id", "endpoint", "placement_id",
            "crop_start_s", "episode_argmax_s",
        )})
        endpoints.append(record)
    write_json_atomic(campaign / "compact" / f"{request_id}.json", {
        "request_id": request_id,
        "endpoints": endpoints,
    })
    write_json_atomic(campaign / "rows" / f"{request_id}.index.json", {
        "schema_version": 1,
        "experimental": True,
        "request_fingerprint": request_hash,
        "shape": list(rows.shape),
        "dtype": "float16",
        "endianness": "little",
        "byte_count": len(raw),
        "sha256": hashlib.sha256(raw).hexdigest(),
        "model": model,
        "prompt_layout": prompt_layout,
        "transformation": "probability-or-softmax-v1",
        "temporary_transport_optimization": True,
        "rows": row_index,
        "alignment_response": response.model_dump(mode="json"),
        "artifact_write_s": time.perf_counter() - started,
    })


def validate_matrix(rows: np.ndarray) -> None:
    if rows.ndim != 2 or rows.shape[0] == 0 or rows.shape[1] != 5000:
        raise RuntimeError(f"unexpected timestamp matrix shape: {rows.shape}")
    if not np.all(np.isfinite(rows)):
        raise RuntimeError("timestamp matrix contains non-finite values")


def check_quota(campaign: Path, incoming: int, quota: int) -> None:
    manifest = read_json(campaign / "manifest.json")
    if manifest.get("status") != "ready-experimental":
        raise RuntimeError("campaign is blocked by its measured resource limits")
    effective_quota = min(
        int(manifest["projected_fp16_bytes"]),
        int(manifest["capture_limits"]["max_campaign_bytes"]),
    )
    if quota:
        effective_quota = min(effective_quota, quota)
    used = sum(path.stat().st_size for path in (campaign / "rows").glob("*.fp16"))
    free = shutil.disk_usage(campaign).free
    reserve = int(manifest["capture_limits"]["disk_reserve_bytes"])
    if used + incoming > effective_quota or free - incoming < reserve:
        raise RuntimeError("experimental capture byte limit would be exceeded")


def validate_planned_request(campaign: Path, request: Any, request_type: Any) -> None:
    """Accept only an input-pinned request already registered by the planner."""

    request_path = campaign / "requests.jsonl"
    if not request_path.exists():
        raise ValueError("campaign has no pinned request registry")
    planned = None
    for line in request_path.read_text(encoding="utf-8").splitlines():
        candidate = json.loads(line)
        if candidate.get("request_id") == request.request_id:
            planned = request_type(campaign_id=request.campaign_id, **candidate)
            break
    if planned is None or planned.model_dump(mode="json") != request.model_dump(mode="json"):
        raise ValueError("capture request does not match the pinned campaign plan")


def validated_previous(campaign: Path, request_id: str, request_hash: str) -> dict[str, Any]:
    index = read_json(campaign / "rows" / f"{request_id}.index.json")
    if index.get("request_fingerprint") != request_hash:
        raise ValueError("request ID already belongs to different inputs")
    raw = (campaign / "rows" / f"{request_id}.fp16").read_bytes()
    expected = int(np.prod(index["shape"])) * 2
    if len(raw) != expected or index.get("byte_count") != expected:
        raise RuntimeError("saved timestamp payload has the wrong size")
    if index.get("sha256") != hashlib.sha256(raw).hexdigest():
        raise RuntimeError("saved timestamp payload checksum does not match")
    return index
