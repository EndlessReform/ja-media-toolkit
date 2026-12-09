"""Derive all review representations from one saved timestamp matrix."""

from __future__ import annotations

import math
from typing import Any

import numpy as np


def probabilities(values: np.ndarray) -> np.ndarray:
    """Interpret rows as probabilities when normalized, otherwise apply softmax."""

    matrix = np.asarray(values, dtype=np.float32)
    if matrix.ndim != 2 or matrix.shape[1] == 0:
        raise ValueError("timestamp distributions must be a non-empty matrix")
    sums = matrix.sum(axis=1)
    normalized = np.logical_and(
        np.all(matrix >= 0, axis=1), np.isclose(sums, 1, rtol=1e-3, atol=1e-3)
    )
    result = np.empty_like(matrix)
    if np.any(normalized):
        result[normalized] = matrix[normalized] / sums[normalized, None]
    if np.any(~normalized):
        logits = matrix[~normalized]
        weights = np.exp(logits - logits.max(axis=1, keepdims=True))
        result[~normalized] = weights / weights.sum(axis=1, keepdims=True)
    return result


def derive_rows(
    values: np.ndarray, *, step_ms: float, buckets: int = 250, block_rows: int = 64
) -> list[dict[str, Any]]:
    """Build compact, top-64, histogram, interval, and peak records."""

    source = np.asarray(values)
    if source.ndim != 2 or source.shape[1] == 0:
        raise ValueError("timestamp distributions must be a non-empty matrix")
    results: list[dict[str, Any]] = []
    for start in range(0, len(source), block_rows):
        block = np.asarray(source[start : start + block_rows], dtype=np.float32)
        sums = block.sum(axis=1)
        normalized = np.logical_and(
            np.all(block >= 0, axis=1), np.isclose(sums, 1, rtol=1e-3, atol=1e-3)
        )
        matrix = probabilities(block)
        results.extend(
            _derive_one(
                row,
                step_ms=step_ms,
                buckets=buckets,
                distribution_kind="probabilities" if normalized[index] else "logits",
            )
            for index, row in enumerate(matrix)
        )
    return results


def _derive_one(
    row: np.ndarray, *, step_ms: float, buckets: int, distribution_kind: str
) -> dict[str, Any]:
    best_index = int(row.argmax())
    top_count = min(64, len(row))
    indexes = np.argpartition(row, -top_count)[-top_count:]
    indexes = indexes[np.argsort(row[indexes])[::-1]]
    top_values = row[indexes]
    histogram = [float(chunk.sum()) for chunk in np.array_split(row, buckets)]
    positive = row[row > 0]
    entropy = float(-(positive * np.log(positive)).sum())
    intervals = {
        str(level): _mass_interval(row, best_index, level)
        for level in (0.5, 0.8, 0.95)
    }
    return {
        "argmax_index": best_index,
        "distribution_kind": distribution_kind,
        "argmax_s": best_index * step_ms / 1000,
        "max_probability": float(row[best_index]),
        "top_two_probability_margin": float(
            abs(np.diff(np.partition(row, -2)[-2:])[0]) if len(row) > 1 else row[0]
        ),
        "normalized_entropy": entropy / math.log(len(row)) if len(row) > 1 else 0.0,
        "top64_indexes": [int(value) for value in indexes],
        "top64_probabilities": [float(value) for value in top_values],
        "top64_retained_mass": float(top_values.sum()),
        "tail_mass": float(max(0.0, 1.0 - top_values.sum())),
        "histogram": histogram,
        "mass_intervals": intervals,
        "peaks": _local_peaks(row, step_ms),
    }


def _mass_interval(row: np.ndarray, center: int, target: float) -> list[int]:
    left = right = center
    mass = float(row[center])
    while mass < target and (left > 0 or right < len(row) - 1):
        left_value = row[left - 1] if left else -1
        right_value = row[right + 1] if right < len(row) - 1 else -1
        if right_value > left_value:
            right += 1
            mass += float(row[right])
        else:
            left -= 1
            mass += float(row[left])
    return [left, right]


def _local_peaks(row: np.ndarray, step_ms: float) -> list[dict[str, float | int]]:
    if len(row) < 3:
        candidates = np.arange(len(row))
    else:
        candidates = np.flatnonzero((row[1:-1] > row[:-2]) & (row[1:-1] >= row[2:])) + 1
    floor = max(float(row.max()) * 0.08, 1 / len(row))
    candidates = candidates[row[candidates] >= floor]
    selected = sorted(candidates, key=lambda index: float(row[index]), reverse=True)[:12]
    return [
        {
            "index": int(index),
            "time_s": float(index * step_ms / 1000),
            "probability": float(row[index]),
        }
        for index in selected
    ]
