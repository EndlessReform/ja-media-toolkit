"""Kitsunekko candidate selection and Gate 0/1 subtitle preparation."""

from __future__ import annotations

from dataclasses import dataclass
import hashlib
from pathlib import Path
from typing import Any

from ja_media_core.ass_filter import filter_ass_dialogue_styles
from ja_media_core.http import ServiceHttpError
from ja_media_core.kitsunekko import KitsunekkoSubtitlesClient
from ja_media_core.subtitle_cleaning import (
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


_EXT_PRIORITY = {"srt": 0, "ass": 1, "ssa": 2}


@dataclass(frozen=True)
class PreparedCue:
    """One cleaned alignment cue paired with its display text and source bounds."""

    cue_index: int
    source_index: int
    source_start_s: float
    source_end_s: float
    display_text: str
    alignment_text: str
    flags: tuple[str, ...]


@dataclass(frozen=True)
class PreparedSubtitleCandidate:
    """A Gate 0 + Gate 1 validated Japanese subtitle candidate ready to align."""

    subtitle_id: str
    subtitle_sha256: str
    source_ext: str
    candidate_rank: int
    cues: tuple[PreparedCue, ...]
    dropped_style_cues: int
    span_ratio: float | None


@dataclass(frozen=True)
class CandidateSelectionOutcome:
    """Best usable candidate (if any) plus rejection summary across tried tracks."""

    candidate: PreparedSubtitleCandidate | None
    reason: str
    tried_count: int


def select_best_candidate(
    *,
    client: KitsunekkoSubtitlesClient,
    anilist_id: int,
    episode_number: int,
    audio_duration_s: float | None = None,
    max_candidates: int = 8,
) -> CandidateSelectionOutcome:
    """Fetch Kitsunekko tracks, rank SRT before ASS, and return the first Gate 0/1 pass."""

    try:
        listing = client.anilist_episode_files(anilist_id, episode_number)
    except ServiceHttpError as exc:
        if exc.status_code == 404:
            return CandidateSelectionOutcome(None, "no_kitsunekko_match", 0)
        return CandidateSelectionOutcome(None, f"kitsunekko_http_{exc.status_code}", 0)

    ranked = _rank_files(listing.files, episode_number=episode_number)[:max_candidates]
    if not ranked:
        return CandidateSelectionOutcome(None, "no_supported_subtitle_files", 0)

    rejections: list[str] = []
    for rank, item in enumerate(ranked, start=1):
        subtitle_id = str(item.get("subtitle_id") or "")
        filename = str(item.get("filename") or item.get("name") or "")
        ext = Path(filename).suffix.lower().lstrip(".")
        if not subtitle_id or ext not in _EXT_PRIORITY:
            continue
        try:
            raw_bytes = client.file_content(subtitle_id)
        except Exception as exc:  # noqa: BLE001
            rejections.append(f"fetch_error:{type(exc).__name__}")
            continue

        prepared, reject_reason = prepare_subtitle_bytes(
            raw_bytes,
            subtitle_id=subtitle_id,
            filename=filename,
            candidate_rank=rank,
            audio_duration_s=audio_duration_s,
        )
        if prepared is not None:
            return CandidateSelectionOutcome(prepared, "ok", rank)
        rejections.append(reject_reason)

    summary = ",".join(dict.fromkeys(rejections)) or "no_usable_candidate"
    return CandidateSelectionOutcome(None, summary[:200], len(ranked))


def prepare_subtitle_bytes(
    raw_bytes: bytes,
    *,
    subtitle_id: str,
    filename: str,
    candidate_rank: int,
    audio_duration_s: float | None = None,
) -> tuple[PreparedSubtitleCandidate | None, str]:
    """Run Gate 0 parsing/cleaning and Gate 1 LID/span checks on one raw subtitle."""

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
    lid = analyze_subtitle_language(working)
    if lid.language is not SubtitleLanguage.JAPANESE:
        return None, f"lid_{lid.language.value}"

    span_ratio: float | None = None
    if audio_duration_s is not None and audio_duration_s > 0:
        span = check_subtitle_span(working, audio_duration_s)
        span_ratio = round(span.ratio, 4)
        if not span.ok:
            return None, span.reason

    prepared_cues: list[PreparedCue] = []
    for cue in working:
        cleaned = clean_subtitle_text(cue.text)
        align_text = cleaned.text.strip()
        if not align_text:
            continue
        flags = list(cleaned.flags)
        timing_issue = cue.metadata.get("timing_issue")
        if isinstance(timing_issue, str):
            flags.append(timing_issue)
        prepared_cues.append(
            PreparedCue(
                cue_index=len(prepared_cues) + 1,
                source_index=cue.index,
                source_start_s=cue.start_s,
                source_end_s=cue.end_s,
                display_text=cue.text,
                alignment_text=align_text,
                flags=tuple(flags),
            )
        )

    if len(prepared_cues) < 5:
        return None, "insufficient_cleaned_cues"

    return (
        PreparedSubtitleCandidate(
            subtitle_id=subtitle_id,
            subtitle_sha256=hashlib.sha256(raw_bytes).hexdigest(),
            source_ext=ext,
            candidate_rank=candidate_rank,
            cues=tuple(prepared_cues),
            dropped_style_cues=dropped_style_cues,
            span_ratio=span_ratio,
        ),
        "ok",
    )


def _matches_episode_local(file: dict[str, Any], episode_number: int) -> bool:
    """Guard against server-side PTN CRC32-hash mis-parses when ``episode_local`` is known."""

    raw = file.get("episode_local")
    if raw is None or isinstance(raw, bool):
        return True
    if isinstance(raw, int):
        return raw == episode_number
    if isinstance(raw, str) and raw.isdigit():
        return int(raw) == episode_number
    return True


def _rank_files(
    files: tuple[dict[str, Any], ...],
    *,
    episode_number: int | None = None,
) -> list[dict[str, Any]]:
    supported = [
        f
        for f in files
        if Path(str(f.get("filename") or f.get("name") or "")).suffix.lower().lstrip(".")
        in _EXT_PRIORITY
        and (episode_number is None or _matches_episode_local(f, episode_number))
    ]
    return sorted(
        supported,
        key=lambda f: (
            _EXT_PRIORITY[
                Path(str(f.get("filename") or f.get("name") or "")).suffix.lower().lstrip(".")
            ],
            str(f.get("filename") or ""),
            str(f.get("subtitle_id") or ""),
        ),
    )
