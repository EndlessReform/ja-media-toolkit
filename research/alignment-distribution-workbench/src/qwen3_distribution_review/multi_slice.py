"""Plan a balanced campaign across every case in one prepared slice."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from .campaign_plan import write_campaign_plan
from .prepared_slice import _lexical, _load_case, _midpoint, _read_jsonl, _sample


def plan_multi_slice(
    slice_path: Path,
    output_root: Path,
    *,
    sample_count: int,
    placements: int,
    window_s: float,
) -> dict[str, Any]:
    """Distribute cues round-robin, then spread each series across its episode."""

    payload = json.loads(slice_path.read_text(encoding="utf-8"))
    names = [str(item["case"]) for item in payload.get("cases", [])]
    pools: list[tuple[str, Path, dict[str, Any], list[dict[str, Any]], list[dict[str, Any]]]] = []
    for name in names:
        case_root, case = _load_case(slice_path, name)
        records = _read_jsonl(case_root / case["cleaned_subtitle"]["input_cues"])
        duration = float(case["audio"]["duration_s"])
        candidates = [
            row for row in records
            if _lexical(row)
            and window_s * .9 <= _midpoint(row) <= duration - window_s * .9
        ]
        if candidates:
            pools.append((name, case_root, case, records, candidates))
    if not pools:
        raise ValueError("the diverse cohort has no cues that fit the review window")
    allocations = [0] * len(pools)
    remaining = min(sample_count, sum(len(item[4]) for item in pools))
    while remaining:
        progressed = False
        for index, item in enumerate(pools):
            if allocations[index] < len(item[4]) and remaining:
                allocations[index] += 1
                remaining -= 1
                progressed = True
        if not progressed:
            break
    samples = []
    for allocation, (name, case_root, case, records, candidates) in zip(
        allocations, pools, strict=True
    ):
        for record in _spread(candidates, allocation):
            audio = case["audio"]
            audio_source = (
                {
                    "object_bucket": audio["object_bucket"],
                    "object_key": audio["object_key"],
                    "sha256": audio["sha256"],
                    "codec": audio["codec"],
                }
                if audio.get("object_bucket") and audio.get("object_key")
                else None
            )
            samples.append(_sample(
                record, records=records, case_name=name, audio=audio,
                audio_source=audio_source,
                source_path=(case_root / audio["relative_path"]).resolve(),
                placements=placements, window_s=window_s, forced=False,
            ))
    samples.sort(key=lambda row: (int(row["source_index"]), str(row["series"])))
    settings = {
        "sample_count": len(samples), "placements": placements,
        "window_s": window_s, "seed": 20260829,
        "timestamp_classes": 5000, "timestamp_step_ms": 80,
    }
    return write_campaign_plan(
        samples, output_root, settings=settings,
        selection_details={
            "source": str(payload.get("cohort_kind") or "canonical-diverse-series"),
            "slice": str(slice_path.resolve()),
            "series_count": sum(value > 0 for value in allocations),
        },
        max_disk_bytes=None, max_working_bytes=None,
    )


def _spread(rows: list[dict[str, Any]], count: int) -> list[dict[str, Any]]:
    if count <= 0:
        return []
    indexes = [
        round(index * (len(rows) - 1) / max(1, count - 1))
        for index in range(count)
    ]
    return [rows[index] for index in indexes]
