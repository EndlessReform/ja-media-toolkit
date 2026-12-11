"""Stitched speech-only super-segment builder (Arm W3: splice eligible cues across gaps)."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
import subprocess

from ja_media_data.products.canonical_aligned_subtitles.models import GoldCue
from ja_media_data.products.canonical_aligned_subtitles.segments import (
    AsrSegment,
    build_asr_segments,
)


@dataclass(frozen=True)
class StitchedSuperSegment:
    """One super-segment stitched from 1+ natural contiguous spans with silence splices."""

    segment_index: int
    spans: tuple[AsrSegment, ...]
    duration_s: float
    cue_count: int
    text: str


def build_stitched_super_segments(
    cues: list[GoldCue],
    *,
    max_segment_s: float = 60.0,
    inner_max_gap_s: float = 2.0,
    pad_s: float = 0.15,
    splice_silence_s: float = 0.4,
    audio_duration_s: float | None = None,
) -> list[StitchedSuperSegment]:
    """Pack natural eligible spans into super-segments up to ``max_segment_s``."""

    # First build tight natural spans (no skipped cues bridged), then stitch across gaps.
    base_spans = build_asr_segments(
        cues,
        max_segment_s=max_segment_s,
        max_gap_s=inner_max_gap_s,
        pad_s=pad_s,
        audio_duration_s=audio_duration_s,
    )
    if not base_spans:
        return []

    groups: list[list[AsrSegment]] = []
    cur: list[AsrSegment] = []
    cur_dur = 0.0

    for sp in base_spans:
        add_dur = sp.duration_s + (splice_silence_s if cur else 0.0)
        if cur and (cur_dur + add_dur) > max_segment_s:
            groups.append(cur)
            cur = [sp]
            cur_dur = sp.duration_s
        else:
            cur.append(sp)
            cur_dur += add_dur
    if cur:
        groups.append(cur)

    out: list[StitchedSuperSegment] = []
    for idx, grp in enumerate(groups):
        total_dur = sum(s.duration_s for s in grp) + splice_silence_s * max(0, len(grp) - 1)
        out.append(
            StitchedSuperSegment(
                segment_index=idx,
                spans=tuple(grp),
                duration_s=round(total_dur, 3),
                cue_count=sum(len(s.cue_indices) for s in grp),
                text=" ".join(s.text for s in grp),
            )
        )
    return out


def render_stitched_clip(
    raw_audio_path: Path,
    clip_path: Path,
    *,
    super_seg: StitchedSuperSegment,
    splice_silence_s: float,
    audio_format: str,
) -> None:
    """Slice and concatenate constituent spans with ``splice_silence_s`` silence via ffmpeg."""

    clip_path.parent.mkdir(parents=True, exist_ok=True)
    codec_args = ["-c:a", "pcm_s16le"] if audio_format == "wav" else ["-c:a", "flac"]

    if len(super_seg.spans) == 1:
        sp = super_seg.spans[0]
        subprocess.run(
            [
                "ffmpeg", "-y", "-v", "error",
                "-ss", f"{sp.start_s:.3f}",
                "-t", f"{max(0.05, sp.end_s - sp.start_s):.3f}",
                "-i", str(raw_audio_path),
                "-ac", "1", "-ar", "16000", *codec_args, str(clip_path),
            ],
            check=True,
        )
        return

    filter_parts: list[str] = []
    concat_inputs: list[str] = []
    for i, sp in enumerate(super_seg.spans):
        filter_parts.append(
            f"[0:a]atrim=start={sp.start_s:.3f}:end={sp.end_s:.3f},asetpts=PTS-STARTPTS,"
            f"aformat=sample_fmts=s16:sample_rates=16000:channel_layouts=mono[s{i}]"
        )
        concat_inputs.append(f"[s{i}]")
        if i + 1 < len(super_seg.spans) and splice_silence_s > 0:
            filter_parts.append(
                f"anullsrc=r=16000:cl=mono,atrim=duration={splice_silence_s:.3f},"
                f"asetpts=PTS-STARTPTS,aformat=sample_fmts=s16:sample_rates=16000:channel_layouts=mono[g{i}]"
            )
            concat_inputs.append(f"[g{i}]")
    filter_parts.append(f"{''.join(concat_inputs)}concat=n={len(concat_inputs)}:v=0:a=1[outa]")

    subprocess.run(
        [
            "ffmpeg", "-y", "-v", "error",
            "-i", str(raw_audio_path),
            "-filter_complex", ";".join(filter_parts),
            "-map", "[outa]",
            "-ac", "1", "-ar", "16000", *codec_args, str(clip_path),
        ],
        check=True,
    )
