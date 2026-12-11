"""Deterministic subtitle text normalization and cue deduplication.

Promotes the corpus-vetted deterministic rules from
``research/srt-cleaning-survey`` into ``ja_media_core`` so both SRT and ASS
pipelines share one lossless, repeatable alignment-text contract.
"""

from __future__ import annotations

from collections.abc import Iterable, Sequence
from dataclasses import dataclass
import re

from ja_media_core.transcripts import SubtitleCue


RULE_JOIN_LINES = "join_physical_lines"
RULE_TRAILING_ARROW = "strip_trailing_arrow"
RULE_READING_GLOSS = "strip_reading_gloss"
RULE_PARENTHETICAL = "strip_parenthesized_span"
RULE_BRACKETED_PREFIX = "strip_bracketed_prefix"
RULE_WIDTH = "halfwidth_alphanumeric"
RULE_MIDDLE_DOT = "normalize_middle_dot"
RULE_PARATEXT = "remove_obvious_paratext"
RULE_LANGUAGE_CAPTION = "remove_language_caption"
RULE_LEADING_SPEAKER_MARKER = "strip_leading_speaker_marker"
RULE_TERMINAL_HORIZONTAL_BAR = "strip_terminal_horizontal_bar"
RULE_SYMBOL_ONLY = "remove_symbol_only"

FLAG_ANGLE_WRAPPED = "angle_wrapped"
FLAG_INTERNAL_SPEAKER_BOUNDARY = "internal_speaker_boundary"
FLAG_WHOLE_CUE_QUOTE = "whole_cue_quote"
FLAG_REPETITIVE_KANA = "repetitive_kana"
FLAG_VERY_SHORT_KANA = "very_short_kana"

CANDIDATE_RULES = (
    RULE_PARATEXT,
    RULE_LANGUAGE_CAPTION,
    RULE_READING_GLOSS,
    RULE_PARENTHETICAL,
    RULE_BRACKETED_PREFIX,
    RULE_LEADING_SPEAKER_MARKER,
    RULE_TERMINAL_HORIZONTAL_BAR,
    RULE_WIDTH,
    RULE_MIDDLE_DOT,
)

_TRAILING_ARROW_RE = re.compile(
    r"[ \t]*[➡➜➝➞➟➠➢➣➤➥➦➧➨➩➪➫➬➭➮➯➱➲➳➵➸➺➻➼➽➾→]+[ \t]*$"
)
_BASE_CHARACTER_RE = re.compile(
    r"[一-龯々〆ヵヶぁ-んァ-ヶーA-Za-zＡ-Ｚａ-ｚ0-9０-９]"
)
_SPEECH_CHAR_RE = re.compile(r"[一-龯々〆ヵヶぁ-んァ-ヶA-Za-zＡ-Ｚａ-ｚ0-9０-９]")
_READING_RE = re.compile(r"[ぁ-んァ-ヶー・･ 　]+")
_BRACKETED_PREFIX_RE = re.compile(r"^\s*【[^】]{1,40}】\s*")
_PARATEXT_RES = (
    re.compile(r"^\s*次回(?:\s|[「『【（(]|$)"),
    re.compile(r"^\s*(?:つづく|続く)\s*[。.!！?？…⋯]*\s*$"),
)
_LANGUAGE_CAPTION_RE = re.compile(
    r"^\s*[（(][^）)\r\n]{1,40}[：:]\s*(?:英語|中国語|韓国語|外国語)\s*[）)]"
)
_LEADING_DOUBLE_ANGLE_RE = re.compile(r"^\s*≪+\s*")
_TERMINAL_HORIZONTAL_BAR_RE = re.compile(r"[ \t　]*―+[ \t　]*$")
_INTERNAL_SPEAKER_BOUNDARY_RE = re.compile(r"\S[\s\S]*≪\s*[（(]")
_REPETITIVE_KANA_RE = re.compile(
    r"(?:([ぁ-んァ-ヶー])\1{2,}|([ぁ-んァ-ヶー]{2,4})\2{2,})"
)
# Spaced kana repeats catch panting/SFX cues ("ハァ ハァ…", "シャン シャン シャン")
# without flagging normal dialogue stutters ("でも でも私は…") or cross-word
# overlaps ("あいつ いつまで…") or mimetic words ("ウロウロ", "ドキドキ").
_SPACED_REPETITIVE_KANA_RE = re.compile(
    r"(?:"
    r"(?:^|[\s　、。,.!?！？…⋯「『])([ぁ-んァ-ヶー]{2,4})(?:[\s　、。…⋯]+\1){2,}(?=$|[\s　、。,.!?！？…⋯」』ーっッ])"
    r"|"
    r"^([ぁ-んァ-ヶー]{2,4})[\s　、。…⋯]+\2[\s　、。,.!?！？…⋯]*$"
    r")"
)
_SHORT_KANA_RE = re.compile(r"[ぁ-んァ-ヶー]{1,2}")
_SCREENING_PUNCTUATION_RE = re.compile(r"[\s　、。,.!?！？…⋯〜～―—・･]+")
_WIDTH_TRANSLATION = str.maketrans(
    {
        **{chr(code): chr(code - 0xFEE0) for code in range(0xFF10, 0xFF1A)},
        **{chr(code): chr(code - 0xFEE0) for code in range(0xFF21, 0xFF3B)},
        **{chr(code): chr(code - 0xFEE0) for code in range(0xFF41, 0xFF5B)},
    }
)
_PAREN_PAIRS = {"(": ")", "（": "）"}


