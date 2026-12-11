"""Unit tests for Cohere CTC forward-backward endpoint posteriors."""

from __future__ import annotations

import numpy as np
import pytest

from ctc_posteriors import (
    TIMESTAMP_CLASSES,
    ctc_label_endpoint_posteriors,
    map_posteriors_to_tokens,
)
from span_mapping import map_chunks_to_tokens


def _log_softmax(logits: np.ndarray) -> np.ndarray:
    shifted = logits - logits.max(axis=-1, keepdims=True)
    return shifted - np.log(np.exp(shifted).sum(axis=-1, keepdims=True))


def test_crisp_emissions_peak_at_exact_start_and_end_bins() -> None:
    # Blank = 0, labels = [1, 2]; label 1 at frames 2..3, label 2 at frames 6..7.
    logits = np.full((12, 4), -10.0, dtype=np.float64)
    logits[:, 0] = 6.0  # blank default
    logits[2:4, 0] = -10.0
    logits[2:4, 1] = 6.0
    logits[6:8, 0] = -10.0
    logits[6:8, 2] = 6.0

    start_probs, end_probs = ctc_label_endpoint_posteriors(
        _log_softmax(logits), [1, 2], blank_id=0, num_classes=64
    )

    assert start_probs.shape == (2, 64)
    assert end_probs.shape == (2, 64)
    assert np.allclose(start_probs.sum(axis=1), 1.0, atol=1e-5)
    assert np.allclose(end_probs.sum(axis=1), 1.0, atol=1e-5)
    assert int(start_probs[0].argmax()) == 2
    assert int(end_probs[0].argmax()) == 4  # exclusive end of frame 3
    assert int(start_probs[1].argmax()) == 6
    assert int(end_probs[1].argmax()) == 8  # exclusive end of frame 7
    assert start_probs[0, 2] > 0.99
    assert end_probs[1, 8] > 0.99


def test_repeated_adjacent_labels_respect_blank_separation() -> None:
    # Repeated labels [1, 1] MUST be separated by at least one blank frame.
    logits = np.full((8, 3), -8.0, dtype=np.float64)
    logits[:, 0] = 4.0
    logits[1, 0], logits[1, 1] = -8.0, 5.0
    logits[4, 0], logits[4, 1] = -8.0, 5.0

    start_probs, end_probs = ctc_label_endpoint_posteriors(
        _log_softmax(logits), [1, 1], blank_id=0, num_classes=32
    )

    assert np.allclose(start_probs.sum(axis=1), 1.0, atol=1e-5)
    assert np.allclose(end_probs.sum(axis=1), 1.0, atol=1e-5)
    assert int(start_probs[0].argmax()) == 1
    assert int(end_probs[0].argmax()) == 2
    assert int(start_probs[1].argmax()) == 4
    assert int(end_probs[1].argmax()) == 5


def test_bimodal_audio_splits_probability_mass_across_both_occurrences() -> None:
    # Label 1 appears symmetrically at frame 2 and frame 8; both paths are equally likely.
    logits = np.full((12, 3), -10.0, dtype=np.float64)
    logits[:, 0] = 5.0
    logits[2, 1] = 5.0
    logits[8, 1] = 5.0

    start_probs, end_probs = ctc_label_endpoint_posteriors(
        _log_softmax(logits), [1], blank_id=0, num_classes=32
    )

    assert np.allclose(start_probs.sum(axis=1), 1.0, atol=1e-5)
    assert start_probs[0, 2] == pytest.approx(0.5, abs=0.05)
    assert start_probs[0, 8] == pytest.approx(0.5, abs=0.05)
    assert end_probs[0, 3] == pytest.approx(0.5, abs=0.05)
    assert end_probs[0, 9] == pytest.approx(0.5, abs=0.05)


def test_fast_speech_split_two_conserves_probability() -> None:
    # 3 frames for labels [1, 1, 2] (min_frames = 3 + 1 repeat = 4 -> triggers split=2).
    rng = np.random.default_rng(7)
    logits = rng.normal(size=(3, 5))

    start_probs, end_probs = ctc_label_endpoint_posteriors(
        _log_softmax(logits), [1, 1, 2], blank_id=0, num_classes=32
    )

    assert start_probs.shape == (3, 32)
    assert np.allclose(start_probs.sum(axis=1), 1.0, atol=1e-5)
    assert np.allclose(end_probs.sum(axis=1), 1.0, atol=1e-5)


def test_map_posteriors_to_tokens_handles_multi_label_and_dropped_tokens() -> None:
    words = [("あいう", [1, 2]), ("~", []), ("え", [3])]
    chunks = [
        {"text": "あいう", "timestamp": (0.16, 0.40)},
        {"text": "え", "timestamp": (0.80, 0.96)},
    ]
    mapped = map_chunks_to_tokens(
        token_texts=["あいう", "~", "え"],
        token_group_ids=["c1", "c1", "c1"],
        words=words,
        chunks=chunks,
    )
    logits = np.full((16, 5), -8.0, dtype=np.float64)
    logits[:, 0] = 5.0
    logits[2, 0], logits[2, 1] = -8.0, 5.0
    logits[4, 0], logits[4, 2] = -8.0, 5.0
    logits[10, 0], logits[10, 3] = -8.0, 5.0

    start_probs, end_probs = ctc_label_endpoint_posteriors(
        _log_softmax(logits), [1, 2, 3], blank_id=0
    )
    rows = map_posteriors_to_tokens(
        mapped_timings=mapped,
        words=words,
        label_start_probs=start_probs,
        label_end_probs=end_probs,
    )

    assert rows.shape == (6, TIMESTAMP_CLASSES)
    assert rows.dtype == np.dtype("<f2")
    assert np.all(np.isfinite(rows))
    assert np.allclose(rows.sum(axis=1), 1.0, atol=2e-2)
    # Token 0 ("あいう"): start from label 1 (bin 2), end from label 2 (bin 5)
    assert int(rows[0].argmax()) == 2
    assert int(rows[1].argmax()) == 5
    # Token 1 ("~", dropped): anchored at 0.40s -> bin 5
    assert int(rows[2].argmax()) == 5
    assert int(rows[3].argmax()) == 5
    # Token 2 ("え"): start from label 3 (bin 10), end from label 3 (bin 11)
    assert int(rows[4].argmax()) == 10
    assert int(rows[5].argmax()) == 11
