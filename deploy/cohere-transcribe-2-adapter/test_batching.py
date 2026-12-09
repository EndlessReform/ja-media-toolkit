from __future__ import annotations

from collections import UserDict

import pytest
import torch

from batching import (
    concat_alignment_logits,
    iter_chunk_slices,
    pad_and_concat_features,
    slice_alignment_logits,
)


class _FakeModelOutput(UserDict):
    """Minimal stand-in for a HuggingFace ModelOutput mapping."""


def test_pad_and_concat_features_handles_time_last_and_time_mid() -> None:
    # (C, T, F) layout
    f1 = torch.ones((2, 10, 4))
    m1 = torch.ones((2, 10), dtype=torch.long)
    f2 = torch.full((3, 14, 4), 2.0)
    m2 = torch.ones((3, 14), dtype=torch.long)

    feat, mask, slices = pad_and_concat_features([f1, f2], [m1, m2])
    assert feat.shape == (5, 14, 4)
    assert mask.shape == (5, 14)
    assert slices == [(0, 2), (2, 5)]
    assert torch.all(feat[:2, 10:, :] == 0)
    assert torch.all(mask[:2, 10:] == 0)
    assert torch.all(feat[2:, :, :] == 2.0)

    # (C, F, T) layout
    g1 = torch.ones((1, 4, 8))
    gm1 = torch.ones((1, 8), dtype=torch.long)
    g2 = torch.full((2, 4, 12), 3.0)
    gm2 = torch.ones((2, 12), dtype=torch.long)

    g_feat, g_mask, g_slices = pad_and_concat_features([g1, g2], [gm1, gm2])
    assert g_feat.shape == (3, 4, 12)
    assert g_slices == [(0, 1), (1, 3)]
    assert torch.all(g_feat[:1, :, 8:] == 0)
    assert torch.all(g_mask[:1, 8:] == 0)


def test_iter_chunk_slices_and_concat_and_slice_alignment_logits() -> None:
    assert list(iter_chunk_slices(5, 2)) == [(0, 2), (2, 4), (4, 5)]

    out1 = _FakeModelOutput(
        word_timestamp_logits=torch.arange(2 * 3 * 4).reshape(2, 3, 4),
        boundary_logits=torch.ones((2, 6)),
        meta="keep-me",
    )
    out2 = _FakeModelOutput(
        word_timestamp_logits=torch.arange(3 * 3 * 4).reshape(3, 3, 4) + 100,
        boundary_logits=torch.full((3, 6), 2.0),
        meta="keep-me",
    )
    merged = concat_alignment_logits([out1, out2])
    assert isinstance(merged, _FakeModelOutput)
    assert merged["word_timestamp_logits"].shape == (5, 3, 4)
    assert merged["boundary_logits"].shape == (5, 6)
    assert merged["meta"] == "keep-me"

    item0 = slice_alignment_logits(merged, start=0, end=2, total_chunks=5)
    item1 = slice_alignment_logits(merged, start=2, end=5, total_chunks=5)
    assert torch.equal(item0["word_timestamp_logits"], out1["word_timestamp_logits"])
    assert torch.equal(item1["boundary_logits"], out2["boundary_logits"])
    assert item1["meta"] == "keep-me"


def test_pad_and_concat_rejects_empty() -> None:
    with pytest.raises(ValueError, match="non-empty"):
        pad_and_concat_features([], [])