@dataclass(frozen=True)
class CleanedTextResult:
    """Deterministic text cleanup output plus applied rules and review flags."""

    text: str
    rules: tuple[str, ...]
    flags: tuple[str, ...] = ()

    @property
    def changed(self) -> bool:
        return bool(self.rules)


@dataclass(frozen=True)
class _ParentheticalSpan:
    start: int
    end: int
    contents: str


def clean_subtitle_text(
    text: str,
    *,
    enabled_rules: Iterable[str] = CANDIDATE_RULES,
) -> CleanedTextResult:
    """Apply vetted deterministic normalization and candidate cleanup rules."""

    rules: list[str] = []
    normalized = text
    if "\n" in normalized or "\r" in normalized:
        normalized = normalized.replace("\r\n", "\n").replace("\r", "\n").replace("\n", "")
        rules.append(RULE_JOIN_LINES)
    stripped = _TRAILING_ARROW_RE.sub("", normalized)
    if stripped != normalized:
        normalized = stripped
        rules.append(RULE_TRAILING_ARROW)

    enabled = frozenset(enabled_rules)
    initial_flags = screen_subtitle_flags(normalized)

    if RULE_PARATEXT in enabled and any(p.match(normalized) for p in _PARATEXT_RES):
        return CleanedTextResult("", (*rules, RULE_PARATEXT), initial_flags)

    if RULE_LANGUAGE_CAPTION in enabled and _LANGUAGE_CAPTION_RE.match(normalized):
        return CleanedTextResult("", (*rules, RULE_LANGUAGE_CAPTION), initial_flags)

    parenthetical_rules = {RULE_READING_GLOSS, RULE_PARENTHETICAL} & enabled
    if parenthetical_rules:
        normalized, paren_fired = _strip_parenthetical_spans(
            normalized, enabled=parenthetical_rules
        )
        rules.extend(paren_fired)

    if RULE_BRACKETED_PREFIX in enabled:
        replaced = _BRACKETED_PREFIX_RE.sub("", normalized, count=1)
        if replaced != normalized:
            normalized = replaced
            rules.append(RULE_BRACKETED_PREFIX)

    if RULE_LEADING_SPEAKER_MARKER in enabled:
        replaced = _LEADING_DOUBLE_ANGLE_RE.sub("", normalized, count=1)
        if replaced != normalized:
            normalized = replaced
            rules.append(RULE_LEADING_SPEAKER_MARKER)

    if RULE_TERMINAL_HORIZONTAL_BAR in enabled:
        replaced = _TERMINAL_HORIZONTAL_BAR_RE.sub("", normalized)
        if replaced != normalized:
            normalized = replaced
            rules.append(RULE_TERMINAL_HORIZONTAL_BAR)

    if RULE_WIDTH in enabled:
        replaced = normalized.translate(_WIDTH_TRANSLATION)
        if replaced != normalized:
            normalized = replaced
            rules.append(RULE_WIDTH)

    if RULE_MIDDLE_DOT in enabled and "･" in normalized:
        normalized = normalized.replace("･", "・")
        rules.append(RULE_MIDDLE_DOT)

    structural_flags = tuple(
        flag
        for flag in initial_flags
        if flag
        in (
            FLAG_ANGLE_WRAPPED,
            FLAG_INTERNAL_SPEAKER_BOUNDARY,
            FLAG_WHOLE_CUE_QUOTE,
        )
    )
    final_flags = tuple(
        dict.fromkeys((*structural_flags, *screen_subtitle_flags(normalized)))
    )

    if not _SPEECH_CHAR_RE.search(normalized):
        return CleanedTextResult(
            "", (*dict.fromkeys(rules), RULE_SYMBOL_ONLY), final_flags
        )

    return CleanedTextResult(normalized, tuple(dict.fromkeys(rules)), final_flags)


