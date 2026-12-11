"""Map Cohere Transcribe 2.0 word-timestamp chunks back to caller tokens.

``CohereAsrV2Processor.align_word_timestamps`` tokenizes the full transcript
with SentencePiece and returns one timed chunk per timeable SentencePiece
piece (skipping pieces without CTC labels, such as punctuation or byte-fallback
characters, and omitting any tail pieces that ran past the audio).

Because SentencePiece merges across caller-token boundaries, tokenizing each
caller token independently and summing piece counts drifts ahead of the
returned chunk stream. This module aligns pieces against the single
concatenated ``full_text`` using character spans so caller tokens never drift.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
import unicodedata
from typing import Any


@dataclass(frozen=True)
class MappedTokenTiming:
    """One caller token's mapped interval and Cohere diagnostic counts."""

    start_s: float
    end_s: float
    cohere_subtokens: int
    cohere_dropped: bool
    first_chunk_index: int | None = None
    last_chunk_index: int | None = None


def map_chunks_to_tokens(
    *,
    token_texts: Sequence[str],
    token_group_ids: Sequence[str],
    words: Sequence[tuple[str, Sequence[int]]],
    chunks: Sequence[Mapping[str, Any]],
    piece_offsets: Sequence[tuple[int, int]] | None = None,
) -> list[MappedTokenTiming]:
    """Map full-text Cohere alignment chunks back to each caller token.

    Args:
        token_texts: Caller token strings in request order.
        token_group_ids: Caller group ID per token (used to anchor leading
            dropped tokens to the next timed token in the same cue rather than
            to the previous cue).
        words: Full-text ``(piece_text, ctc_labels)`` sequence returned by
            ``processor._alignment_targets(full_text, language)[0]``.
        chunks: Timed ``{"text", "timestamp": (start, end)}`` entries returned
            by ``processor.align_word_timestamps(full_text, ...)``.
        piece_offsets: Optional ``offset_mapping`` from
            ``processor.tokenizer(full_text, add_special_tokens=False,
            return_offsets_mapping=True)``. When omitted or length-mismatched,
            character spans are recovered monotonically from ``full_text``.
    """

    if len(token_texts) != len(token_group_ids):
        raise ValueError("token_texts and token_group_ids must have the same length")
    if not token_texts:
        return []

    full_text, token_spans = _concat_with_spans(token_texts)
    if piece_offsets is not None and len(piece_offsets) == len(words):
        resolved_offsets = [(int(start), int(end)) for start, end in piece_offsets]
    else:
        resolved_offsets = _locate_piece_spans(full_text, [word for word, _ in words])

    timeable_indices = [index for index, (_word, labels) in enumerate(words) if labels]
    if len(chunks) > len(timeable_indices):
        raise RuntimeError(
            f"Cohere returned {len(chunks)} chunks for only {len(timeable_indices)} "
            "timeable full-text pieces"
        )

    timed_spans: list[tuple[int, int, float, float, int]] = []
    for chunk_index, (word_index, chunk) in enumerate(zip(timeable_indices, chunks)):
        start_char, end_char = _trim_whitespace_span(
            full_text, resolved_offsets[word_index]
        )
        if start_char < end_char:
            timestamp = chunk["timestamp"]
            timed_spans.append(
                (start_char, end_char, float(timestamp[0]), float(timestamp[1]), chunk_index)
            )

    raw_matches: list[tuple[float, float, int, int, int] | None] = []
    sweep = 0
    for span in token_spans:
        tok_start, tok_end = _trim_whitespace_span(full_text, span)
        if tok_start >= tok_end:
            raw_matches.append(None)
            continue
        while sweep < len(timed_spans) and timed_spans[sweep][1] <= tok_start:
            sweep += 1
        matched: list[tuple[int, int, float, float, int]] = []
        cursor = sweep
        while cursor < len(timed_spans) and timed_spans[cursor][0] < tok_end:
            if timed_spans[cursor][1] > tok_start:
                matched.append(timed_spans[cursor])
            cursor += 1
        if matched:
            raw_matches.append(
                (matched[0][2], matched[-1][3], len(matched), matched[0][4], matched[-1][4])
            )
        else:
            raw_matches.append(None)

    return _fill_dropped_timings(raw_matches, token_group_ids)


