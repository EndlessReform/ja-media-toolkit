"""Read-only DuckLake queries and on-demand clip rendering for alignment review."""

from __future__ import annotations

from dataclasses import dataclass
import os
from pathlib import Path
import subprocess
import tempfile
from threading import Lock
from typing import Any

import duckdb

from ja_media_data.storage.bronze import BronzeStore, bronze_store_from_settings


_AUDIO_CACHE_DIR = Path(
    os.environ.get("JA_MEDIA_OPERATOR_AUDIO_CACHE", "/tmp/ja-media-operator-audio-cache")
)
_AUDIO_LOCK = Lock()


@dataclass(frozen=True)
class AlignmentCorpusSummary:
    """Aggregate counts across committed forced-alignment episodes."""

    total_episodes: int
    accepted: int
    needs_fallback: int
    no_usable_subtitle: int
    failed: int
    total_cues: int
    median_accepted_mad_s: float | None


@dataclass(frozen=True)
class AlignmentEpisodeSummary:
    """One episode row for the corpus-grain alignment triage table."""

    canonical_id: str
    series_id: str
    episode: str
    source_ext: str | None
    status: str
    reason: str
    local_mad_s: float | None
    local_inlier_ratio_1s: float | None
    median_offset_s: float | None
    span_ratio: float | None
    cue_count: int
    dropped_style_cues: int
    wall_s: float | None
    audio_sha256: str
    audio_duration_s: float | None
    subtitle_id: str | None
    recipe_version: str


@dataclass(frozen=True)
class AlignmentCueDetail:
    """One aligned cue row for episode inspection and clip playback."""

    cue_index: int
    source_index: int
    source_start_s: float
    source_end_s: float
    aligned_start_s: float
    aligned_end_s: float
    delta_start_s: float
    local_residual_s: float
    display_text: str
    alignment_text: str
    flags: str


@dataclass(frozen=True)
class AlignmentEpisodeDetail:
    """Full episode metadata, audio locator, and cue list."""

    episode: AlignmentEpisodeSummary
    audio_object_bucket: str | None
    audio_object_key: str | None
    audio_codec: str
    cues: tuple[AlignmentCueDetail, ...]
    outlier_count: int


def list_alignment_episodes(
    connection: duckdb.DuckDBPyConnection,
    *,
    status: str | None = None,
    series_id: str | None = None,
    source_ext: str | None = None,
    sort: str = "mad_desc",
    limit: int = 200,
) -> tuple[AlignmentCorpusSummary, tuple[AlignmentEpisodeSummary, ...]]:
    """Return summary counts and filtered forced-alignment episode rows."""

    if not _table_exists(connection, "forced_alignment_episodes"):
        empty = AlignmentCorpusSummary(0, 0, 0, 0, 0, 0, None)
        return empty, ()

    latest_cte = """
        WITH latest AS (
            SELECT *
            FROM forced_alignment_episodes
            QUALIFY row_number() OVER (
                PARTITION BY canonical_id
                ORDER BY computed_at DESC, recipe_version DESC
            ) = 1
        )
    """
    summary_row = connection.execute(
        latest_cte
        + """SELECT
               count(*),
               count(*) FILTER (WHERE status = 'accepted'),
               count(*) FILTER (WHERE status = 'needs_fallback'),
               count(*) FILTER (WHERE status = 'no_usable_subtitle'),
               count(*) FILTER (WHERE status = 'failed'),
               coalesce(sum(cue_count), 0),
               round(median(local_mad_s) FILTER (WHERE status = 'accepted'), 3)
           FROM latest"""
    ).fetchone()
    summary = AlignmentCorpusSummary(
        total_episodes=int(summary_row[0]),
        accepted=int(summary_row[1]),
        needs_fallback=int(summary_row[2]),
        no_usable_subtitle=int(summary_row[3]),
        failed=int(summary_row[4]),
        total_cues=int(summary_row[5]),
        median_accepted_mad_s=float(summary_row[6]) if summary_row[6] is not None else None,
    )

    clauses: list[str] = []
    params: list[Any] = []
    if status and status != "all":
        clauses.append("status = ?")
        params.append(status)
    if series_id:
        clauses.append("series_id = ?")
        params.append(series_id.strip())
    if source_ext and source_ext != "all":
        clauses.append("source_ext = ?")
        params.append(source_ext)

    where = f"WHERE {' AND '.join(clauses)}" if clauses else ""
    order_by = {
        "mad_desc": "local_mad_s DESC NULLS LAST, cast(series_id AS BIGINT), cast(episode AS INTEGER)",
        "inlier_asc": "local_inlier_ratio_1s ASC NULLS LAST, cast(series_id AS BIGINT), cast(episode AS INTEGER)",
        "series": "cast(series_id AS BIGINT), cast(episode AS INTEGER)",
    }.get(sort, "local_mad_s DESC NULLS LAST")

    rows = connection.execute(
        latest_cte
        + f"""SELECT canonical_id, series_id, episode, source_ext, status, reason,
                   local_mad_s, local_inlier_ratio_1s, median_offset_s, span_ratio,
                   cue_count, dropped_style_cues, wall_s, audio_sha256,
                   audio_duration_s, subtitle_id, recipe_version
            FROM latest
            {where}
            ORDER BY {order_by}
            LIMIT ?""",
        [*params, max(1, min(limit, 1000))],
    ).fetchall()
    return summary, tuple(AlignmentEpisodeSummary(*row) for row in rows)