def screen_subtitle_flags(text: str) -> tuple[str, ...]:
    """Return non-destructive flags marking cues that need careful handling."""

    flags: list[str] = []
    stripped = text.strip(" \t　")
    compact = _SCREENING_PUNCTUATION_RE.sub("", stripped)
    if "〈" in stripped or "〉" in stripped:
        flags.append(FLAG_ANGLE_WRAPPED)
    if _INTERNAL_SPEAKER_BOUNDARY_RE.search(stripped):
        flags.append(FLAG_INTERNAL_SPEAKER_BOUNDARY)
    whole_cue_quote = (
        stripped.startswith("“") and stripped.endswith("”")
    ) or (stripped.startswith('"') and stripped.endswith('"'))
    if len(stripped) >= 2 and whole_cue_quote:
        flags.append(FLAG_WHOLE_CUE_QUOTE)
    if _REPETITIVE_KANA_RE.search(compact) or _SPACED_REPETITIVE_KANA_RE.search(
        stripped
    ):
        flags.append(FLAG_REPETITIVE_KANA)
    if _SHORT_KANA_RE.fullmatch(compact):
        flags.append(FLAG_VERY_SHORT_KANA)
    return tuple(flags)


def deduplicate_overlapping_cues(
    cues: Sequence[SubtitleCue],
    *,
    max_start_delta_s: float = 0.25,
    max_contiguous_gap_s: float = 0.20,
) -> tuple[SubtitleCue, ...]:
    """Collapse ASS shadow duplicates and merge contiguous WebVTT-split duplicates.

    Handles two lossless subtitle duplication patterns:
    1. Overlapping shadow/outline layers with identical text starting within
       ``max_start_delta_s``.
    2. Contiguous or near-contiguous splits (``cue.start_s - prev.end_s <=
       max_contiguous_gap_s``) produced when WebVTT/Netflix SRT or ASS splits a
       single spoken line around an overlapping second speaker or scene cut.
       Tracked per unique text so interleaved speakers merge cleanly into one
       cue spanning ``[prev.start_s, max(prev.end_s, cue.end_s)]``.
    """

    kept: list[SubtitleCue] = []
    last_idx_by_text: dict[str, int] = {}
    for cue in cues:
        key = cue.text.strip()
        prev_idx = last_idx_by_text.get(key)
        if prev_idx is not None:
            prev = kept[prev_idx]
            close_start = abs(cue.start_s - prev.start_s) <= max_start_delta_s + 1e-6
            overlaps = cue.start_s <= prev.end_s + 1e-6
            contiguous = (
                cue.start_s >= prev.start_s - 1e-6
                and cue.start_s - prev.end_s <= max_contiguous_gap_s + 1e-6
            )
            if (close_start and overlaps) or contiguous:
                merged_end = max(prev.end_s, cue.end_s)
                if merged_end > prev.end_s:
                    kept[prev_idx] = SubtitleCue(
                        source_path=prev.source_path,
                        index=prev.index,
                        start_s=prev.start_s,
                        end_s=merged_end,
                        text=prev.text,
                        timing_settings=prev.timing_settings,
                        metadata=dict(prev.metadata),
                    )
                continue
        last_idx_by_text[key] = len(kept)
        kept.append(cue)
    return tuple(kept)


