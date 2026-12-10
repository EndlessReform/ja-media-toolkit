"""HTTP adapter client and piecewise-tolerant residual scorer for forced alignment."""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
import statistics
from typing import Any, Protocol

import httpx

from ja_media_data.products.forced_alignment.candidates import PreparedCue


class AlignmentAdapterClient(Protocol):
    """Minimal contract for caching Bronze audio and aligning one full episode."""

    def cache_audio(
        self, *, bucket: str, key: str, codec: str, sha256: str | None = None
    ) -> tuple[str, float]:
        """Ensure audio is cached on the GPU box and return ``(audio_sha256, duration_s)``."""
        ...

    def align_episode(
        self,
        *,
        audio_id: str,
        duration_s: float,
        cues: Sequence[PreparedCue],
    ) -> list[tuple[float, float]]:
        """Return aligned ``(start_s, end_s)`` for each cue in order."""
        ...


@dataclass(frozen=True)
class ResidualSummary:
    """Piecewise-tolerant episode and per-cue alignment quality metrics."""

    local_mad_s: float
    local_inlier_ratio_1s: float
    median_offset_s: float
    per_cue_residuals: tuple[float, ...]


def score_alignment_residuals(
    source_starts: Sequence[float],
    aligned_starts: Sequence[float],
    *,
    window: int = 21,
) -> ResidualSummary:
    """Score alignment consistency using rolling-window median offsets and local MAD.

    Rolling-window medians absorb piecewise commercial-break cuts cleanly while
    exposing monotonic CTC cursor runaways and isolated drifted cues.
    """

    if len(source_starts) != len(aligned_starts) or not source_starts:
        raise ValueError("source_starts and aligned_starts must be non-empty and equal length")
    deltas = [a - s for a, s in zip(aligned_starts, source_starts, strict=True)]
    half = max(1, window // 2)
    n = len(deltas)
    residuals: list[float] = []
    window_mads: list[float] = []
    for idx, delta in enumerate(deltas):
        lo = max(0, idx - half)
        hi = min(n, idx + half + 1)
        win = deltas[lo:hi]
        local_med = statistics.median(win)
        residuals.append(abs(delta - local_med))
        window_mads.append(statistics.median(abs(d - local_med) for d in win))
    local_mad_s = statistics.median(window_mads)
    inliers = sum(
        1
        for r, w_mad in zip(residuals, window_mads, strict=True)
        if r <= 1.0 and w_mad <= 1.0
    )
    return ResidualSummary(
        local_mad_s=round(local_mad_s, 4),
        local_inlier_ratio_1s=round(inliers / n, 4),
        median_offset_s=round(statistics.median(deltas), 4),
        per_cue_residuals=tuple(round(r, 4) for r in residuals),
    )


class CohereHttpAdapterClient:
    """Thread-safe HTTP client for ``deploy/cohere-transcribe-2-adapter``."""

    def __init__(self, base_url: str, *, timeout_s: float = 180.0) -> None:
        self.base_url = base_url.rstrip("/")
        self.timeout_s = timeout_s

    def cache_audio(
        self, *, bucket: str, key: str, codec: str, sha256: str | None = None
    ) -> tuple[str, float]:
        payload: dict[str, Any] = {
            "object_bucket": bucket,
            "object_key": key,
            "codec": codec,
        }
        if sha256 is not None:
            payload["sha256"] = sha256
        with httpx.Client(timeout=self.timeout_s) as client:
            resp = client.post(f"{self.base_url}/audio/cache", json=payload)
            resp.raise_for_status()
            body = resp.json()
        duration_s = body.get("duration_s")
        if not isinstance(duration_s, (int, float)) or duration_s <= 0:
            raise RuntimeError("adapter /audio/cache response missing positive duration_s")
        return str(body["audio_id"]), float(duration_s)

    def align_episode(
        self,
        *,
        audio_id: str,
        duration_s: float,
        cues: Sequence[PreparedCue],
    ) -> list[tuple[float, float]]:
        tokens = [
            {
                "id": f"cue-{c.cue_index}",
                "text": c.alignment_text,
                "group_id": f"cue-{c.cue_index}",
                "group_index": 0,
            }
            for c in cues
        ]
        with httpx.Client(timeout=self.timeout_s) as client:
            resp = client.post(
                f"{self.base_url}/align",
                json={
                    "audio_id": audio_id,
                    "crop_start_s": 0.0,
                    "crop_end_s": duration_s,
                    "tokens": tokens,
                },
            )
            resp.raise_for_status()
            body = resp.json()
        return [(float(a["start_s"]), float(a["end_s"])) for a in body["alignments"]]
