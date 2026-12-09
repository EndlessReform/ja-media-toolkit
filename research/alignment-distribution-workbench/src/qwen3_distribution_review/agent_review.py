"""Provider-neutral review packets for temporary Codex subagent fanout."""

from __future__ import annotations

import hashlib
import json
from pathlib import Path
from typing import Any

from .io import append_jsonl, canonical_bytes, fingerprint, read_json, read_jsonl, require_safe_id, write_json_atomic
from .plots import render_campaign


SHAPES = {"single_mode", "multimode", "broad", "rhythmic", "sharp_with_tail", "near_flat", "crop_edge", "other", "cannot_assess"}
STABILITY = {"one_clear_timing", "competing_timings", "no_stable_timing", "cannot_assess"}
FAILURES = {"none", "wrong_spoken_occurrence", "absent_text", "nonspoken_text", "crop_position_failure", "structurally_invalid", "source_border_suspect", "other", "uncertain"}

RUBRIC = """# Codex forced-alignment review packet

Review each assigned cue independently. Inspect all placement PNGs and the compact
endpoint records. Do not inspect human judgments or another reviewer's responses.
Artifact paths in cue records are relative to the campaign directory.
Labels must describe visible distribution shapes and episode-clock agreement.

Return one JSON object per line using `codex-review-response:v1`. Allowed shape
labels: single_mode, multimode, broad, rhythmic, sharp_with_tail, near_flat,
crop_edge, other, cannot_assess. Timing stability: one_clear_timing,
competing_timings, no_stable_timing, cannot_assess. Crop-edge attraction:
present, absent, uncertain. Start/end plausibility: plausible, implausible, mixed,
uncertain. Confidence: high, medium, low. Diagnostics must cite concrete plot
features in one or two sentences. `preferred_placement` is a supplied placement
ID or null. Do not create a consensus label or grade another reviewer.
"""


def export_packets(
    campaign: Path,
    *,
    round_id: str,
    reviewer_count: int = 5,
    reviews_per_cue: int = 4,
) -> dict[str, Any]:
    """Freeze deterministic near-100-cue assignments for Codex subagents."""

    require_safe_id(round_id, "review round ID")
    if not (reviewer_count >= 2 and 1 <= reviews_per_cue < reviewer_count):
        raise ValueError("review counts must leave at least one reviewer blind per cue")
    render_campaign(campaign)
    manifest = read_json(campaign / "manifest.json")
    samples = read_jsonl(campaign / "sample.jsonl")
    requests = read_jsonl(campaign / "requests.jsonl")
    by_cue: dict[str, list[dict[str, Any]]] = {}
    for request in requests:
        by_cue.setdefault(str(request["cue_id"]), []).append(request)
    packet_root = campaign / "review" / "codex-fanout" / round_id
    rubric_hash = hashlib.sha256(RUBRIC.encode()).hexdigest()
    cue_records: list[dict[str, Any]] = []
    for sample in samples:
        cue_id = str(sample["cue_id"])
        placements = []
        for request in sorted(by_cue.get(cue_id, []), key=lambda row: row["placement_id"]):
            compact_path = campaign / "compact" / f"{request['request_id']}.json"
            compact = read_json(compact_path) if compact_path.exists() else {"endpoints": []}
            placements.append({
                "placement_id": request["placement_id"],
                "crop_episode_interval_s": [request["crop_start_s"], request["crop_end_s"]],
                "endpoints": compact["endpoints"],
                "plot_path": str(Path("plots") / cue_id / f"{request['placement_id']}.png"),
            })
        record = {
            "schema_version": "codex-review-cue:v1",
            "review_round_id": round_id,
            "cue_id": cue_id,
            "text": sample.get("text", ""),
            "source_interval_s": [sample["start_s"], sample["end_s"]],
            "placements": placements,
        }
        record["cue_fingerprint"] = fingerprint(record)
        cue_records.append(record)
    _write_jsonl(packet_root / "cues.jsonl", cue_records)
    (packet_root / "README.md").write_text(RUBRIC, encoding="utf-8")
    assignments: dict[int, list[dict[str, Any]]] = {index: [] for index in range(reviewer_count)}
    for cue in cue_records:
        omitted = int(hashlib.sha256(
            f"{round_id}:{cue['cue_fingerprint']}".encode()
        ).hexdigest(), 16) % reviewer_count
        assigned = [index for index in range(reviewer_count) if index != omitted]
        assigned = assigned[:reviews_per_cue]
        for reviewer in assigned:
            assignments[reviewer].append({
                "cue_id": cue["cue_id"],
                "cue_fingerprint": cue["cue_fingerprint"],
                "cue_record_sha256": hashlib.sha256(canonical_bytes(cue)).hexdigest(),
            })
    for reviewer, rows in assignments.items():
        rows.sort(key=lambda row: hashlib.sha256(
            f"{round_id}:{reviewer}:{row['cue_fingerprint']}".encode()
        ).hexdigest())
        for ordinal, row in enumerate(rows, 1):
            row["ordinal"] = ordinal
        _write_jsonl(packet_root / "assignments" / f"reviewer-{reviewer + 1:02}.jsonl", rows)
    packet = {
        "schema_version": "codex-review-packet:v1",
        "review_round_id": round_id,
        "campaign_fingerprint": fingerprint(manifest),
        "sample_fingerprint": fingerprint(samples),
        "rubric_sha256": rubric_hash,
        "reviewer_count": reviewer_count,
        "reviews_per_cue": reviews_per_cue,
        "cue_count": len(cue_records),
    }
    write_json_atomic(packet_root / "packet.json", packet)
    return {**packet, "packet_dir": str(packet_root)}


def import_responses(campaign: Path, source: Path, *, round_id: str) -> int:
    """Validate agent rows against the frozen packet, then append them."""

    packet_root = campaign / "review" / "codex-fanout" / round_id
    packet = read_json(packet_root / "packet.json")
    cues = {row["cue_id"]: row for row in read_jsonl(packet_root / "cues.jsonl")}
    existing = {row["response_id"] for row in read_jsonl(campaign / "review" / "agent-reviews.jsonl")}
    imported = 0
    for row in read_jsonl(source):
        _validate_response(row, packet, cues)
        if row["response_id"] in existing:
            continue
        append_jsonl(campaign / "review" / "agent-reviews.jsonl", row)
        existing.add(row["response_id"])
        imported += 1
    return imported


def _validate_response(row: dict[str, Any], packet: dict[str, Any], cues: dict[str, dict[str, Any]]) -> None:
    if row.get("schema_version") != "codex-review-response:v1":
        raise ValueError("unsupported agent review schema")
    cue = cues.get(str(row.get("cue_id")))
    if cue is None or row.get("cue_fingerprint") != cue["cue_fingerprint"]:
        raise ValueError("agent review does not match a frozen cue")
    if row.get("review_round_id") != packet["review_round_id"] or row.get("rubric_sha256") != packet["rubric_sha256"]:
        raise ValueError("agent review does not match the frozen round")
    if not set(row.get("shape_labels", [])) <= SHAPES or row.get("timing_stability") not in STABILITY:
        raise ValueError("agent review contains an unknown shape or stability label")
    if row.get("failure_category") not in FAILURES:
        raise ValueError("agent review contains an unknown failure category")
    placement_ids = {item["placement_id"] for item in cue["placements"]}
    if row.get("preferred_placement") not in placement_ids | {None}:
        raise ValueError("preferred placement is not registered for the cue")


def _write_jsonl(path: Path, rows: list[dict[str, Any]]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("".join(json.dumps(row, ensure_ascii=False, sort_keys=True) + "\n" for row in rows), encoding="utf-8")
