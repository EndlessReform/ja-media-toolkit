"""Unit tests for Silver ``episode_structural_segments`` repository & Dagster graph."""

from __future__ import annotations

from datetime import datetime, timezone
from pathlib import Path

import duckdb

from ja_media_data.lakehouse.catalog import apply_schema
from ja_media_data.orchestration.dagster.definitions import build_definitions
from ja_media_data.products.atomic import MaterializationContext
from ja_media_data.products.episode_structural_segments.models import (
    STRUCTURAL_SEGMENTS_RECIPE_VERSION,
    StructuralSegmentRow,
    compute_series_fingerprint,
)
from ja_media_data.products.episode_structural_segments.repository import (
    merge_structural_segments,
    select_stale_series,
)


def _fresh_catalog(tmp_path: Path) -> duckdb.DuckDBPyConnection:
    con = duckdb.connect(":memory:")
    con.execute("LOAD ducklake")
    meta = tmp_path / "meta.ducklake"
    data = tmp_path / "data"
    data.mkdir()
    con.execute(f"ATTACH 'ducklake:{meta}' AS dl (DATA_PATH '{data}')")
    con.execute("USE dl")
    apply_schema(con)
    return con


def _seed_canonical_episode(
    con: duckdb.DuckDBPyConnection,
    *,
    canonical_id: str,
    series_id: str,
    episode: str,
    input_fp: str = "fp1",
) -> None:
    now = datetime(2026, 12, 11, tzinfo=timezone.utc)
    con.execute(
        """
        INSERT INTO canonical_episode_inputs (
            canonical_id, namespace, series_id, episode, audio_capture_id,
            binding_id, binding_source, manifest_bucket, manifest_key,
            manifest_etag, manifest_modified_at, input_fingerprint,
            computed_at, run_id, audio_object_bucket, audio_object_key
        ) VALUES (?, 'anilist', ?, ?, 'cap-1', 'bind-1', 'auto',
                  'bronze', 'm.json', 'etag', ?, ?, ?, 'run-0', 'bronze', ?)
        """,
        [
            canonical_id,
            series_id,
            episode,
            now,
            input_fp,
            now,
            f"audio/{canonical_id}.ac3",
        ],
    )


def test_select_stale_series_and_atomic_series_merge(tmp_path: Path) -> None:
    con = _fresh_catalog(tmp_path)
    # Series 100: 2 episodes (eligible)
    _seed_canonical_episode(con, canonical_id="c-100-1", series_id="100", episode="1")
    _seed_canonical_episode(con, canonical_id="c-100-2", series_id="100", episode="2")
    # Series 200: 1 episode (ineligible, <2 episodes)
    _seed_canonical_episode(con, canonical_id="c-200-1", series_id="200", episode="1")

    stale = select_stale_series(con)
    assert list(stale.keys()) == ["100"]
    assert len(stale["100"]) == 2

    fp_100 = compute_series_fingerprint(stale["100"])
    rows = [
        StructuralSegmentRow(
            canonical_id="c-100-1",
            namespace="anilist",
            series_id="100",
            episode="1",
            audio_capture_id="cap-1",
            kind="op",
            cluster_label="OP-1",
            start_s=10.0,
            end_s=100.0,
            duration_s=90.0,
            audio_duration_s=1440.0,
            mean_sim=0.92,
            peer_count=1,
            series_input_fingerprint=fp_100,
            recipe_version=STRUCTURAL_SEGMENTS_RECIPE_VERSION,
        )
    ]
    ctx = MaterializationContext(
        attempt_id="att-1",
        pipeline_run_id="run-1",
        recipe_revision=STRUCTURAL_SEGMENTS_RECIPE_VERSION,
        build_key="test-build",
        input_heads={"canonical_episode_inputs": "head-1"},
    )
    res = merge_structural_segments(
        con,
        rows,
        processed_series_ids=["100"],
        context=ctx,
    )
    assert res.written is True
    assert res.rows == 1

    # Unchanged series is no longer stale
    assert select_stale_series(con) == {}
    # Force recompute re-selects it
    assert list(select_stale_series(con, force=True).keys()) == ["100"]

    # Adding a 3rd episode invalidates Series 100 automatically
    _seed_canonical_episode(con, canonical_id="c-100-3", series_id="100", episode="3")
    stale_after = select_stale_series(con)
    assert list(stale_after.keys()) == ["100"]
    assert len(stale_after["100"]) == 3


def test_dagster_definitions_include_structural_segments() -> None:
    defs = build_definitions()
    asset_keys = {k.to_user_string() for k in defs.resolve_all_asset_keys()}
    assert "episode_structural_segments" in asset_keys
    job_names = {j.name for j in defs.jobs}
    assert "structural_segments_from_canonical" in job_names
