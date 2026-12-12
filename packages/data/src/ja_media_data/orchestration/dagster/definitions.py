"""Loadable data-control-plane assets, jobs, and resources."""

from __future__ import annotations

import dagster as dg

from ja_media_data.campaigns import CAMPAIGNS
from ja_media_data.orchestration.dagster.assets import (
    accepted_bindings,
    binding_overrides,
    bronze_manifests,
    canonical_inputs,
    episode_resolution,
)
from ja_media_data.orchestration.dagster.lid_asset import subtitle_lid
from ja_media_data.orchestration.dagster.forced_alignment_asset import forced_alignments
from ja_media_data.orchestration.dagster.gold_subtitles_asset import (
    canonical_aligned_subtitles,
)
from ja_media_data.orchestration.dagster.structural_segments_asset import (
    episode_structural_segments,
)
from ja_media_data.orchestration.dagster.audio_eligibility_asset import (
    capture_audio_eligibility,
)
from ja_media_data.orchestration.dagster.canary import resolution_canary_job
from ja_media_data.orchestration.dagster.runtime import (
    canary_runtime_resource,
    product_runtime_resource,
)


ASSETS = (
    bronze_manifests,
    binding_overrides,
    episode_resolution,
    capture_audio_eligibility,
    accepted_bindings,
    canonical_inputs,
    subtitle_lid,
    forced_alignments,
    episode_structural_segments,
    canonical_aligned_subtitles,
)

observe_campaign_inputs = dg.define_asset_job(
    name="observe_campaign_inputs",
    selection=dg.AssetSelection.assets("bronze_manifests", "binding_overrides"),
    executor_def=dg.in_process_executor,
)

# Acceptance publishes canonical identity immediately. Subtitle LID is optional
# enrichment with its own runtime and failure modes, so it stays in the dedicated job.
canonicalization_from_acceptance = dg.define_asset_job(
    name="canonicalization_from_acceptance",
    selection=dg.AssetSelection.assets(
        "canonical_episode_inputs",
        "canonical_subtitle_inputs",
    ).required_multi_asset_neighbors(),
    executor_def=dg.in_process_executor,
    tags={
        "ja_media/campaign": "canonicalization",
        "ja_media/from": "canonical_inputs",
    },
)

subtitle_lid_from_canonical = dg.define_asset_job(
    name="subtitle_lid_from_canonical",
    selection=dg.AssetSelection.assets("subtitle_language_results"),
    executor_def=dg.in_process_executor,
    tags={
        "ja_media/campaign": "subtitle-lid",
        "ja_media/from": "canonical_subtitle_inputs",
    },
)

forced_alignments_from_canonical = dg.define_asset_job(
    name="forced_alignments_from_canonical",
    selection=dg.AssetSelection.assets(
        "forced_alignment_episodes",
        "forced_alignment_cues",
    ).required_multi_asset_neighbors(),
    executor_def=dg.in_process_executor,
    tags={
        "ja_media/campaign": "forced-alignment",
        "ja_media/from": "canonical_episode_inputs",
    },
)

gold_subtitles_from_alignments = dg.define_asset_job(
    name="gold_subtitles_from_alignments",
    selection=dg.AssetSelection.assets("canonical_aligned_subtitles"),
    executor_def=dg.in_process_executor,
    tags={
        "ja_media/campaign": "gold-subtitles",
        "ja_media/from": "forced_alignments",
    },
)

structural_segments_from_canonical = dg.define_asset_job(
    name="structural_segments_from_canonical",
    selection=dg.AssetSelection.assets("episode_structural_segments"),
    executor_def=dg.in_process_executor,
    tags={
        "ja_media/campaign": "structural-segments",
        "ja_media/from": "canonical_episode_inputs",
    },
)


def build_definitions(
    *,
    product_runtime: object = product_runtime_resource,
    canary_runtime: object = canary_runtime_resource,
) -> dg.Definitions:
    """Build production or injected definitions from the same asset graph."""

    return dg.Definitions(
        assets=ASSETS,
        jobs=(
            observe_campaign_inputs,
            *(campaign.job for campaign in CAMPAIGNS),
            canonicalization_from_acceptance,
            subtitle_lid_from_canonical,
            forced_alignments_from_canonical,
            structural_segments_from_canonical,
            gold_subtitles_from_alignments,
            resolution_canary_job,
        ),
        resources={
            "product_runtime": product_runtime,
            "canary_runtime": canary_runtime,
        },
    )


defs = build_definitions()
