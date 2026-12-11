"""Data contracts for Gold canonical aligned subtitles and ASR segmenting."""

from __future__ import annotations

from dataclasses import dataclass


GOLD_SUBTITLES_RECIPE_VERSION = "gold-aligned-v1"
GOLD_MANIFEST_SCHEMA_VERSION = "1.0"


@dataclass(frozen=True)
class GoldCue:
    """One model-agnostic aligned cue inside a Gold episode manifest."""

    cue_index: int
    source_index: int
    start_s: float
    end_s: float
    duration_s: float
    text: str
    display_text: str
    local_residual_s: float
    chars_per_s: float
    flags: tuple[str, ...]
    is_series_repeat: bool
    benchmark_eligible: bool


@dataclass(frozen=True)
class GoldEpisodeManifest:
    """Self-contained episode-level Gold manifest persisted as JSON in S3."""

    schema_version: str
    gold_recipe_version: str
    source_recipe_version: str
    canonical_id: str
    namespace: str
    series_id: str
    episode: str
    split: str
    source_ext: str
    subtitle_id: str
    subtitle_sha256: str
    audio_capture_id: str
    audio_sha256: str
    audio_object_bucket: str
    audio_object_key: str
    audio_codec: str | None
    audio_duration_s: float | None
    local_mad_s: float
    local_inlier_ratio_1s: float
    total_cues: int
    gold_cue_count: int
    gold_speech_s: float
    cues: tuple[GoldCue, ...]


@dataclass(frozen=True)
class GoldEpisodeRow:
    """One episode-grain row committed to Gold ``canonical_aligned_subtitles``."""

    canonical_id: str
    namespace: str
    series_id: str
    episode: str
    split: str
    source_recipe_version: str
    gold_recipe_version: str
    source_ext: str
    subtitle_id: str
    subtitle_sha256: str
    audio_capture_id: str
    audio_sha256: str
    audio_object_bucket: str
    audio_object_key: str
    audio_codec: str | None
    audio_duration_s: float | None
    local_mad_s: float
    local_inlier_ratio_1s: float
    total_cues: int
    gold_cue_count: int
    gold_speech_s: float
    srt_object_bucket: str
    srt_object_key: str
    srt_sha256: str
    manifest_object_bucket: str
    manifest_object_key: str
    manifest_sha256: str


@dataclass(frozen=True)
class AsrSegment:
    """One model-configurable contiguous speech segment derived from Gold cues."""

    segment_index: int
    start_s: float
    end_s: float
    duration_s: float
    text: str
    cue_indices: tuple[int, ...]
