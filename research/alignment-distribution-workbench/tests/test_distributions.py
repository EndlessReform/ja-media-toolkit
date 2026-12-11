import numpy as np
import pytest

import qwen3_distribution_review.distributions as module
from qwen3_distribution_review.distributions import derive_rows, probabilities


def test_derivations_share_one_normalized_row() -> None:
    logits = np.full((1, 5000), -8, dtype=np.float16)
    logits[0, 100] = 8
    logits[0, 350] = 7
    summary = derive_rows(logits, step_ms=80)[0]

    assert summary["argmax_index"] == 100
    assert summary["argmax_s"] == 8
    assert summary["top64_indexes"][0] == 100
    assert sum(summary["histogram"]) == pytest.approx(1, abs=1e-6)
    assert 0 < summary["top64_retained_mass"] <= 1
    assert summary["peaks"][0]["index"] == 100


def test_probability_rows_are_preserved() -> None:
    row = np.array([[0.2, 0.3, 0.5]], dtype=np.float32)
    np.testing.assert_allclose(probabilities(row), row)


def test_large_derivation_is_bounded_to_row_blocks(monkeypatch: pytest.MonkeyPatch) -> None:
    original = module.probabilities
    block_sizes = []

    def recording(values: np.ndarray) -> np.ndarray:
        block_sizes.append(len(values))
        return original(values)

    monkeypatch.setattr(module, "probabilities", recording)
    rows = np.full((130, 12), 1 / 12, dtype=np.float16)
    derive_rows(rows, step_ms=80, buckets=4, block_rows=64)
    assert block_sizes == [64, 64, 2]
