"""Model-configurable ASR segment builder over cue-grain Gold manifests.

Windowing is intentionally decoupled from durable Gold artifacts: each ASR
model (Whisper <= 30 s, Cohere Transcribe 2.0 <= 35 s, long-context audio LLMs,
or raw 1:1 cues) chooses its own ``max_segment_s``, ``max_gap_s``, and ``pad_s``
at benchmark or export time.
"""

from __future__ import annotations

from collections.abc import Sequence

from ja_media_data.products.canonical_aligned_subtitles.models import (
    AsrSegment,
    GoldCue,
)


def build_asr_segments(
    cues: Sequence[GoldCue],
    *,
    max_segment_s: float | None = 28.0,
    max_gap_s: float = 1.5,
    pad_s: float = 0.0,
    audio_duration_s: float | None = None,
    joiner: str = "",
) -> tuple[AsrSegment, ...]:
    """Greedily merge contiguous ``benchmark_eligible`` cues up to ``max_segment_s``.

    Merging stops whenever:
    - an ineligible cue interrupts the run (so outliers/SFX are never hidden
      inside an audio slice),
    - the silence gap between adjacent eligible cues exceeds ``max_gap_s``, or
    - appending the next cue would exceed ``max_segment_s``.

    Pass ``max_segment_s=None`` (or ``<= 0``) to emit 1:1 single-cue segments.
    """

    segments: list[AsrSegment] = []
    cur_cues: list[GoldCue] = []

    def _flush() -> None:
        if not cur_cues:
            return
        raw_start = cur_cues[0].start_s
        raw_end = cur_cues[-1].end_s
        start_s = max(0.0, raw_start - pad_s)
        end_s = raw_end + pad_s
        if audio_duration_s is not None and audio_duration_s > 0:
            end_s = min(audio_duration_s, end_s)
        if end_s <= start_s:
            cur_cues.clear()
            return
        segments.append(
            AsrSegment(
                segment_index=len(segments) + 1,
                start_s=round(start_s, 3),
                end_s=round(end_s, 3),
                duration_s=round(end_s - start_s, 3),
                text=joiner.join(c.text for c in cur_cues),
                cue_indices=tuple(c.cue_index for c in cur_cues),
            )
        )
        cur_cues.clear()

    single_cue_mode = max_segment_s is None or max_segment_s <= 0

    for cue in cues:
        if not cue.benchmark_eligible:
            _flush()
            continue

        if single_cue_mode:
            cur_cues.append(cue)
            _flush()
            continue

        if not cur_cues:
            cur_cues.append(cue)
            continue

        prev = cur_cues[-1]
        gap = cue.start_s - prev.end_s
        proposed_dur = cue.end_s - cur_cues[0].start_s
        if gap <= max_gap_s + 1e-6 and proposed_dur <= max_segment_s + 1e-6:
            cur_cues.append(cue)
        else:
            _flush()
            cur_cues.append(cue)

    _flush()
    return tuple(segments)
