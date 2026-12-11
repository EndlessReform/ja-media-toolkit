"""Gold canonical aligned subtitles product and model-configurable ASR segmenter."""

from ja_media_data.products.canonical_aligned_subtitles.models import (
    GOLD_MANIFEST_SCHEMA_VERSION,
    GOLD_SUBTITLES_RECIPE_VERSION,
    AsrSegment,
    GoldCue,
    GoldEpisodeManifest,
    GoldEpisodeRow,
)
from ja_media_data.products.canonical_aligned_subtitles.segments import (
    build_asr_segments,
)
from ja_media_data.products.canonical_aligned_subtitles.splits import (
    SeriesSummary,
    assign_series_splits,
)

__all__ = [
    "AsrSegment",
    "GOLD_MANIFEST_SCHEMA_VERSION",
    "GOLD_SUBTITLES_RECIPE_VERSION",
    "GoldCue",
    "GoldEpisodeManifest",
    "GoldEpisodeRow",
    "SeriesSummary",
    "assign_series_splits",
    "build_asr_segments",
]
