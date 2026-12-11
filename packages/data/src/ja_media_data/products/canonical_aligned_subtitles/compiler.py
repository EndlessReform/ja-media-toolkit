"""Gold reference text polish, SRT/JSON rendering, and concurrent S3 publication."""

from __future__ import annotations

from collections.abc import Sequence
from concurrent.futures import ThreadPoolExecutor
from dataclasses import asdict
import hashlib
import json
import re

from ja_media_data.products.canonical_aligned_subtitles.models import (
    GOLD_MANIFEST_SCHEMA_VERSION,
    GOLD_SUBTITLES_RECIPE_VERSION,
    GoldCue,
    GoldEpisodeManifest,
    GoldEpisodeRow,
)
from ja_media_data.workers.marker_store import MarkerStore


_STRAY_ANGLE_RE = re.compile(r"[≪≫]+")
_WHITESPACE_RE = re.compile(r"\s+")

MAX_RESIDUAL_S = 0.5
MIN_DURATION_S = 0.4
MAX_DURATION_S = 15.0
MIN_CHARS_PER_S = 1.5
MAX_CHARS_PER_S = 20.0


def clean_gold_reference_text(text: str) -> str:
    """Apply final non-destructive Gold text polish (stray speaker chevrons, unclosed ``((``)."""

    cleaned = _STRAY_ANGLE_RE.sub("", text).strip(" \t\u3000")
    if cleaned.startswith("((") and "))" not in cleaned:
        cleaned = cleaned[2:]
    if cleaned.endswith("))") and "((" not in cleaned:
        cleaned = cleaned[:-2]
    return cleaned.strip(" \t\u3000")


def build_gold_cue(
    *,
    cue_index: int,
    source_index: int,
    start_s: float,
    end_s: float,
    display_text: str,
    alignment_text: str,
    local_residual_s: float,
    flags_csv: str,
    is_series_repeat: bool,
) -> GoldCue:
    """Evaluate benchmark eligibility and construct one model-agnostic ``GoldCue``."""

    text = clean_gold_reference_text(alignment_text)
    duration_s = max(0.0, end_s - start_s)
    char_len = len(_WHITESPACE_RE.sub("", text))
    chars_per_s = (char_len / duration_s) if duration_s > 0 else 0.0
    flags = tuple(f for f in (flags_csv or "").split(",") if f)
    eligible = (
        bool(text)
        and not flags
        and not is_series_repeat
        and abs(local_residual_s) <= MAX_RESIDUAL_S
        and MIN_DURATION_S <= duration_s <= MAX_DURATION_S
        and MIN_CHARS_PER_S <= chars_per_s <= MAX_CHARS_PER_S
    )
    return GoldCue(
        cue_index=cue_index,
        source_index=source_index,
        start_s=round(start_s, 3),
        end_s=round(end_s, 3),
        duration_s=round(duration_s, 3),
        text=text,
        display_text=display_text,
        local_residual_s=round(local_residual_s, 3),
        chars_per_s=round(chars_per_s, 2),
        flags=flags,
        is_series_repeat=is_series_repeat,
        benchmark_eligible=eligible,
    )


def format_srt_timestamp(seconds: float) -> str:
    """Format seconds as standard SRT ``HH:MM:SS,mmm``."""

    total_ms = max(0, int(round(seconds * 1000.0)))
    ms = total_ms % 1000
    total_s = total_ms // 1000
    sec = total_s % 60
    total_m = total_s // 60
    minute = total_m % 60
    hour = total_m // 60
    return f"{hour:02d}:{minute:02d}:{sec:02d},{ms:03d}"


def render_gold_srt(cues: Sequence[GoldCue]) -> str:
    """Render all non-empty aligned cues for one episode as a human-consumable SRT."""

    blocks: list[str] = []
    idx = 0
    for cue in cues:
        if not cue.text or cue.end_s <= cue.start_s:
            continue
        idx += 1
        blocks.append(
            f"{idx}\n"
            f"{format_srt_timestamp(cue.start_s)} --> {format_srt_timestamp(cue.end_s)}\n"
            f"{cue.text}\n"
        )
    return "\n".join(blocks)


def render_gold_manifest_json(manifest: GoldEpisodeManifest) -> str:
    """Serialize one ``GoldEpisodeManifest`` to deterministic UTF-8 JSON."""

    return json.dumps(asdict(manifest), ensure_ascii=False, indent=2) + "\n"


