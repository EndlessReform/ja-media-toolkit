"""Unit tests for full-text SentencePiece chunk-to-token span mapping."""

from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

import pytest

from span_mapping import map_chunks_to_tokens


def test_cross_token_sentencepiece_merge_does_not_drift_later_tokens() -> None:
    # Caller splits "だ" + "そう" + "だ" + "よ", but SentencePiece merges
    # "だそう" and "だよ" into 2 pieces instead of 4.
    token_texts = ["だ", "そう", "だ", "よ", "次", "の", "台詞"]
    group_ids = ["g1", "g1", "g1", "g1", "g2", "g2", "g2"]
    words = [
        ("だそう", [1, 2]),
        ("だよ", [3, 4]),
        ("次の", [5, 6]),
        ("台詞", [7, 8]),
    ]
    offsets = [(0, 3), (3, 5), (5, 7), (7, 9)]
    chunks = [
        {"text": "だそう", "timestamp": (1.0, 1.4)},
        {"text": "だよ", "timestamp": (1.4, 1.8)},
        {"text": "次の", "timestamp": (5.0, 5.3)},
        {"text": "台詞", "timestamp": (5.3, 5.9)},
    ]

    mapped = map_chunks_to_tokens(
        token_texts=token_texts,
        token_group_ids=group_ids,
        words=words,
        chunks=chunks,
        piece_offsets=offsets,
    )

    assert not any(item.cohere_dropped for item in mapped)
    assert (mapped[0].start_s, mapped[0].end_s) == (1.0, 1.4)
    assert (mapped[1].start_s, mapped[1].end_s) == (1.0, 1.4)
    assert (mapped[4].start_s, mapped[4].end_s) == (5.0, 5.3)
    assert (mapped[6].start_s, mapped[6].end_s) == (5.3, 5.9)


def test_leading_dropped_token_anchors_to_own_cue_not_previous_cue() -> None:
    token_texts = ["前", "荒", "れ", "る", "！"]
    group_ids = ["g1", "g2", "g2", "g2", "g2"]
    words = [
        ("前", [1]),
        ("荒", []),  # byte-fallback dropped
        ("れる", [2, 3]),
        ("！", []),  # punctuation dropped
    ]
    offsets = [(0, 1), (1, 2), (2, 4), (4, 5)]
    chunks = [
        {"text": "前", "timestamp": (1.0, 1.3)},
        {"text": "れる", "timestamp": (10.0, 10.5)},
    ]

    mapped = map_chunks_to_tokens(
        token_texts=token_texts,
        token_group_ids=group_ids,
        words=words,
        chunks=chunks,
        piece_offsets=offsets,
    )

    assert mapped[1].cohere_dropped is True
    assert (mapped[1].start_s, mapped[1].end_s) == (10.0, 10.0)
    assert mapped[4].cohere_dropped is True
    assert (mapped[4].start_s, mapped[4].end_s) == (10.5, 10.5)


def test_metaspace_leading_whitespace_does_not_bleed_into_prior_token() -> None:
    token_texts = ["あの… ", "八丁標"]
    group_ids = ["g1", "g1"]
    words = [
        ("あの", [1]),
        ("…", []),
        (" 八丁標", [2, 3, 4]),
    ]
    offsets = [(0, 2), (2, 3), (3, 7)]
    chunks = [
        {"text": "あの", "timestamp": (2.0, 2.3)},
        {"text": " 八丁標", "timestamp": (3.0, 3.8)},
    ]

    mapped = map_chunks_to_tokens(
        token_texts=token_texts,
        token_group_ids=group_ids,
        words=words,
        chunks=chunks,
        piece_offsets=offsets,
    )

    assert (mapped[0].start_s, mapped[0].end_s) == (2.0, 2.3)
    assert (mapped[1].start_s, mapped[1].end_s) == (3.0, 3.8)


def test_fallback_locator_handles_nfkc_fullwidth_and_tail_unaligned() -> None:
    token_texts = ["よ～く", "見て", "ね～"]
    group_ids = ["g1", "g1", "g1"]
    words = [
        ("よ~く", [1, 2]),
        ("見て", [3, 4]),
        ("ね", [5]),
        ("~", []),
    ]
    # Simulate tail unaligned ("ね" omitted from chunks) and no piece_offsets.
    chunks = [
        {"text": "よ~く", "timestamp": (4.0, 4.5)},
        {"text": "見て", "timestamp": (4.5, 4.9)},
    ]

    mapped = map_chunks_to_tokens(
        token_texts=token_texts,
        token_group_ids=group_ids,
        words=words,
        chunks=chunks,
        piece_offsets=None,
    )

    assert (mapped[0].start_s, mapped[0].end_s) == (4.0, 4.5)
    assert (mapped[1].start_s, mapped[1].end_s) == (4.5, 4.9)
    assert mapped[2].cohere_dropped is True
    assert (mapped[2].start_s, mapped[2].end_s) == (4.9, 4.9)


def test_raises_if_chunks_exceed_timeable_words() -> None:
    with pytest.raises(RuntimeError, match="timeable full-text pieces"):
        map_chunks_to_tokens(
            token_texts=["あ"],
            token_group_ids=["g1"],
            words=[("あ", [1])],
            chunks=[
                {"text": "あ", "timestamp": (0.0, 0.2)},
                {"text": "い", "timestamp": (0.2, 0.4)},
            ],
            piece_offsets=[(0, 1)],
        )
