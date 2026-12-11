"""Dagster multi-asset for Silver forced-alignment episodes and aligned cues."""

from __future__ import annotations

from collections import Counter
import os

import dagster as dg

from ja_media_core.kitsunekko import HttpKitsunekkoSubtitlesClient
from ja_media_data.orchestration.dagster.metadata import (
    commit_context,
    event_metadata,
    input_heads,
)
from ja_media_data.orchestration.dagster.runtime import ProductRuntime
from ja_media_data.products.forced_alignment.models import (
    FORCED_ALIGNMENT_RECIPE_VERSION,
)
from ja_media_data.products.forced_alignment.repository import (
    merge_forced_alignment_batch,
    select_eligible_episodes,
)
from ja_media_data.products.forced_alignment.runner import (
    CohereHttpAdapterClient,
    align_episodes_in_checkpoints,
)
from ja_media_data.settings import get_settings


RESOURCE = {"product_runtime"}


@dg.multi_asset(
    name="forced_alignments",
    outs={
        "forced_alignment_episodes": dg.AssetOut(
            group_name="silver",
            code_version=FORCED_ALIGNMENT_RECIPE_VERSION,
        ),
        "forced_alignment_cues": dg.AssetOut(
            group_name="silver",
            code_version=FORCED_ALIGNMENT_RECIPE_VERSION,
        ),
    },
    deps=["canonical_episode_inputs"],
    required_resource_keys=RESOURCE,
    config_schema={
        "limit": dg.Field(
            int,
            default_value=100,
            description="Maximum missing/stale canonical episodes to align in this run (<=0 for all).",
        ),
        "checkpoint_size": dg.Field(
            int,
            default_value=500,
            description="Number of episodes per atomic DuckLake checkpoint commit.",
        ),
        "concurrency": dg.Field(
            int,
            default_value=3,
            description="Concurrent bsz=1 /align requests pipelined to the Cohere adapter.",
        ),
        "adapter_url": dg.Field(
            str,
            default_value="",
            description="Optional override for Cohere adapter base URL.",
        ),
    },
)
def forced_alignments(context):
    """Select Japanese subtitles, align with Cohere, and merge in 500-episode checkpoints."""

    runtime: ProductRuntime = context.resources.product_runtime
    repository = runtime.product_repository()
    heads = input_heads(repository, "canonical_inputs")

    cfg = context.op_config
    limit = int(cfg["limit"])
    checkpoint_size = int(cfg["checkpoint_size"])
    concurrency = int(cfg["concurrency"])
    adapter_url = (
        str(cfg["adapter_url"]).strip()
        or get_settings().services.cohere_adapter_url
        or os.environ.get("COHERE_ALIGNER_BASE_URL", "").strip()
    )
    if not adapter_url:
        raise dg.Failure(
            description=(
                "cohere_adapter_url is not configured; set services.cohere_adapter_url, "
                "COHERE_ALIGNER_BASE_URL, or op config adapter_url"
            )
        )

    sources = select_eligible_episodes(
        repository.connection,
        recipe_version=FORCED_ALIGNMENT_RECIPE_VERSION,
        limit=limit if limit > 0 else None,
    )
    aligner = CohereHttpAdapterClient(adapter_url)
    kitsunekko = HttpKitsunekkoSubtitlesClient(timeout_s=30.0)
    markers = runtime.markers or (
        runtime.lid_handoff.markers if runtime.lid_handoff is not None else None
    )

    status_counts: Counter[str] = Counter()
    total_episodes = 0
    total_cues = 0
    checkpoints = 0
    written = False

    for batch in align_episodes_in_checkpoints(
        sources,
        aligner=aligner,
        kitsunekko=kitsunekko,
        markers=markers,
        recipe_version=FORCED_ALIGNMENT_RECIPE_VERSION,
        concurrency=concurrency,
        checkpoint_size=checkpoint_size,
    ):
        committed = merge_forced_alignment_batch(
            repository.connection,
            batch,
            commit_context(
                context,
                target="forced_alignments",
                recipe_revision=FORCED_ALIGNMENT_RECIPE_VERSION,
                input_heads=heads,
            ),
        )
        written = written or committed.written
        checkpoints += 1
        total_episodes += len(batch.episodes)
        total_cues += len(batch.cues)
        for ep in batch.episodes:
            status_counts[ep.status] += 1

    ep_meta = event_metadata(
        repository,
        target="forced_alignments",
        written=written,
        rows=total_episodes,
        extra={
            "selected": len(sources),
            "checkpoints": checkpoints,
            "total_cues": total_cues,
            **{f"status_{k}": v for k, v in sorted(status_counts.items())},
        },
    )
    cue_meta = event_metadata(
        repository,
        target="forced_alignments",
        written=written,
        rows=total_cues,
        extra={"episodes": total_episodes, "checkpoints": checkpoints},
    )
    yield dg.Output(None, output_name="forced_alignment_episodes", metadata=ep_meta)
    yield dg.Output(None, output_name="forced_alignment_cues", metadata=cue_meta)
