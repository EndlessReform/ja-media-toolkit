"""Reusable subtitle cue preparation pairing display text with cleaned alignment text.

Promoted from ``ja_media_data.products.forced_alignment.candidates`` so both
lakehouse forced-alignment jobs and local Mac alignment/ASR workflows share one
deterministic parsing, ASS filtering, deduplication, and text-cleaning pipeline
without depending on ``ja_media_data`` or remote subtitle services.
"""

from __future__ import annotations

from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from pathlib import Path

from ja_media_core.ass_filter import filter_ass_dialogue_styles
from ja_media_core.subtitle_cleaning import (
    CANDIDATE_RULES,
    check_subtitle_span,
    clean_subtitle_text,
    deduplicate_overlapping_cues,
)
from ja_media_core.subtitle_lid import SubtitleLanguage, analyze_subtitle_language
from ja_media_core.transcripts import (
    SubtitleCue,
    decode_subtitle_bytes,
    parse_subtitle,
)


@dataclass(frozen=True)
class PreparedCue:
    """One cleaned cue paired with its original display text and source bounds."""

    cue_index: int
    source_index: int
    source_start_s: float
    source_end_s: float
    display_text: str
    alignment_text: str
    flags: tuple[str, ...]


@dataclass(frozen=True)
class PreparedSubtitleTrack:
    """Validated, cleaned subtitle cues ready for forced alignment or local workflows."""

    cues: tuple[PreparedCue, ...]
    source_ext: str
    dropped_style_cues: int
    span_ratio: float | None


def prepare_cues(
    cues: Sequence[SubtitleCue],
    *,
    enabled_rules: Iterable[str] = CANDIDATE_RULES,
) -> tuple[PreparedCue, ...]:
    """Clean parsed cues into ``PreparedCue`` pairs, dropping cues empty after cleaning.

    Pass a custom ``enabled_rules`` subset when a downstream consumer (such as a
    forced aligner vs. a display/scoring view) needs different cleaning behavior
    from the same underlying cues.
    """

    rule_set = tuple(enabled_rules)
    prepared: list[PreparedCue] = []
    for cue in cues:
        cleaned = clean_subtitle_text(cue.text, enabled_rules=rule_set)
        align_text = cleaned.text.strip()
        if not align_text:
            continue
        flags = list(cleaned.flags)
        timing_issue = cue.metadata.get("timing_issue")
        if isinstance(timing_issue, str):
            flags.append(timing_issue)
        prepared.append(
            PreparedCue(
                cue_index=len(prepared) + 1,
                source_index=cue.index,
                source_start_s=cue.start_s,
                source_end_s=cue.end_s,
                display_text=cue.text,
                alignment_text=align_text,
                flags=tuple(flags),
            )
        )
    return tuple(prepared)


def prepare_subtitle_track(
    raw_bytes: bytes,
    *,
    filename: str,
    audio_duration_s: float | None = None,
    enabled_rules: Iterable[str] = CANDIDATE_RULES,
    require_japanese: bool = True,
    min_cues: int = 5,
) -> tuple[PreparedSubtitleTrack | None, str]:
    """Parse, filter, deduplicate, validate, and clean one raw SRT/ASS subtitle file.

    Returns ``(track, "ok")`` on success or ``(None, reject_reason)`` when a gate
    rejects the file. Local workflows can relax ``require_japanese`` or
    ``min_cues`` when preparing short clips or custom fixtures.
    """

    ext = Path(filename).suffix.lower().lstrip(".")
    text = decode_subtitle_bytes(raw_bytes)
    try:
        parsed = parse_subtitle(
            text, codec=ext, source_path=filename, strict_timing=False
        )
    except ValueError:
        return None, "parse_error"

    dropped_style_cues = 0
    working: tuple[SubtitleCue, ...] = tuple(parsed)
    if ext in {"ass", "ssa"}:
        filtered = filter_ass_dialogue_styles(parsed)
        dropped_style_cues = filtered.dropped_cue_count
        working = filtered.cues

    working = deduplicate_overlapping_cues(working)
    if require_japanese:
        lid = analyze_subtitle_language(working)
        if lid.language is not SubtitleLanguage.JAPANESE:
            return None, f"lid_{lid.language.value}"

    span_ratio: float | None = None
    if audio_duration_s is not None and audio_duration_s > 0:
        span = check_subtitle_span(working, audio_duration_s)
        span_ratio = round(span.ratio, 4)
        if not span.ok:
            return None, span.reason

    prepared_cues = prepare_cues(working, enabled_rules=enabled_rules)
    if len(prepared_cues) < min_cues:
        return None, "insufficient_cleaned_cues"

    return (
        PreparedSubtitleTrack(
            cues=prepared_cues,
            source_ext=ext,
            dropped_style_cues=dropped_style_cues,
            span_ratio=span_ratio,
        ),
        "ok",
    )
