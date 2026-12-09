"""Build a bounded multi-series source from current canonical inputs."""

from __future__ import annotations

import hashlib
import json
from pathlib import Path
import re
from typing import Any

from forced_alignment_retiming.canonical import open_dev_inputs as _open_inputs
from ja_media_core.kitsunekko import HttpKitsunekkoSubtitlesClient
from ja_media_core.transcripts import SubtitleCue
from srt_cleaning_survey.pipeline.preclean import preclean_text

from .cached_cohorts import DETERMINISTIC_CLEANING_POLICY
from .diverse_selection import EpisodeInput, QualifiedEpisode, qualify
from .io import fingerprint, write_json_atomic


_MAX_COHORT_AUDIO_BYTES = 20_000_000_000


def materialize_diverse_cohort(
    *,
    output_root: Path,
    data_config: Path,
    target_series: int,
    client: Any | None = None,
    max_audio_bytes: int = _MAX_COHORT_AUDIO_BYTES,
) -> Path:
    """Pin one episode from each usable series without a corpus-scale pull."""

    service = client or HttpKitsunekkoSubtitlesClient(timeout_s=30.0)
    with _open_inputs(data_config) as (connection, store):
        head, episodes = _canonical_episodes(connection)
        cohort_root = output_root / f"canonical-diverse-{head.fingerprint[:12]}"
        slice_path = cohort_root / "slice.json"
        if slice_path.is_file() and _current_slice(slice_path):
            return slice_path
        qualified = qualify(episodes, service, target_series)
        if not qualified:
            raise RuntimeError("no canonical episodes had a usable Japanese subtitle")
        cases: list[dict[str, str]] = []
        total = 0
        for item in qualified:
            case, byte_count = _write_case(
                cohort_root,
                item,
                store,
                remaining_audio_bytes=max_audio_bytes - total,
            )
            cases.append(case)
            total += byte_count
    write_json_atomic(slice_path, {
        "schema_name": "ja-media.forced-alignment.prepared-slice",
        "schema_version": "1.0.0",
        "cohort_kind": "canonical-diverse-series",
        "cleaning_policy": DETERMINISTIC_CLEANING_POLICY,
        "canonical_inputs": {
            "materialization_id": head.materialization_id,
            "fingerprint": head.fingerprint,
            "snapshot_id": head.snapshot_id,
        },
        "series_count": len(cases),
        "cases": cases,
    })
    return slice_path


def _canonical_episodes(connection: Any) -> tuple[Any, list[EpisodeInput]]:
    from ja_media_data.lakehouse.time_travel import table_ref
    from ja_media_data.products.lineage import MaterializationCatalog

    head = MaterializationCatalog(connection).current_head("canonical_inputs")
    if head is None or head.snapshot_id is None:
        raise RuntimeError("canonical_inputs has no committed snapshot")
    source = table_ref(
        "canonical_episode_inputs", snapshot_id=head.snapshot_id, alias="episode"
    )
    rows = connection.execute(
        f"""SELECT cast(series_id AS BIGINT), cast(episode AS INTEGER),
                    canonical_id, audio_object_bucket, audio_object_key,
                    coalesce(audio_codec, 'audio'), input_fingerprint
               FROM {source}
              WHERE namespace = 'anilist'
                AND regexp_full_match(series_id, '[1-9][0-9]*')
                AND regexp_full_match(episode, '[1-9][0-9]*')
              ORDER BY 1, 2"""
    ).fetchall()
    items = [EpisodeInput(*row) for row in rows]
    items.sort(key=lambda item: fingerprint({
        "series": item.series_id, "episode": item.episode, "seed": 20260829,
    }))
    return head, items


def _write_case(
    root: Path,
    item: QualifiedEpisode,
    store: Any,
    *,
    remaining_audio_bytes: int,
) -> tuple[dict[str, str], int]:
    source = item.source
    if source.bucket != store.bucket:
        raise RuntimeError("canonical audio points outside the configured Bronze bucket")
    name = f"anilist-{source.series_id}-e{source.episode}-diverse-cleaned"
    case_root = root / name
    suffix = re.sub(r"[^a-z0-9]", "", source.codec.casefold()) or "audio"
    audio_path = case_root / "audio" / f"{source.input_fingerprint}.{suffix}"
    created = not audio_path.is_file()
    if not audio_path.is_file():
        store.download_file(source.key, audio_path)
    byte_count = audio_path.stat().st_size
    if byte_count <= 0:
        raise RuntimeError(f"canonical audio has an invalid size for {name}")
    if byte_count > remaining_audio_bytes:
        if created:
            audio_path.unlink(missing_ok=True)
        raise RuntimeError(
            "selected canonical audio would exceed the configured "
            "disposable cohort ceiling"
        )
    digest = _file_hash(audio_path)
    records = [_clean_record(name, index, cue) for index, cue in enumerate(item.cues)]
    case_root.mkdir(parents=True, exist_ok=True)
    (case_root / "cues.jsonl").write_text("".join(
        json.dumps(row, ensure_ascii=False, separators=(",", ":")) + "\n"
        for row in records
    ), encoding="utf-8")
    duration = _audio_duration(audio_path)
    write_json_atomic(case_root / "case.json", {
        "schema_name": "ja-media.forced-alignment.case",
        "schema_version": "1.0.0",
        "case": name,
        "cleaned_subtitle": {
            "input_cues": "cues.jsonl",
            "source_subtitle_id": item.subtitle_id,
            "source_sha256": item.subtitle_sha256,
            "cleaning_policy": DETERMINISTIC_CLEANING_POLICY,
            "source_cue_count": len(records),
        },
        "audio": {
            "duration_s": duration,
            "relative_path": str(audio_path.relative_to(case_root)),
            "sha256": digest,
            "codec": suffix,
            "object_bucket": source.bucket,
            "object_key": source.key,
            "canonical_input_fingerprint": source.input_fingerprint,
        },
    })
    return (
        {"case": name, "case_manifest": str((case_root / "case.json").resolve())},
        byte_count,
    )


def _clean_record(case_name: str, index: int, cue: SubtitleCue) -> dict[str, Any]:
    prepared = preclean_text(cue.text)
    cleaned = prepared.text.strip()
    decision = "deterministic_exclude" if not cleaned else (
        "deterministic" if cleaned != cue.text else "as_is"
    )
    return {
        "cue_id": f"{case_name}:cue:{index:05d}", "source_index": index,
        "source_start_s": cue.start_s, "source_end_s": cue.end_s,
        "original_text": cue.text, "alignment_text": cleaned,
        "cleaning_decision": decision, "mechanical_rules": list(prepared.rules),
        "flags": list(prepared.flags), "cleaning_reasons": [],
    }


def _audio_duration(path: Path) -> float:
    from ja_media_inference.forced_alignment.audio_probe import probe_audio_duration

    return float(probe_audio_duration(path))


def _file_hash(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _current_slice(path: Path) -> bool:
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return False
    return payload.get("cleaning_policy") == DETERMINISTIC_CLEANING_POLICY
