"""DuckLake reads from ``canonical_episode_inputs`` and atomic Silver commits."""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Sequence
from dataclasses import asdict
import hashlib

import duckdb

from ja_media_data.products.atomic import (
    AtomicProductStore,
    MaterializationContext,
    ProductCommitResult,
)
from ja_media_data.products.episode_structural_segments.models import (
    STRUCTURAL_SEGMENTS_RECIPE_VERSION,
    SeriesEpisodeAudio,
    StructuralSegmentRow,
    compute_series_fingerprint,
)

_COLUMNS = (
    "canonical_id",
    "namespace",
    "series_id",
    "episode",
    "audio_capture_id",
    "kind",
    "cluster_label",
    "start_s",
    "end_s",
    "duration_s",
    "audio_duration_s",
    "mean_sim",
    "peer_count",
    "series_input_fingerprint",
    "recipe_version",
)


def select_stale_series(
    connection: duckdb.DuckDBPyConnection,
    *,
    recipe_version: str = STRUCTURAL_SEGMENTS_RECIPE_VERSION,
    series_ids: Sequence[str] | None = None,
    force: bool = False,
) -> dict[str, tuple[SeriesEpisodeAudio, ...]]:
    """Select canonical multi-episode series missing or stale for ``recipe_version``."""
    rows = connection.execute(
        """
        SELECT canonical_id, namespace, series_id, episode,
               audio_capture_id, audio_object_bucket, audio_object_key,
               input_fingerprint
        FROM canonical_episode_inputs
        WHERE audio_object_bucket IS NOT NULL
          AND audio_object_key IS NOT NULL
        ORDER BY series_id, canonical_id
        """
    ).fetchall()

    filter_set = {str(s) for s in series_ids} if series_ids else None
    by_series: dict[str, list[SeriesEpisodeAudio]] = defaultdict(list)
    for r in rows:
        sid = str(r[2])
        if filter_set is not None and sid not in filter_set:
            continue
        by_series[sid].append(
            SeriesEpisodeAudio(
                canonical_id=str(r[0]),
                namespace=str(r[1]),
                series_id=sid,
                episode=str(r[3]),
                audio_capture_id=str(r[4]),
                audio_object_bucket=str(r[5]),
                audio_object_key=str(r[6]),
                input_fingerprint=str(r[7]),
            )
        )

    existing_fps: dict[str, set[str]] = defaultdict(set)
    if not force:
        for sid, fp in connection.execute(
            """
            SELECT DISTINCT series_id, series_input_fingerprint
            FROM episode_structural_segments
            WHERE recipe_version = ?
            """,
            [recipe_version],
        ).fetchall():
            existing_fps[str(sid)].add(str(fp))

    stale: dict[str, tuple[SeriesEpisodeAudio, ...]] = {}
    for sid, eps in sorted(by_series.items()):
        if len(eps) < 2:
            continue
        cur_fp = compute_series_fingerprint(eps)
        if not force and existing_fps.get(sid) == {cur_fp}:
            continue
        stale[sid] = tuple(eps)
    return stale


def merge_structural_segments(
    connection: duckdb.DuckDBPyConnection,
    rows: Sequence[StructuralSegmentRow],
    *,
    processed_series_ids: Sequence[str],
    recipe_version: str = STRUCTURAL_SEGMENTS_RECIPE_VERSION,
    context: MaterializationContext,
) -> ProductCommitResult:
    """Atomically replace OP/ED rows for ``processed_series_ids`` under ``recipe_version``."""
    values = [tuple(asdict(row)[col] for col in _COLUMNS) for row in rows]
    keys = [(str(sid), recipe_version) for sid in sorted(set(processed_series_ids))]

    hasher = hashlib.sha256()
    for row in sorted(rows, key=lambda r: (r.series_id, r.canonical_id, r.kind)):
        hasher.update(
            f"{row.canonical_id}:{row.kind}:{row.start_s}:{row.end_s}:{row.recipe_version}\n".encode(
                "utf-8"
            )
        )
    return AtomicProductStore(connection).merge_tables(
        target="episode_structural_segments",
        tables=(("episode_structural_segments", _COLUMNS, values),),
        key_columns=("series_id", "recipe_version"),
        keys=keys,
        fingerprint=hasher.hexdigest(),
        rows=len(rows),
        context=context,
    )