def get_alignment_episode(
    connection: duckdb.DuckDBPyConnection,
    canonical_id: str,
    *,
    outliers_only: bool = False,
    residual_threshold_s: float = 1.0,
) -> AlignmentEpisodeDetail | None:
    """Load one episode's alignment summary, Bronze audio locator, and cues."""

    if not _table_exists(connection, "forced_alignment_episodes"):
        return None
    row = connection.execute(
        """SELECT e.canonical_id, e.series_id, e.episode, e.source_ext, e.status, e.reason,
                  e.local_mad_s, e.local_inlier_ratio_1s, e.median_offset_s, e.span_ratio,
                  e.cue_count, e.dropped_style_cues, e.wall_s, e.audio_sha256,
                  e.audio_duration_s, e.subtitle_id, e.recipe_version,
                  c.audio_object_bucket, c.audio_object_key, coalesce(c.audio_codec, 'ac3')
           FROM forced_alignment_episodes AS e
           LEFT JOIN canonical_episode_inputs AS c
             ON c.canonical_id = e.canonical_id
           WHERE e.canonical_id = ?
           ORDER BY e.computed_at DESC
           LIMIT 1""",
        [canonical_id],
    ).fetchone()
    if row is None:
        return None
    episode = AlignmentEpisodeSummary(*row[:17])
    cue_rows = connection.execute(
        """SELECT cue_index, source_index, source_start_s, source_end_s,
                  aligned_start_s, aligned_end_s, delta_start_s, local_residual_s,
                  display_text, alignment_text, flags
           FROM forced_alignment_cues
           WHERE canonical_id = ? AND recipe_version = ?
           ORDER BY cue_index""",
        [canonical_id, episode.recipe_version],
    ).fetchall()
    all_cues = [AlignmentCueDetail(*r) for r in cue_rows]
    outlier_count = sum(1 for c in all_cues if c.local_residual_s > residual_threshold_s)
    visible = (
        tuple(c for c in all_cues if c.local_residual_s > residual_threshold_s)
        if outliers_only
        else tuple(all_cues)
    )
    return AlignmentEpisodeDetail(
        episode=episode,
        audio_object_bucket=row[17],
        audio_object_key=row[18],
        audio_codec=str(row[19] or "ac3"),
        cues=visible,
        outlier_count=outlier_count,
    )


def render_episode_clip_mp3(
    *,
    audio_object_key: str,
    audio_sha256: str,
    audio_codec: str,
    start_s: float,
    end_s: float,
    pad_s: float = 0.4,
    bronze: BronzeStore | None = None,
) -> bytes:
    """Download episode audio once to local cache and slice one padded MP3 clip."""

    _AUDIO_CACHE_DIR.mkdir(parents=True, exist_ok=True)
    cache_id = audio_sha256 or audio_object_key.replace("/", "_")
    local_audio = _AUDIO_CACHE_DIR / f"{cache_id}.{audio_codec}"
    if not local_audio.is_file():
        store = bronze or bronze_store_from_settings()
        with _AUDIO_LOCK:
            if not local_audio.is_file():
                tmp = _AUDIO_CACHE_DIR / f".{cache_id}.{os.getpid()}.tmp"
                try:
                    store._client.download_file(store.bucket, audio_object_key, str(tmp))
                    tmp.replace(local_audio)
                except Exception:
                    tmp.unlink(missing_ok=True)
                    raise

    clip_start = max(0.0, start_s - pad_s)
    clip_dur = max(0.5, min(30.0, (end_s - start_s) + 2.0 * pad_s))
    with tempfile.NamedTemporaryFile(suffix=".mp3", delete=False) as handle:
        out_path = Path(handle.name)
    try:
        subprocess.run(
            [
                "ffmpeg", "-nostdin", "-hide_banner", "-loglevel", "error", "-y",
                "-ss", f"{clip_start:.3f}", "-t", f"{clip_dur:.3f}",
                "-i", str(local_audio),
                "-ac", "1", "-b:a", "96k",
                str(out_path),
            ],
            check=True,
        )
        return out_path.read_bytes()
    finally:
        out_path.unlink(missing_ok=True)


def _table_exists(connection: duckdb.DuckDBPyConnection, name: str) -> bool:
    rows = connection.execute("SHOW TABLES").fetchall()
    return any(str(r[0]) == name for r in rows)