def publish_gold_manifests(
    manifests: Sequence[GoldEpisodeManifest],
    *,
    store: MarkerStore,
    gold_recipe_version: str = GOLD_SUBTITLES_RECIPE_VERSION,
    max_workers: int = 16,
) -> list[GoldEpisodeRow]:
    """Upload per-episode ``.srt`` and ``.json`` Gold artifacts to S3 and return DB rows."""

    subprefix = f"{store.prefix}/canonical-aligned-subtitles/{gold_recipe_version}"

    def _publish_one(manifest: GoldEpisodeManifest) -> GoldEpisodeRow:
        srt_text = render_gold_srt(manifest.cues)
        json_text = render_gold_manifest_json(manifest)
        srt_sha = hashlib.sha256(srt_text.encode("utf-8")).hexdigest()
        json_sha = hashlib.sha256(json_text.encode("utf-8")).hexdigest()
        srt_key = f"{subprefix}/{manifest.canonical_id}.srt"
        json_key = f"{subprefix}/{manifest.canonical_id}.json"

        store.write_text(srt_key, srt_text, content_type="text/plain; charset=utf-8")
        store.write_text(json_key, json_text, content_type="application/json; charset=utf-8")

        return GoldEpisodeRow(
            canonical_id=manifest.canonical_id,
            namespace=manifest.namespace,
            series_id=manifest.series_id,
            episode=manifest.episode,
            split=manifest.split,
            source_recipe_version=manifest.source_recipe_version,
            gold_recipe_version=gold_recipe_version,
            source_ext=manifest.source_ext,
            subtitle_id=manifest.subtitle_id,
            subtitle_sha256=manifest.subtitle_sha256,
            audio_capture_id=manifest.audio_capture_id,
            audio_sha256=manifest.audio_sha256,
            audio_object_bucket=manifest.audio_object_bucket,
            audio_object_key=manifest.audio_object_key,
            audio_codec=manifest.audio_codec,
            audio_duration_s=manifest.audio_duration_s,
            local_mad_s=manifest.local_mad_s,
            local_inlier_ratio_1s=manifest.local_inlier_ratio_1s,
            total_cues=manifest.total_cues,
            gold_cue_count=manifest.gold_cue_count,
            gold_speech_s=manifest.gold_speech_s,
            srt_object_bucket=store.bucket,
            srt_object_key=srt_key,
            srt_sha256=srt_sha,
            manifest_object_bucket=store.bucket,
            manifest_object_key=json_key,
            manifest_sha256=json_sha,
        )

    with ThreadPoolExecutor(max_workers=max(1, max_workers)) as pool:
        return list(pool.map(_publish_one, manifests))


def make_episode_manifest(
    *,
    meta: dict[str, object],
    split: str,
    cues: tuple[GoldCue, ...],
    source_recipe_version: str,
    gold_recipe_version: str = GOLD_SUBTITLES_RECIPE_VERSION,
) -> GoldEpisodeManifest:
    """Assemble one ``GoldEpisodeManifest`` from Silver metadata and evaluated cues."""

    eligible_cues = [c for c in cues if c.benchmark_eligible]
    gold_speech_s = round(sum(c.duration_s for c in eligible_cues), 3)
    return GoldEpisodeManifest(
        schema_version=GOLD_MANIFEST_SCHEMA_VERSION,
        gold_recipe_version=gold_recipe_version,
        source_recipe_version=source_recipe_version,
        canonical_id=str(meta["canonical_id"]),
        namespace=str(meta["namespace"]),
        series_id=str(meta["series_id"]),
        episode=str(meta["episode"]),
        split=split,
        source_ext=str(meta["source_ext"]),
        subtitle_id=str(meta["subtitle_id"]),
        subtitle_sha256=str(meta["subtitle_sha256"]),
        audio_capture_id=str(meta["audio_capture_id"]),
        audio_sha256=str(meta["audio_sha256"]),
        audio_object_bucket=str(meta["audio_object_bucket"]),
        audio_object_key=str(meta["audio_object_key"]),
        audio_codec=str(meta["audio_codec"]) if meta["audio_codec"] is not None else None,
        audio_duration_s=(
            float(meta["audio_duration_s"])
            if meta["audio_duration_s"] is not None
            else None
        ),
        local_mad_s=float(meta["local_mad_s"]),
        local_inlier_ratio_1s=float(meta["local_inlier_ratio_1s"]),
        total_cues=len(cues),
        gold_cue_count=len(eligible_cues),
        gold_speech_s=gold_speech_s,
        cues=cues,
    )
