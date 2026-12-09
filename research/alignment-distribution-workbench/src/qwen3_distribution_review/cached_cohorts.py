"""Recover input-pinned cohorts from the existing forced-aligner audio cache."""

from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path
import tomllib
from typing import Any

from ja_media_core.kitsunekko import HttpKitsunekkoSubtitlesClient
from ja_media_core.transcripts import parse_srt
from srt_cleaning_survey.pipeline.preclean import preclean_text

from .catalog import PreparedCase
from .io import write_json_atomic


DETERMINISTIC_CLEANING_POLICY = "ja-media-frontend-preclean:v1"
# This file is the content-addressed canonical episode already pulled for the
# first forced-alignment slice. The duration and series binding are recorded in
# docs/plans/forced-alignment/cleaned-retiming-first-slice.md.
_PINNED_AUDIO = {
    "beck-01-netflix-cleaned": (
        "9a9714572ed777f8ea7993f43fecd63ff0e0654e53f492d859a4d53ffdd37a5d",
        "ac3",
        1459.936,
    ),
}


def discover_cached_cohorts(cases_path: Path, audio_cache: Path) -> list[PreparedCase]:
    """Expose only checked-in cases whose pinned canonical audio is present."""

    if not cases_path.is_file():
        return []
    configured = {
        str(item.get("name") or ""): item
        for item in tomllib.loads(cases_path.read_text(encoding="utf-8")).get("case", [])
    }
    results = []
    for name, (digest, codec, _) in _PINNED_AUDIO.items():
        item = configured.get(name)
        audio = audio_cache / f"{digest}.{codec}"
        if item is None or not audio.is_file():
            continue
        results.append(PreparedCase(
            source_key=f"forced-aligner-cache:{digest[:16]}",
            slice_path=Path(),
            case_name=name,
            label="BECK · episode 1 · pinned forced-aligner cache",
            cue_count=0,
            slice_label="Existing canonical alignment cohort",
            priority_source_indexes=(),
            source_kind="forced-aligner-cache",
        ))
    return results


def materialize_cached_cohort(
    source: PreparedCase,
    *,
    cases_path: Path,
    output_root: Path,
    audio_cache: Path,
    client: Any | None = None,
) -> Path:
    """Fetch the pinned subtitle and adapt the existing canonical audio pair."""

    pinned = _PINNED_AUDIO.get(source.case_name)
    if pinned is None:
        raise ValueError(f"unknown cached forced-alignment cohort: {source.case_name}")
    digest, codec, duration_s = pinned
    audio_path = audio_cache / f"{digest}.{codec}"
    if not audio_path.is_file():
        raise FileNotFoundError("the pinned forced-aligner audio cache entry disappeared")
    if _file_hash(audio_path) != digest:
        raise RuntimeError("the pinned forced-aligner audio cache entry failed its checksum")

    selected = next(
        (
            item
            for item in tomllib.loads(cases_path.read_text(encoding="utf-8")).get("case", [])
            if item.get("name") == source.case_name
        ),
        None,
    )
    if selected is None:
        raise ValueError(f"case recipe disappeared: {source.case_name}")
    subtitle_id = str(selected.get("subtitle_id") or "")
    expected_subtitle_hash = str(selected.get("subtitle_source_sha256") or "")
    if not subtitle_id or not expected_subtitle_hash:
        raise ValueError("cached cohort recipe does not pin its source subtitle")

    service = client or HttpKitsunekkoSubtitlesClient(timeout_s=60.0)
    subtitle = service.file_content(subtitle_id)
    transport_subtitle_hash = hashlib.sha256(subtitle).hexdigest()
    source_bytes = subtitle.removeprefix(b"\xef\xbb\xbf")
    observed_subtitle_hash = hashlib.sha256(source_bytes).hexdigest()
    if observed_subtitle_hash != expected_subtitle_hash:
        raise RuntimeError("the pinned subtitle content no longer matches its recipe")
    cues = parse_srt(source_bytes.decode("utf-8", errors="replace"))
    case_root = output_root / source.case_name
    case_root.mkdir(parents=True, exist_ok=True)
    cues_path = case_root / "cues.jsonl"
    records = [
        _deterministically_cleaned_record(source.case_name, index, cue)
        for index, cue in enumerate(cues)
    ]
    cues_path.write_text(
        "".join(
            json.dumps(record, ensure_ascii=False, separators=(",", ":")) + "\n"
            for record in records
        ),
        encoding="utf-8",
    )
    retained = [record for record in records if record["alignment_text"]]
    write_json_atomic(case_root / "case.json", {
        "schema_name": "ja-media.forced-alignment.case",
        "schema_version": "1.0.0",
        "case": source.case_name,
        "cleaned_subtitle": {
            "input_cues": "cues.jsonl",
            "source_subtitle_id": subtitle_id,
            "source_sha256": observed_subtitle_hash,
            "transport_sha256": transport_subtitle_hash,
            "cleaning_policy": DETERMINISTIC_CLEANING_POLICY,
            "source_cue_count": len(records),
            "alignment_cue_count": len(retained),
            "excluded_cue_count": len(records) - len(retained),
            "flagged_cue_count": sum(bool(record["flags"]) for record in records),
        },
        "audio": {
            "duration_s": duration_s,
            "relative_path": os.path.relpath(audio_path, case_root),
            "sha256": digest,
            "codec": codec,
            "cache_origin": "existing-forced-aligner-cache",
        },
    })
    slice_path = case_root / "slice.json"
    write_json_atomic(slice_path, {
        "schema_name": "ja-media.forced-alignment.prepared-slice",
        "schema_version": "1.0.0",
        "episode": 1,
        "cases": [{
            "case": source.case_name,
            "case_manifest": str((case_root / "case.json").resolve()),
        }],
    })
    return slice_path


def _deterministically_cleaned_record(case_name: str, index: int, cue: Any) -> dict[str, Any]:
    """Apply the shared pre-model cleaner while preserving unresolved flags."""

    prepared = preclean_text(cue.text)
    alignment_text = prepared.text.strip()
    if not alignment_text:
        decision = "deterministic_exclude"
    elif alignment_text != cue.text:
        decision = "deterministic"
    else:
        decision = "as_is"
    return {
        "cue_id": f"{case_name}:cue:{index:05d}",
        "source_index": index,
        "source_start_s": cue.start_s,
        "source_end_s": cue.end_s,
        "original_text": cue.text,
        "alignment_text": alignment_text,
        "cleaning_decision": decision,
        "mechanical_rules": list(prepared.rules),
        "flags": list(prepared.flags),
        "cleaning_reasons": [],
    }


def is_current_cached_materialization(slice_path: Path) -> bool:
    """Return whether a disposable cached slice uses the current cleaner."""

    case_path = slice_path.parent / "case.json"
    if not case_path.is_file():
        return False
    try:
        payload = json.loads(case_path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return False
    return (
        payload.get("cleaned_subtitle", {}).get("cleaning_policy")
        == DETERMINISTIC_CLEANING_POLICY
    )


def _file_hash(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()
