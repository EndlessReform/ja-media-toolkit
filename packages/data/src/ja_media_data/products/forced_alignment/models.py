"""Immutable Silver records for episode-level and cue-level forced alignments."""

from __future__ import annotations

from dataclasses import dataclass


FORCED_ALIGNMENT_RECIPE_VERSION = "cohere-transcribe-2-pass2-v2"


@dataclass(frozen=True)
class CanonicalEpisodeSource:
    """One canonical episode row selected for forced alignment."""

    canonical_id: str
    namespace: str
    series_id: str
    episode: str
    audio_capture_id: str
    manifest_bucket: str
    manifest_key: str
    audio_object_bucket: str
    audio_object_key: str
    audio_codec: str
    input_fingerprint: str


@dataclass(frozen=True)
class ForcedAlignmentCueRow:
    """One aligned subtitle cue belonging to a canonical episode."""

    canonical_id: str
    recipe_version: str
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
class ForcedAlignmentEpisodeRow:
    """Episode-level provenance, status, and alignment quality summary."""

    canonical_id: str
    namespace: str
    series_id: str
    episode: str
    audio_capture_id: str
    audio_sha256: str
    audio_duration_s: float | None
    subtitle_id: str | None
    subtitle_sha256: str | None
    source_ext: str | None
    candidate_rank: int | None
    status: str
    reason: str
    local_mad_s: float | None
    local_inlier_ratio_1s: float | None
    median_offset_s: float | None
    span_ratio: float | None
    cue_count: int
    dropped_style_cues: int
    wall_s: float | None
    marker_key: str | None
    input_fingerprint: str
    recipe_version: str


@dataclass(frozen=True)
class CompiledForcedAlignmentBatch:
    """One checkpoint batch of episode summaries and cue timings ready to merge."""

    episodes: tuple[ForcedAlignmentEpisodeRow, ...]
    cues: tuple[ForcedAlignmentCueRow, ...]
    fingerprint: str