@dataclass(frozen=True)
class SubtitleSpanCheck:
    """Span sanity verdict comparing subtitle coverage against audio duration."""

    ok: bool
    ratio: float
    p98_cue_end_s: float
    max_cue_end_s: float
    audio_duration_s: float
    reason: str


def check_subtitle_span(
    cues: Sequence[SubtitleCue],
    audio_duration_s: float,
    *,
    min_ratio: float = 0.50,
    max_ratio: float = 1.15,
) -> SubtitleSpanCheck:
    """Flag gross mismatches between subtitle timeline span and audio duration.

    Uses the 98th-percentile cue end time so one stray end-of-file credits typo
    does not trigger a false rejection, while double-episode or truncated
    tracks fail cleanly.
    """

    if audio_duration_s <= 0:
        raise ValueError("audio_duration_s must be positive")
    ends = sorted(max(0.0, cue.end_s) for cue in cues if cue.end_s >= cue.start_s)
    if not ends:
        return SubtitleSpanCheck(False, 0.0, 0.0, 0.0, audio_duration_s, "no_valid_cues")
    p98_idx = min(len(ends) - 1, int(0.98 * (len(ends) - 1)))
    p98_end = ends[p98_idx]
    max_end = ends[-1]
    ratio = p98_end / audio_duration_s
    if ratio > max_ratio:
        return SubtitleSpanCheck(
            False, ratio, p98_end, max_end, audio_duration_s, "span_exceeds_audio"
        )
    if ratio < min_ratio:
        return SubtitleSpanCheck(
            False, ratio, p98_end, max_end, audio_duration_s, "span_shorter_than_audio"
        )
    return SubtitleSpanCheck(True, ratio, p98_end, max_end, audio_duration_s, "ok")


def _strip_parenthetical_spans(
    text: str,
    *,
    enabled: frozenset[str],
) -> tuple[str, tuple[str, ...]]:
    spans = _top_level_parenthetical_spans(text)
    removals: list[_ParentheticalSpan] = []
    fired: list[str] = []
    for span in spans:
        rule = (
            RULE_READING_GLOSS
            if (
                span.start > 0
                and _BASE_CHARACTER_RE.fullmatch(text[span.start - 1])
                and _READING_RE.fullmatch(span.contents)
            )
            else RULE_PARENTHETICAL
        )
        if rule not in enabled:
            continue
        removals.append(span)
        fired.append(rule)
    if not removals:
        return text, ()
    pieces: list[str] = []
    cursor = 0
    for span in removals:
        pieces.append(text[cursor : span.start])
        cursor = span.end
    pieces.append(text[cursor:])
    return "".join(pieces).strip(" \t　"), tuple(dict.fromkeys(fired))


def _top_level_parenthetical_spans(text: str) -> tuple[_ParentheticalSpan, ...]:
    spans: list[_ParentheticalSpan] = []
    stack: list[tuple[str, int]] = []
    for index, character in enumerate(text):
        if character in _PAREN_PAIRS:
            stack.append((character, index))
            continue
        if not stack or character != _PAREN_PAIRS[stack[-1][0]]:
            continue
        _opening, start = stack.pop()
        if not stack:
            spans.append(_ParentheticalSpan(start, index + 1, text[start + 1 : index]))
    return tuple(spans)
