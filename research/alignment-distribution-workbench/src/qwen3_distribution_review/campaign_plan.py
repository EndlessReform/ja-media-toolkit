"""Immutable campaign manifest and request artifact construction."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from .io import fingerprint, read_json, write_json_atomic
from .resources import estimate_campaign_bytes, estimate_working_bytes, resource_defaults


def write_campaign_plan(
    selected: list[dict[str, Any]],
    output_root: Path,
    *,
    settings: dict[str, Any],
    selection_details: dict[str, Any],
    max_disk_bytes: int | None,
    max_working_bytes: int | None,
) -> dict[str, Any]:
    """Write one input-pinned plan that is directly runnable when resources fit."""

    source_hash = fingerprint(selected)
    campaign_id = fingerprint({"source": source_hash, "settings": settings})[:20]
    _shared_directory(output_root)
    campaign = output_root / campaign_id
    _shared_directory(campaign)
    manifest_path = campaign / "manifest.json"
    if manifest_path.exists():
        _ensure_campaign_directories(campaign)
        return {**read_json(manifest_path), "campaign_dir": str(campaign)}
    requests = [
        request
        for cue in selected
        for request in (
            cue["placement_requests"]
            if "placement_requests" in cue
            else _placements(cue, settings)
        )
    ]
    row_count = sum(len(request["tokens"]) * 2 for request in requests)
    resources = resource_defaults(
        output_root,
        max_disk_bytes=max_disk_bytes,
        max_working_bytes=max_working_bytes,
    )
    projected_bytes = row_count * int(settings["timestamp_classes"]) * 2
    largest_bytes = max(
        (
            len(request["tokens"])
            * 2
            * int(settings["timestamp_classes"])
            * 2
            for request in requests
        ),
        default=0,
    )
    projected_working = estimate_working_bytes(largest_bytes)
    projected_total = estimate_campaign_bytes(projected_bytes, len(requests))
    diagnostics = []
    if projected_total > resources["limits"]["max_campaign_bytes"]:
        diagnostics.append("projected campaign artifacts exceed the automatic disk ceiling")
    if projected_working > resources["limits"]["max_working_bytes"]:
        diagnostics.append("largest request exceeds the automatic working-memory ceiling")
    audio_sources = {
        fingerprint(cue["audio_source"]): cue["audio_source"]
        for cue in selected
        if cue.get("audio_source")
    }
    manifest = {
        "schema_version": 1,
        "status": "ready-experimental" if not diagnostics else "blocked-resource-limits",
        "experimental": True,
        "campaign_id": campaign_id,
        "input_fingerprint": source_hash,
        "selection": {**settings, **selection_details},
        "cue_count": len(selected),
        "request_count": len(requests),
        "endpoint_row_count": row_count,
        "projected_fp16_bytes": projected_bytes,
        "projected_campaign_bytes": projected_total,
        "largest_request_fp16_bytes": largest_bytes,
        "largest_request_working_bytes": projected_working,
        "resource_observations": resources["observations"],
        "capture_limits": resources["limits"],
        "resource_diagnostics": diagnostics,
        "representations": ["full-fp16", "top64", "histogram-250"],
        "audio_sources": list(audio_sources.values()),
        "human_judgments": "review/human-judgments.jsonl",
        "agent_reviews": "review/agent-reviews.jsonl",
    }
    public_samples = [
        {
            key: value
            for key, value in cue.items()
            if key not in {"placement_requests", "audio_source", "tokens"}
        }
        for cue in selected
    ]
    write_json_atomic(manifest_path, manifest)
    _write_jsonl_once(campaign / "sample.jsonl", public_samples)
    _write_jsonl_once(campaign / "requests.jsonl", requests)
    _ensure_campaign_directories(campaign)
    return {**manifest, "campaign_dir": str(campaign)}


def _placements(cue: dict[str, Any], settings: dict[str, Any]) -> list[dict[str, Any]]:
    placements = int(settings["placements"])
    window_s = float(settings["window_s"])
    if placements < 1:
        raise ValueError("placements must be positive")
    duration = float(cue["audio_duration_s"])
    midpoint = (float(cue["start_s"]) + float(cue["end_s"])) / 2
    starts = sorted({
        round(max(0, min(midpoint - ((index + .5) / placements) * window_s, max(0, duration - window_s))), 3)
        for index in range(placements)
    })
    results = []
    for index, crop_start in enumerate(starts):
        identity = {"cue_id": str(cue["cue_id"]), "placement": index, "crop_start_s": crop_start}
        results.append({
            "request_id": fingerprint(identity)[:24],
            "cue_id": identity["cue_id"],
            "placement_id": f"p{index + 1}",
            "audio_id": cue["audio_id"],
            "crop_start_s": crop_start,
            "crop_end_s": min(duration, crop_start + window_s),
            "tokens": cue["tokens"],
        })
    return results


def _write_jsonl_once(path: Path, rows: list[dict[str, Any]]) -> None:
    content = "".join(
        json.dumps(row, ensure_ascii=False, sort_keys=True, separators=(",", ":")) + "\n"
        for row in rows
    )
    if path.exists() and path.read_text(encoding="utf-8") != content:
        raise RuntimeError(f"refusing to rewrite pinned artifact: {path}")
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(content, encoding="utf-8")


def _shared_directory(path: Path) -> None:
    """Make a narrowly scoped host/container artifact exchange directory."""

    path.mkdir(parents=True, exist_ok=True)
    path.chmod(0o777)


def _ensure_campaign_directories(campaign: Path) -> None:
    for directory in ("rows", "compact", "plots", "review", "clips"):
        _shared_directory(campaign / directory)
