"""Adapt the existing prepared cleaned slice into real capture requests."""

from __future__ import annotations

import json
from pathlib import Path
import re
from typing import Any

import nagisa

from .campaign_plan import write_campaign_plan
from .io import fingerprint


_JAPANESE = re.compile(r"[一-龯々〆ヵヶぁ-ゖァ-ヺー]")
_MUSIC = frozenset("♪♫♬♩♭♯")


def plan_prepared_slice(
    slice_path: Path,
    output_root: Path,
    *,
    case_name: str,
    source_indexes: list[int],
    sample_count: int,
    placements: int,
    window_s: float,
    max_disk_bytes: int | None = None,
    max_working_bytes: int | None = None,
) -> dict[str, Any]:
    """Plan a bounded real-data pilot from one existing prepared case."""

    case_root, case = _load_case(slice_path, case_name)
    if placements < 1 or window_s <= 0:
        raise ValueError("placements and window duration must be positive")
    if window_s > float(case["audio"]["duration_s"]):
        raise ValueError("window duration exceeds the prepared audio")
    records = _read_jsonl(case_root / case["cleaned_subtitle"]["input_cues"])
    selected = _select_records(
        records,
        duration_s=float(case["audio"]["duration_s"]),
        source_indexes=source_indexes,
        sample_count=sample_count,
        window_s=window_s,
    )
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
    source_path = (case_root / audio["relative_path"]).resolve()
    if not source_path.is_file():
        raise FileNotFoundError(f"prepared audio is missing: {source_path}")
    samples = [
        _sample(
            record,
            records=records,
            case_name=case_name,
            audio=audio,
            audio_source=audio_source,
            source_path=source_path,
            placements=placements,
            window_s=window_s,
            forced=int(record["source_index"]) in source_indexes,
        )
        for record in selected
    ]
    settings = {
        "sample_count": len(samples),
        "placements": placements,
        "window_s": window_s,
        "seed": None,
        "timestamp_classes": 5000,
        "timestamp_step_ms": 80,
    }
    return write_campaign_plan(
        samples,
        output_root,
        settings=settings,
        selection_details={
            "source": "prepared-cleaned-slice",
            "slice": str(slice_path.resolve()),
            "case": case_name,
            "forced_source_indexes": source_indexes,
        },
        max_disk_bytes=max_disk_bytes,
        max_working_bytes=max_working_bytes,
    )


def _load_case(slice_path: Path, case_name: str) -> tuple[Path, dict[str, Any]]:
    payload = json.loads(slice_path.read_text(encoding="utf-8"))
    if payload.get("schema_name") != "ja-media.forced-alignment.prepared-slice":
        raise ValueError(f"not a prepared alignment slice: {slice_path}")
    item = next((row for row in payload["cases"] if str(row["case"]) == case_name), None)
    if item is None:
        available = ", ".join(str(row["case"]) for row in payload["cases"])
        raise ValueError(f"case {case_name!r} is not in the slice; available: {available}")
    manifest_path = Path(item["case_manifest"])
    if not manifest_path.is_file():
        manifest_path = slice_path.parent / case_name / "case.json"
    return manifest_path.parent, json.loads(manifest_path.read_text(encoding="utf-8"))


def _select_records(
    records: list[dict[str, Any]],
    *,
    duration_s: float,
    source_indexes: list[int],
    sample_count: int,
    window_s: float,
) -> list[dict[str, Any]]:
    if sample_count < len(source_indexes) or sample_count < 1:
        raise ValueError("sample count must cover every requested source index")
    by_index = {int(row["source_index"]): row for row in records}
    missing = sorted(set(source_indexes) - set(by_index))
    if missing:
        raise ValueError(f"source indexes are absent from the prepared case: {missing}")
    chosen = [by_index[index] for index in source_indexes]
    candidates = [
        row
        for row in records
        if _lexical(row)
        and int(row["source_index"]) not in source_indexes
        and window_s / 2 <= _midpoint(row) <= duration_s - window_s / 2
    ]
    remaining = sample_count - len(chosen)
    if remaining > len(candidates):
        raise ValueError(f"only {len(candidates)} additional real cues fit the pilot")
    if remaining:
        indexes = [
            round(index * (len(candidates) - 1) / max(1, remaining - 1))
            for index in range(remaining)
        ]
        chosen.extend(candidates[index] for index in indexes)
    return chosen


def _sample(
    target: dict[str, Any],
    *,
    records: list[dict[str, Any]],
    case_name: str,
    audio: dict[str, Any],
    audio_source: dict[str, Any] | None,
    source_path: Path,
    placements: int,
    window_s: float,
    forced: bool,
) -> dict[str, Any]:
    duration = float(audio["duration_s"])
    midpoint = _midpoint(target)
    starts = sorted({
        round(max(0, min(midpoint - ((index + .5) / placements) * window_s, duration - window_s)), 3)
        for index in range(placements)
    })
    requests = []
    for index, start in enumerate(starts):
        end = start + window_s
        members = [row for row in records if start <= _midpoint(row) < end]
        tokens = _tokens(members)
        identity = {
            "cue_id": target["cue_id"],
            "crop_start_s": start,
            "crop_end_s": end,
            "tokens": tokens,
        }
        requests.append({
            "request_id": fingerprint(identity)[:24],
            "cue_id": str(target["cue_id"]),
            "placement_id": f"p{index + 1}",
            "audio_id": audio["sha256"],
            "crop_start_s": start,
            "crop_end_s": end,
            "tokens": tokens,
        })
    result = {
        "cue_id": str(target["cue_id"]),
        "text": str(target["alignment_text"]),
        "source_index": int(target["source_index"]),
        "start_s": float(target["source_start_s"]),
        "end_s": float(target["source_end_s"]),
        "audio_id": audio["sha256"],
        "audio_duration_s": duration,
        "source_path": str(source_path),
        "series": case_name,
        "stratum": "real-pilot",
        "review_priority": "crop-position-target" if forced else "real-slice-control",
        "placement_requests": requests,
    }
    if audio_source is not None:
        result["audio_source"] = audio_source
    return result


def _tokens(records: list[dict[str, Any]]) -> list[dict[str, Any]]:
    tokens = []
    for record in records:
        text = str(record["alignment_text"])
        tagged = nagisa.tagging(text)
        cursor = 0
        group_id = str(record["cue_id"])
        group_index = 0
        for word, postag in zip(tagged.words, tagged.postags, strict=True):
            if not word.strip() or postag == "補助記号":
                continue
            start = text.find(word, cursor)
            start = cursor if start < 0 else start
            end = start + len(word)
            tokens.append({
                "id": f"{group_id}:tok:{group_index:04d}",
                "text": word,
                "group_id": group_id,
                "group_index": group_index,
                "char_start": start,
                "char_end": end,
            })
            cursor = end
            group_index += 1
    return tokens


def _read_jsonl(path: Path) -> list[dict[str, Any]]:
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line.strip()]


def _midpoint(row: dict[str, Any]) -> float:
    return (float(row["source_start_s"]) + float(row["source_end_s"])) / 2


def _lexical(row: dict[str, Any]) -> bool:
    text = str(row.get("alignment_text") or "").strip()
    duration = float(row["source_end_s"]) - float(row["source_start_s"])
    return (
        row.get("cleaning_decision") in {"as_is", "asis", "deterministic"}
        and not row.get("flags")
        and not row.get("cleaning_reasons")
        and .5 <= duration <= 8
        and not any(glyph in text for glyph in _MUSIC)
        and len(_JAPANESE.findall(text)) >= 4
    )
