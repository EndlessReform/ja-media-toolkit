"""Dagster asset promoting accepted Silver forced alignments to Gold v1."""

from __future__ import annotations

from collections import Counter

import dagster as dg

from ja_media_data.orchestration.dagster.metadata import (
    commit_context,
    event_metadata,
    input_heads,
)
from ja_media_data.orchestration.dagster.runtime import ProductRuntime
from ja_media_data.products.canonical_aligned_subtitles.compiler import (
    publish_gold_manifests,
)
from ja_media_data.products.canonical_aligned_subtitles.models import (
    GOLD_SUBTITLES_RECIPE_VERSION,
)
from ja_media_data.products.canonical_aligned_subtitles.repository import (
    commit_gold_episodes,
    compile_gold_manifests_from_silver,
)
from ja_media_data.products.forced_alignment.models import (
    FORCED_ALIGNMENT_RECIPE_VERSION,
)


RESOURCE = {"product_runtime"}


@dg.asset(
    name="canonical_aligned_subtitles",
    group_name="gold",
    code_version=GOLD_SUBTITLES_RECIPE_VERSION,
    deps=["forced_alignment_episodes", "forced_alignment_cues"],
    required_resource_keys=RESOURCE,
    config_schema={
        "source_recipe_version": dg.Field(
            str,
            default_value=FORCED_ALIGNMENT_RECIPE_VERSION,
            description="Silver forced_alignment recipe_version to promote to Gold.",
        ),
        "gold_recipe_version": dg.Field(
            str,
            default_value=GOLD_SUBTITLES_RECIPE_VERSION,
            description="Target Gold recipe version tag.",
        ),
        "max_workers": dg.Field(
            int,
            default_value=16,
            description="Concurrent S3 upload workers for per-episode .srt/.json artifacts.",
        ),
    },
)
def canonical_aligned_subtitles(context):
    """Promote accepted Silver alignments into Gold episode table + S3 .srt/.json artifacts."""

    runtime: ProductRuntime = context.resources.product_runtime
    repository = runtime.product_repository()
    store = runtime.gold_artifacts
    if store is None:
        raise dg.Failure(
            description="gold_artifacts S3 store is not configured; check ducklake.data_path and s3_endpoint_url"
        )

    cfg = context.op_config
    source_recipe = str(cfg["source_recipe_version"])
    gold_recipe = str(cfg["gold_recipe_version"])
    max_workers = int(cfg["max_workers"])

    heads = input_heads(repository, "forced_alignments")
    manifests = compile_gold_manifests_from_silver(
        repository.connection,
        source_recipe_version=source_recipe,
        gold_recipe_version=gold_recipe,
    )
    if not manifests:
        raise dg.Failure(
            description=f"No accepted forced_alignment_episodes found for recipe {source_recipe!r}"
        )

    rows = publish_gold_manifests(
        manifests,
        store=store,
        gold_recipe_version=gold_recipe,
        max_workers=max_workers,
    )
    commit = commit_gold_episodes(
        repository.connection,
        rows,
        commit_context(
            context,
            target="canonical_aligned_subtitles",
            recipe_revision=gold_recipe,
            input_heads=heads,
        ),
    )

    split_counts = Counter(r.split for r in rows)
    total_gold_cues = sum(r.gold_cue_count for r in rows)
    total_gold_hours = round(sum(r.gold_speech_s for r in rows) / 3600.0, 2)
    meta = event_metadata(
        repository,
        target="canonical_aligned_subtitles",
        written=commit.written,
        rows=len(rows),
        extra={
            "source_recipe_version": source_recipe,
            "gold_recipe_version": gold_recipe,
            "episodes": len(rows),
            "series": len({r.series_id for r in rows}),
            "train_episodes": split_counts.get("train", 0),
            "val_episodes": split_counts.get("val", 0),
            "test_episodes": split_counts.get("test", 0),
            "gold_cue_count": total_gold_cues,
            "gold_speech_hours": total_gold_hours,
        },
    )
    return dg.Output(None, metadata=meta)
