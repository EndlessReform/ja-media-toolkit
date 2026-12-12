"""Kitsunekko candidate selection and Gate 0/1 subtitle preparation."""

from __future__ import annotations

from dataclasses import dataclass
import hashlib
from pathlib import Path
from typing import Any

from ja_media_core.http import ServiceHttpError
from ja_media_core.kitsunekko import KitsunekkoSubtitlesClient
from ja_media_core.subtitle_preparation import PreparedCue, prepare_subtitle_track


_EXT_PRIORITY = {"srt": 0, "ass": 1, "ssa": 2}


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

    track, reason = prepare_subtitle_track(
        raw_bytes,
        filename=filename,
        audio_duration_s=audio_duration_s,
    )
    if track is None:
        return None, reason

    return (
        PreparedSubtitleCandidate(
            subtitle_id=subtitle_id,
            subtitle_sha256=hashlib.sha256(raw_bytes).hexdigest(),
            source_ext=track.source_ext,
            candidate_rank=candidate_rank,
            cues=track.cues,
            dropped_style_cues=track.dropped_style_cues,
            span_ratio=track.span_ratio,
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
