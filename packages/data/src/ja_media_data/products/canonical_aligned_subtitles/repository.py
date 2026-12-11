"""DuckLake reads from Silver forced alignments and atomic commits to Gold."""

from __future__ import annotations

from collections import Counter, defaultdict
from collections.abc import Sequence
from dataclasses import asdict
import hashlib

import duckdb

from ja_media_data.products.atomic import (
    AtomicProductStore,
    MaterializationContext,
    ProductCommitResult,
)
from ja_media_data.products.canonical_aligned_subtitles.compiler import (
    build_gold_cue,
    clean_gold_reference_text,
    make_episode_manifest,
)
from ja_media_data.products.canonical_aligned_subtitles.models import (
    GOLD_SUBTITLES_RECIPE_VERSION,
    GoldEpisodeManifest,
    GoldEpisodeRow,
)
from ja_media_data.products.canonical_aligned_subtitles.splits import (
    SeriesSummary,
    assign_series_splits,
)
from ja_media_data.products.forced_alignment.models import (
    FORCED_ALIGNMENT_RECIPE_VERSION,
)


_GOLD_COLUMNS = (
    "canonical_id",
    "namespace",
    "series_id",
    "episode",
    "split",
    "source_recipe_version",
    "gold_recipe_version",
    "source_ext",
    "subtitle_id",
    "subtitle_sha256",
    "audio_capture_id",
    "audio_sha256",
    "audio_object_bucket",
    "audio_object_key",
    "audio_codec",
    "audio_duration_s",
    "local_mad_s",
    "local_inlier_ratio_1s",
    "total_cues",
    "gold_cue_count",
    "gold_speech_s",
    "srt_object_bucket",
    "srt_object_key",
    "srt_sha256",
    "manifest_object_bucket",
    "manifest_object_key",
    "manifest_sha256",
)


def compile_gold_manifests_from_silver(
    connection: duckdb.DuckDBPyConnection,
    *,
    source_recipe_version: str = FORCED_ALIGNMENT_RECIPE_VERSION,
    gold_recipe_version: str = GOLD_SUBTITLES_RECIPE_VERSION,
    repeat_min_episodes: int = 3,
    repeat_min_chars: int = 6,
) -> list[GoldEpisodeManifest]:
    """Read accepted Silver forced alignments and compile cue-grain Gold manifests."""

    ep_rows = connection.execute(
        """
        SELECT e.canonical_id, e.namespace, e.series_id, e.episode,
               e.source_ext, e.subtitle_id, e.subtitle_sha256,
               e.audio_capture_id, e.audio_sha256,
               c.audio_object_bucket, c.audio_object_key, c.audio_codec,
               e.audio_duration_s, e.local_mad_s, e.local_inlier_ratio_1s
        FROM forced_alignment_episodes AS e
        JOIN canonical_episode_inputs AS c
          ON c.canonical_id = e.canonical_id
        WHERE e.recipe_version = ?
          AND e.status = 'accepted'
        ORDER BY e.series_id, e.canonical_id
        """,
        [source_recipe_version],
    ).fetchall()

    if not ep_rows:
        return []

    ep_cols = (
        "canonical_id",
        "namespace",
        "series_id",
        "episode",
        "source_ext",
        "subtitle_id",
        "subtitle_sha256",
        "audio_capture_id",
        "audio_sha256",
        "audio_object_bucket",
        "audio_object_key",
        "audio_codec",
        "audio_duration_s",
        "local_mad_s",
        "local_inlier_ratio_1s",
    )
    episodes = [dict(zip(ep_cols, row, strict=True)) for row in ep_rows]
    series_by_canonical = {str(ep["canonical_id"]): str(ep["series_id"]) for ep in episodes}

    # Build deterministic series-level splits
    ep_counts: Counter[str] = Counter()
    ass_counts: Counter[str] = Counter()
    for ep in episodes:
        sid = str(ep["series_id"])
        ep_counts[sid] += 1
        if str(ep["source_ext"]).lower() != "srt":
            ass_counts[sid] += 1
    summaries = [
        SeriesSummary(sid, ep_counts[sid], ass_counts[sid])
        for sid in sorted(ep_counts)
    ]
    splits = assign_series_splits(summaries, seed=gold_recipe_version)

    # Fetch all cues for accepted episodes in one pass
    cue_rows = connection.execute(
        """
        SELECT c.canonical_id, c.cue_index, c.source_index,
               c.aligned_start_s, c.aligned_end_s,
               c.display_text, c.alignment_text,
               c.local_residual_s, COALESCE(c.flags, '')
        FROM forced_alignment_cues AS c
        JOIN forced_alignment_episodes AS e
          USING (canonical_id, recipe_version)
        WHERE c.recipe_version = ?
          AND e.status = 'accepted'
        ORDER BY c.canonical_id, c.cue_index
        """,
        [source_recipe_version],
    ).fetchall()

    # Detect verbatim cross-episode repeats within the same series (OP/ED lyrics, recaps)
    text_episodes: dict[tuple[str, str], set[str]] = defaultdict(set)
    cues_by_canonical: dict[str, list[tuple[object, ...]]] = defaultdict(list)
    for row in cue_rows:
        cid = str(row[0])
        cues_by_canonical[cid].append(row)
        cleaned = clean_gold_reference_text(str(row[6]))
        if len(cleaned) >= repeat_min_chars:
            sid = series_by_canonical.get(cid)
            if sid is not None:
                text_episodes[(sid, cleaned)].add(cid)

    repeated_keys = {
        key for key, ep_set in text_episodes.items() if len(ep_set) >= repeat_min_episodes
    }

    manifests: list[GoldEpisodeManifest] = []
    for ep in episodes:
        cid = str(ep["canonical_id"])
        sid = str(ep["series_id"])
        gold_cues = tuple(
            build_gold_cue(
                cue_index=int(r[1]),
                source_index=int(r[2]),
                start_s=float(r[3]),
                end_s=float(r[4]),
                display_text=str(r[5]),
                alignment_text=str(r[6]),
                local_residual_s=float(r[7]),
                flags_csv=str(r[8]),
                is_series_repeat=(
                    (sid, clean_gold_reference_text(str(r[6]))) in repeated_keys
                ),
            )
            for r in cues_by_canonical.get(cid, ())
        )
        manifests.append(
            make_episode_manifest(
                meta=ep,
                split=splits[sid],
                cues=gold_cues,
                source_recipe_version=source_recipe_version,
                gold_recipe_version=gold_recipe_version,
            )
        )
    return manifests


def commit_gold_episodes(
    connection: duckdb.DuckDBPyConnection,
    rows: Sequence[GoldEpisodeRow],
    context: MaterializationContext,
) -> ProductCommitResult:
    """Atomically merge Gold episode rows into ``canonical_aligned_subtitles``."""

    values = [tuple(asdict(row)[col] for col in _GOLD_COLUMNS) for row in rows]
    keys = [(row.canonical_id, row.gold_recipe_version) for row in rows]
    fp_hasher = hashlib.sha256()
    for row in sorted(rows, key=lambda r: (r.canonical_id, r.gold_recipe_version)):
        fp_hasher.update(
            f"{row.canonical_id}:{row.gold_recipe_version}:{row.manifest_sha256}\n".encode("utf-8")
        )
    return AtomicProductStore(connection).merge_tables(
        target="canonical_aligned_subtitles",
        tables=(("canonical_aligned_subtitles", _GOLD_COLUMNS, values),),
        key_columns=("canonical_id", "gold_recipe_version"),
        keys=keys,
        fingerprint=fp_hasher.hexdigest(),
        rows=len(rows),
        context=context,
    )
