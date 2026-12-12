"""Dagster Silver asset for Chromaprint OP/ED ``episode_structural_segments``."""

from __future__ import annotations

from collections import Counter
import os

import dagster as dg

from ja_media_media.oped import OpedConfig

from ja_media_data.orchestration.dagster.metadata import (
    commit_context,
    event_metadata,
    input_heads,
)
from ja_media_data.orchestration.dagster.runtime import ProductRuntime
from ja_media_data.products.episode_structural_segments.compiler import (
    compile_series_structural_segments,
    make_bronze_downloader,
)
from ja_media_data.products.episode_structural_segments.models import (
    STRUCTURAL_SEGMENTS_RECIPE_VERSION,
)
from ja_media_data.products.episode_structural_segments.repository import (
    merge_structural_segments,
    select_stale_series,
)
from ja_media_data.settings import get_settings

RESOURCE = {"product_runtime"}


@dg.asset(
    name="episode_structural_segments",
    group_name="silver",
    code_version=STRUCTURAL_SEGMENTS_RECIPE_VERSION,
    deps=["canonical_episode_inputs"],
    required_resource_keys=RESOURCE,
    config_schema={
        "recipe_version": dg.Field(
            str,
            default_value=STRUCTURAL_SEGMENTS_RECIPE_VERSION,
            description="Target structural-segments recipe version.",
        ),
        "series_ids": dg.Field(
            [str],
            default_value=[],
            description="Optional allowlist of series_ids to process (empty = all stale series).",
        ),
        "force": dg.Field(
            bool,
            default_value=False,
            description="Recompute even when series_input_fingerprint matches existing rows.",
        ),
        "max_workers": dg.Field(
            int,
            default_value=0,
            description="Concurrent S3+fpcalc workers per series (0 = os.cpu_count()).",
        ),
        "inward_trim_s": dg.Field(
            float,
            default_value=0.0,
            description="Optional conservative inward margin in seconds applied to both edges.",
        ),
    },
)
def episode_structural_segments(context) -> dg.MaterializeResult:
    """Detect within-series OP/ED intervals for all stale canonical series."""
    runtime: ProductRuntime = context.resources.product_runtime
    repository = runtime.product_repository()
    cfg = context.op_config
    recipe_version = str(cfg["recipe_version"])
    series_filter = [str(s) for s in cfg["series_ids"]] or None
    force = bool(cfg["force"])
    max_workers = int(cfg["max_workers"]) or (os.cpu_count() or 4)
    oped_cfg = OpedConfig(inward_trim_s=float(cfg["inward_trim_s"]))

    stale = select_stale_series(
        repository.connection,
        recipe_version=recipe_version,
        series_ids=series_filter,
        force=force,
    )
    if not stale:
        context.log.info("No stale multi-episode series for recipe_version=%s", recipe_version)
        return dg.MaterializeResult(
            metadata={"series_processed": 0, "segments_written": 0, "recipe_version": recipe_version}
        )

    downloader = make_bronze_downloader(get_settings().bronze)
    heads = input_heads(repository, "canonical_episode_inputs")
    total_rows = 0
    kind_counts: Counter[str] = Counter()
    last_commit = None

    for idx, (sid, episodes) in enumerate(stale.items(), start=1):
        rows = compile_series_structural_segments(
            episodes,
            downloader=downloader,
            config=oped_cfg,
            recipe_version=recipe_version,
            max_workers=max_workers,
        )
        last_commit = merge_structural_segments(
            repository.connection,
            rows,
            processed_series_ids=[sid],
            recipe_version=recipe_version,
            context=commit_context(
                context,
                target="episode_structural_segments",
                recipe_revision=recipe_version,
                input_heads=heads,
            ),
        )
        total_rows += len(rows)
        for row in rows:
            kind_counts[row.kind] += 1
        context.log.info(
            "Committed series %s (%d/%d): %d episodes -> %d segments",
            sid,
            idx,
            len(stale),
            len(episodes),
            len(rows),
        )

    return dg.MaterializeResult(
        metadata=event_metadata(
            repository,
            target="episode_structural_segments",
            written=bool(last_commit and last_commit.written),
            rows=total_rows,
            extra={
                "series_processed": len(stale),
                "op_segments": kind_counts["op"],
                "ed_segments": kind_counts["ed"],
                "recipe_version": recipe_version,
            },
        )
    )
