"""Typed contracts for Silver ``episode_structural_segments``."""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
import hashlib

STRUCTURAL_SEGMENTS_RECIPE_VERSION = "structural_segments_chromaprint_v1"


@dataclass(frozen=True)
class SeriesEpisodeAudio:
    """Canonical episode audio pointer read from ``canonical_episode_inputs``."""

    canonical_id: str
    namespace: str
    series_id: str
    episode: str
    audio_capture_id: str
    audio_object_bucket: str
    audio_object_key: str
    input_fingerprint: str


@dataclass(frozen=True)
class StructuralSegmentRow:
    """One detected OP or ED interval row for ``episode_structural_segments``."""

    canonical_id: str
    namespace: str
    series_id: str
    episode: str
    audio_capture_id: str
    kind: str
    cluster_label: str
    start_s: float
    end_s: float
    duration_s: float
    audio_duration_s: float
    mean_sim: float
    peer_count: int
    series_input_fingerprint: str
    recipe_version: str


def compute_series_fingerprint(episodes: Sequence[SeriesEpisodeAudio]) -> str:
    """Deterministic SHA-256 fingerprint of a series' canonical episode audio inputs."""
    hasher = hashlib.sha256()
    for ep in sorted(episodes, key=lambda item: item.canonical_id):
        hasher.update(
            f"{ep.canonical_id}:{ep.audio_object_bucket}/{ep.audio_object_key}:{ep.input_fingerprint}\n".encode(
                "utf-8"
            )
        )
    return hasher.hexdigest()
