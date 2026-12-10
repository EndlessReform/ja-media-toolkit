"""Selection and atomic DuckLake persistence for forced-alignment checkpoints."""

from __future__ import annotations

from dataclasses import asdict

import duckdb

from ja_media_data.products.atomic import AtomicProductStore
from ja_media_data.products.forced_alignment.models import (
    CanonicalEpisodeSource,
    CompiledForcedAlignmentBatch,
    FORCED_ALIGNMENT_RECIPE_VERSION,
)
from ja_media_data.products.materialization import (
    MaterializationContext,
    ProductCommitResult,
)


_EPISODE_COLUMNS = (
    "canonical_id",
    "namespace",
    "series_id",
    "episode",
    "audio_capture_id",
    "audio_sha256",
    "audio_duration_s",
    "subtitle_id",
    "subtitle_sha256",
    "source_ext",
    "candidate_rank",
    "status",
    "reason",
    "local_mad_s",
    "local_inlier_ratio_1s",
    "median_offset_s",
    "span_ratio",
    "cue_count",
    "dropped_style_cues",
    "wall_s",
    "marker_key",
    "input_fingerprint",
    "recipe_version",
)

_CUE_COLUMNS = (
    "canonical_id",
    "recipe_version",
    "cue_index",
    "source_index",
    "source_start_s",
    "source_end_s",
    "aligned_start_s",
    "aligned_end_s",
    "delta_start_s",
    "local_residual_s",
    "display_text",
    "alignment_text",
    "flags",
)


def select_eligible_episodes(
    connection: duckdb.DuckDBPyConnection,
    *,
    recipe_version: str = FORCED_ALIGNMENT_RECIPE_VERSION,
    limit: int | None = None,
) -> tuple[CanonicalEpisodeSource, ...]:
    """Select canonical AniList episodes missing or stale for ``recipe_version``."""

    sql = """
        SELECT canonical.canonical_id,
               canonical.namespace,
               canonical.series_id,
               canonical.episode,
               canonical.audio_capture_id,
               canonical.manifest_bucket,
               canonical.manifest_key,
               canonical.audio_object_bucket,
               canonical.audio_object_key,
               coalesce(canonical.audio_codec, 'ac3'),
               canonical.input_fingerprint
        FROM canonical_episode_inputs AS canonical
        LEFT JOIN forced_alignment_episodes AS existing
          ON existing.canonical_id = canonical.canonical_id
         AND existing.recipe_version = ?
        WHERE canonical.namespace = 'anilist'
          AND regexp_full_match(canonical.series_id, '[1-9][0-9]*')
          AND regexp_full_match(canonical.episode, '[1-9][0-9]*')
          AND (
              existing.canonical_id IS NULL
              OR existing.input_fingerprint <> canonical.input_fingerprint
              OR existing.status = 'failed'
          )
        ORDER BY cast(canonical.series_id AS BIGINT), cast(canonical.episode AS INTEGER)
    """
    params: list[object] = [recipe_version]
    if limit is not None:
        if limit < 1:
            raise ValueError("limit must be positive")
        sql += " LIMIT ?"
        params.append(limit)
    rows = connection.execute(sql, params).fetchall()
    return tuple(CanonicalEpisodeSource(*row) for row in rows)


def merge_forced_alignment_batch(
    connection: duckdb.DuckDBPyConnection,
    batch: CompiledForcedAlignmentBatch,
    context: MaterializationContext,
) -> ProductCommitResult:
    """Atomically merge one checkpoint batch into both forced-alignment Silver tables."""

    episode_values = [
        tuple(asdict(ep)[col] for col in _EPISODE_COLUMNS) for ep in batch.episodes
    ]
    cue_values = [
        tuple(asdict(cue)[col] for col in _CUE_COLUMNS) for cue in batch.cues
    ]
    keys = [(ep.canonical_id, ep.recipe_version) for ep in batch.episodes]
    return AtomicProductStore(connection).merge_tables(
        target="forced_alignments",
        tables=(
            ("forced_alignment_episodes", _EPISODE_COLUMNS, episode_values),
            ("forced_alignment_cues", _CUE_COLUMNS, cue_values),
        ),
        key_columns=("canonical_id", "recipe_version"),
        keys=keys,
        fingerprint=batch.fingerprint,
        rows=len(batch.episodes),
        context=context,
    )
