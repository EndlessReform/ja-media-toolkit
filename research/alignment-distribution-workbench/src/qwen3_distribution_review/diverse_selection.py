"""Choose one usable subtitle-bearing episode per canonical series."""

from __future__ import annotations

from dataclasses import dataclass
import hashlib
import re
from typing import Any

from ja_media_core.transcripts import SubtitleCue, parse_ass, parse_srt
from srt_cleaning_survey.pipeline.preclean import preclean_text

from .io import fingerprint


_JAPANESE = re.compile(r"[一-龯々〆ヵヶぁ-ゖァ-ヺー]")
_FORMATS = {"srt", "ass", "ssa"}


@dataclass(frozen=True)
class EpisodeInput:
    """Minimal snapshot-pinned canonical episode projection."""

    series_id: int
    episode: int
    canonical_id: str
    bucket: str
    key: str
    codec: str
    input_fingerprint: str


@dataclass(frozen=True)
class QualifiedEpisode:
    """One canonical episode paired with a usable community subtitle."""

    source: EpisodeInput
    subtitle_id: str
    subtitle_sha256: str
    cues: tuple[SubtitleCue, ...]


def qualify(
    episodes: list[EpisodeInput], service: Any, target: int
) -> list[QualifiedEpisode]:
    """Use one series inventory request, then inspect matching subtitle files."""

    grouped: dict[int, list[EpisodeInput]] = {}
    for item in episodes:
        grouped.setdefault(item.series_id, []).append(item)
    ordered = sorted(grouped, key=lambda value: fingerprint({
        "series": value, "seed": 20260829,
    }))
    accepted: list[QualifiedEpisode] = []
    for series_id in ordered:
        if len(grouped[series_id]) <= 1:
            continue
        try:
            files = service.anilist_files(series_id).files
        except Exception:
            continue
        by_episode = _episode_files(files)
        for episode in grouped[series_id]:
            selected = _best_subtitle(
                episode, service, by_episode.get(episode.episode, [])
            )
            if selected is not None:
                accepted.append(selected)
                break
        if len(accepted) == target:
            break
    return accepted


def _episode_files(files: Any) -> dict[int, list[dict[str, Any]]]:
    result: dict[int, list[dict[str, Any]]] = {}
    for row in files:
        try:
            episode = int(row.get("episode_local") or 0)
        except (TypeError, ValueError):
            continue
        if episode > 0:
            result.setdefault(episode, []).append(dict(row))
    return result


def _best_subtitle(
    source: EpisodeInput, service: Any, files: Any
) -> QualifiedEpisode | None:
    ranked: list[tuple[int, str, str, tuple[SubtitleCue, ...]]] = []
    for item in sorted(files, key=lambda row: str(row.get("subtitle_id") or "")):
        subtitle_id = str(item.get("subtitle_id") or "").strip()
        extension = str(item.get("extension") or "").casefold().lstrip(".")
        if not subtitle_id or extension not in _FORMATS:
            continue
        try:
            body = service.file_content(subtitle_id)
            cues = tuple(_parse_subtitle(body, extension))
        except Exception:
            continue
        usable = sum(_usable_text(cue.text) for cue in cues if cue.end_s > cue.start_s)
        if usable >= 30:
            ranked.append((usable, subtitle_id, hashlib.sha256(body).hexdigest(), cues))
    if not ranked:
        return None
    _, subtitle_id, digest, cues = max(ranked, key=lambda row: (row[0], row[1]))
    return QualifiedEpisode(source, subtitle_id, digest, cues)


def _parse_subtitle(body: bytes, extension: str) -> list[SubtitleCue]:
    text = body.decode("utf-8-sig", errors="replace")
    return parse_srt(text) if extension == "srt" else parse_ass(text)


def _usable_text(text: str) -> bool:
    prepared = preclean_text(text)
    return not prepared.flags and len(_JAPANESE.findall(prepared.text)) >= 4
