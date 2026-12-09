"""Style-level ASS alignment-view filtering backed by corpus measurements.

ASS files frequently bundle multiple semantic layers in ``[Events]``:
non-Japanese translations (often even in ``Default``), separate ruby/furigana
events, karaoke effects, and frame-by-frame motion-tracked signs. Grouping by
``Style`` before cue-level cleaning separates those layers cleanly without
relying on hardcoded fansub style names or fighting Han unification per cue.
"""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Sequence
from dataclasses import dataclass
import re
import statistics

from ja_media_core.subtitle_lid import calculate_script_metrics, subtitle_text_lines
from ja_media_core.transcripts import SubtitleCue


_KANA_RE = re.compile(r"[\u3040-\u309f\u30a0-\u30ff]")
_HAN_RE = re.compile(r"[\u4e00-\u9fff\u3400-\u4dbf]")
_PURE_KANA_RE = re.compile(r"^[\u3040-\u309f\u30a0-\u30ffー・\s　]+$")
_RUBY_STYLE_NAME_RE = re.compile(r"(?:furi|rub[iy]|ルビ|ふりがな|振り仮名)", re.IGNORECASE)


@dataclass(frozen=True)
class AssStyleDecision:
    """Keep/drop classification for one ASS ``Style`` bucket."""

    style: str
    cue_count: int
    kept: bool
    reason: str


@dataclass(frozen=True)
class AssFilterResult:
    """Alignment-view cues and per-style diagnostics for an ASS subtitle track."""

    cues: tuple[SubtitleCue, ...]
    style_decisions: tuple[AssStyleDecision, ...]
    fallback_used: bool = False

    @property
    def dropped_cue_count(self) -> int:
        return sum(d.cue_count for d in self.style_decisions if not d.kept)


def filter_ass_dialogue_styles(cues: Sequence[SubtitleCue]) -> AssFilterResult:
    """Return an alignment-only cue view excluding non-JA, ruby, karaoke, and burst styles.

    Original cues are never mutated. If every style in the file would be
    dropped (for example, a purely non-Japanese track), the original cues are
    returned with ``fallback_used=True`` so downstream LID/gating can reject
    the track explicitly rather than seeing an empty cue list.
    """

    if not cues:
        return AssFilterResult(cues=(), style_decisions=(), fallback_used=False)

    by_style: dict[str, list[SubtitleCue]] = defaultdict(list)
    for cue in cues:
        style = str(cue.metadata.get("style", "")).strip()
        by_style[style].append(cue)

    main_style, main_font_size = _detect_main_ja_style(by_style)
    decisions: dict[str, AssStyleDecision] = {}

    for style, style_cues in by_style.items():
        reason = _classify_style(
            style,
            style_cues,
            main_style=main_style,
            main_font_size=main_font_size,
        )
        decisions[style] = AssStyleDecision(
            style=style,
            cue_count=len(style_cues),
            kept=(reason == "dialogue"),
            reason=reason,
        )

    kept_styles = {name for name, decision in decisions.items() if decision.kept}
    ordered_decisions = tuple(
        sorted(decisions.values(), key=lambda d: (-d.cue_count, d.style))
    )

    if not kept_styles:
        return AssFilterResult(
            cues=tuple(cues),
            style_decisions=ordered_decisions,
            fallback_used=True,
        )

    kept_cues = tuple(
        cue for cue in cues if str(cue.metadata.get("style", "")).strip() in kept_styles
    )
    return AssFilterResult(
        cues=kept_cues,
        style_decisions=ordered_decisions,
        fallback_used=False,
    )


def _detect_main_ja_style(
    by_style: dict[str, list[SubtitleCue]],
) -> tuple[str | None, float | None]:
    main_style: str | None = None
    main_font_size: float | None = None
    best_count = 0
    for style, style_cues in by_style.items():
        if len(style_cues) < 5 or _RUBY_STYLE_NAME_RE.search(style):
            continue
        kana_rate = sum(1 for c in style_cues if _KANA_RE.search(c.text)) / len(style_cues)
        if kana_rate >= 0.50 and len(style_cues) > best_count:
            best_count = len(style_cues)
            main_style = style
            font_sizes = [
                float(c.metadata["font_size"])
                for c in style_cues
                if isinstance(c.metadata.get("font_size"), (int, float))
            ]
            main_font_size = statistics.median(font_sizes) if font_sizes else None
    return main_style, main_font_size


def _classify_style(
    style: str,
    style_cues: list[SubtitleCue],
    *,
    main_style: str | None,
    main_font_size: float | None,
) -> str:
    count = len(style_cues)

    if _RUBY_STYLE_NAME_RE.search(style):
        return "ruby_style"

    script = calculate_script_metrics(subtitle_text_lines(style_cues))
    han_only_rate = (
        sum(
            1
            for c in style_cues
            if _HAN_RE.search(c.text) and not _KANA_RE.search(c.text)
        )
        / count
    )
    if script.kana_ratio < 0.02 and (
        script.latin_ratio >= 0.30
        or script.long_line_no_kana_ratio >= 0.50
        or han_only_rate >= 0.50
        or (script.han_characters >= 20 and script.kana_characters == 0)
    ):
        return "non_ja_style"

    karaoke_rate = sum(bool(c.metadata.get("has_karaoke")) for c in style_cues) / count
    effect_rate = sum(bool(c.metadata.get("effect")) for c in style_cues) / count
    if karaoke_rate >= 0.30 or effect_rate >= 0.30:
        return "karaoke_or_effect_style"

    if style != main_style and count >= 5:
        pure_kana_rate = (
            sum(1 for c in style_cues if _PURE_KANA_RE.match(c.text)) / count
        )
        med_len = statistics.median(len(c.text) for c in style_cues)
        pos_rate = sum(bool(c.metadata.get("has_pos_move")) for c in style_cues) / count
        font_sizes = [
            float(c.metadata["font_size"])
            for c in style_cues
            if isinstance(c.metadata.get("font_size"), (int, float))
        ]
        style_fs = statistics.median(font_sizes) if font_sizes else None
        smaller_font = (
            style_fs is not None
            and main_font_size is not None
            and style_fs <= main_font_size * 0.72
        )
        if pure_kana_rate >= 0.70 and med_len <= 8 and (smaller_font or pos_rate >= 0.50):
            return "ruby_style"

    if style != main_style and count >= 5:
        med_dur = statistics.median(max(0.0, c.end_s - c.start_s) for c in style_cues)
        near_dup_rate = _near_duplicate_rate(style_cues, window_s=5.0)
        if med_dur < 0.45 or near_dup_rate >= 0.30:
            return "burst_or_dup_style"

    return "dialogue"


def _near_duplicate_rate(cues: list[SubtitleCue], *, window_s: float) -> float:
    ordered = sorted(cues, key=lambda c: (c.start_s, c.end_s))
    last_seen: dict[str, float] = {}
    dups = 0
    for cue in ordered:
        prev = last_seen.get(cue.text)
        if prev is not None and cue.start_s - prev <= window_s + 1e-6:
            dups += 1
        last_seen[cue.text] = cue.start_s
    return dups / max(1, len(ordered))