def _concat_with_spans(texts: Sequence[str]) -> tuple[str, list[tuple[int, int]]]:
    spans: list[tuple[int, int]] = []
    cursor = 0
    for text in texts:
        end = cursor + len(text)
        spans.append((cursor, end))
        cursor = end
    return "".join(texts), spans


def _trim_whitespace_span(text: str, span: tuple[int, int]) -> tuple[int, int]:
    start = max(0, min(span[0], len(text)))
    end = max(start, min(span[1], len(text)))
    while start < end and text[start].isspace():
        start += 1
    while end > start and text[end - 1].isspace():
        end -= 1
    return start, end


def _locate_piece_spans(
    full_text: str, pieces: Sequence[str]
) -> list[tuple[int, int]]:
    """Recover monotonic character spans in ``full_text`` for SentencePiece pieces."""

    norm_chars: list[str] = []
    norm_to_orig: list[int] = []
    for index, char in enumerate(full_text):
        expanded = unicodedata.normalize("NFKC", char).casefold()
        for norm_char in expanded:
            norm_chars.append(norm_char)
            norm_to_orig.append(index)
    norm_text = "".join(norm_chars)

    spans: list[tuple[int, int]] = []
    cursor = 0
    for piece in pieces:
        norm_piece = unicodedata.normalize("NFKC", piece).casefold()
        needle = norm_piece.strip()
        if not needle:
            orig_pos = norm_to_orig[cursor] if cursor < len(norm_to_orig) else len(full_text)
            spans.append((orig_pos, orig_pos))
            continue
        found = norm_text.find(needle, cursor)
        if found < 0:
            orig_pos = norm_to_orig[cursor] if cursor < len(norm_to_orig) else len(full_text)
            spans.append((orig_pos, orig_pos))
            continue
        end_norm = found + len(needle)
        orig_start = norm_to_orig[found]
        orig_end = norm_to_orig[end_norm - 1] + 1
        spans.append((orig_start, orig_end))
        cursor = end_norm
    return spans


def _fill_dropped_timings(
    raw_matches: Sequence[tuple[float, float, int, int, int] | None],
    token_group_ids: Sequence[str],
) -> list[MappedTokenTiming]:
    """Fill dropped tokens without dragging a cue's start back to an earlier cue."""

    # Precompute the first timed token start within each group for leading drops.
    next_in_group_start: list[float | None] = [None] * len(raw_matches)
    seen_group: str | None = None
    seen_start: float | None = None
    for index in range(len(raw_matches) - 1, -1, -1):
        group_id = token_group_ids[index]
        if group_id != seen_group:
            seen_group = group_id
            seen_start = None
        match = raw_matches[index]
        if match is not None:
            seen_start = match[0]
        else:
            next_in_group_start[index] = seen_start

    mapped: list[MappedTokenTiming] = []
    last_end = 0.0
    last_group: str | None = None
    last_end_in_group: float | None = None
    for index, (match, group_id) in enumerate(
        zip(raw_matches, token_group_ids, strict=True)
    ):
        if group_id != last_group:
            last_group = group_id
            last_end_in_group = None
        if match is not None:
            start_s, end_s, count, first_idx, last_idx = match
            last_end = end_s
            last_end_in_group = end_s
            mapped.append(
                MappedTokenTiming(
                    start_s=start_s,
                    end_s=end_s,
                    cohere_subtokens=count,
                    cohere_dropped=False,
                    first_chunk_index=first_idx,
                    last_chunk_index=last_idx,
                )
            )
        else:
            if last_end_in_group is not None:
                anchor = last_end_in_group
            elif next_in_group_start[index] is not None:
                anchor = float(next_in_group_start[index])
            else:
                anchor = last_end
            mapped.append(
                MappedTokenTiming(
                    start_s=anchor,
                    end_s=anchor,
                    cohere_subtokens=0,
                    cohere_dropped=True,
                )
            )
    return mapped
