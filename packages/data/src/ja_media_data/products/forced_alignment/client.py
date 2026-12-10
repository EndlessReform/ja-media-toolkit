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

    def align_crop(
        self,
        *,
        audio_id: str,
        crop_start_s: float,
        crop_end_s: float,
        cues: Sequence[PreparedCue],
    ) -> list[tuple[float, float]]:
        """Align cues within ``[crop_start_s, crop_end_s]`` and return episode-clock times."""
        ...


@dataclass(frozen=True)
class ResidualSummary:
    """Piecewise-tolerant episode and per-cue alignment quality metrics."""

    local_mad_s: float
    local_inlier_ratio_1s: float
    median_offset_s: float
    max_contiguous_outlier_run: int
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
    inlier_flags = [
        (r <= 1.0 and w_mad <= 1.0)
        for r, w_mad in zip(residuals, window_mads, strict=True)
    ]
    inliers = sum(inlier_flags)
    max_run = 0
    cur_run = 0
    for r in residuals:
        if r > 1.0:
            cur_run += 1
            if cur_run > max_run:
                max_run = cur_run
        else:
            cur_run = 0
    return ResidualSummary(
        local_mad_s=round(local_mad_s, 4),
        local_inlier_ratio_1s=round(inliers / n, 4),
        median_offset_s=round(statistics.median(deltas), 4),
        max_contiguous_outlier_run=max_run,
        per_cue_residuals=tuple(round(r, 4) for r in residuals),
    )


def align_segmented_fallback(
    *,
    aligner: AlignmentAdapterClient,
    audio_id: str,
    audio_duration_s: float,
    cues: Sequence[PreparedCue],
    segment_span_s: float = 240.0,
    context_cues: int = 8,
    pad_s: float = 15.0,
    offset_hint_s: float = 0.0,
) -> list[tuple[float, float]]:
    """Re-align cues in ~4-minute windows padded with overlapping context cues.

    Including ``±context_cues`` neighboring cues on both sides of each core
    group ensures every kept cue is an interior cue rather than a crop-edge cue,
    preventing CTC from stretching or pulling boundary cues into uncaptioned
    margin audio.
    """

    if not cues:
        return []
    n = len(cues)
    group_ranges: list[tuple[int, int]] = []
    start_idx = 0
    group_start_s = cues[0].source_start_s
    for idx in range(1, n):
        if (cues[idx].source_start_s - group_start_s) >= segment_span_s:
            group_ranges.append((start_idx, idx))
            start_idx = idx
            group_start_s = cues[idx].source_start_s
    group_ranges.append((start_idx, n))

    aligned: list[tuple[float, float]] = []
    for core_lo, core_hi in group_ranges:
        ctx_lo = max(0, core_lo - context_cues)
        ctx_hi = min(n, core_hi + context_cues)
        window_cues = cues[ctx_lo:ctx_hi]
        est_start = window_cues[0].source_start_s + offset_hint_s
        est_end = max(c.source_end_s for c in window_cues) + offset_hint_s
        crop_start = max(0.0, min(audio_duration_s - 5.0, est_start - pad_s))
        crop_end = min(audio_duration_s, max(crop_start + 5.0, est_end + pad_s))
        window_aligned = aligner.align_crop(
            audio_id=audio_id,
            crop_start_s=crop_start,
            crop_end_s=crop_end,
            cues=window_cues,
        )
        keep_lo = core_lo - ctx_lo
        keep_hi = keep_lo + (core_hi - core_lo)
        aligned.extend(window_aligned[keep_lo:keep_hi])
    return aligned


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
        return self.align_crop(
            audio_id=audio_id,
            crop_start_s=0.0,
            crop_end_s=duration_s,
            cues=cues,
        )

    def align_crop(
        self,
        *,
        audio_id: str,
        crop_start_s: float,
        crop_end_s: float,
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
                    "crop_start_s": crop_start_s,
                    "crop_end_s": crop_end_s,
                    "tokens": tokens,
                },
            )
            resp.raise_for_status()
            body = resp.json()
        return [
            (crop_start_s + float(a["start_s"]), crop_start_s + float(a["end_s"]))
            for a in body["alignments"]
        ]
