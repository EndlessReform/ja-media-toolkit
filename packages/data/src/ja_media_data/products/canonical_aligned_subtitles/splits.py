"""Deterministic series-stratified train/val/test assignment for Gold v1."""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Sequence
from dataclasses import dataclass
import hashlib


@dataclass(frozen=True)
class SeriesSummary:
    """Episode count and subtitle-format composition for one series."""

    series_id: str
    episode_count: int
    ass_episode_count: int


def assign_series_splits(
    series_summaries: Sequence[SeriesSummary],
    *,
    val_ratio: float = 0.10,
    test_ratio: float = 0.10,
    seed: str = "gold-aligned-v1",
) -> dict[str, str]:
    """Assign every series to ``train``, ``val``, or ``test`` with zero series leakage.

    Stratifies by format (SRT-only vs. has-ASS) and sorts by episode count
    descending within each stratum (breaking ties by deterministic SHA-256 hash)
    so val and test each receive a balanced mix of series lengths and formats
    close to ``val_ratio`` / ``test_ratio`` of total episodes.
    """

    if not series_summaries:
        return {}

    strata: dict[bool, list[SeriesSummary]] = defaultdict(list)
    for item in series_summaries:
        strata[item.ass_episode_count > 0].append(item)

    splits: dict[str, str] = {}
    for has_ass in (True, False):
        group = sorted(
            strata[has_ass],
            key=lambda s: (
                -s.episode_count,
                hashlib.sha256(f"{seed}:{s.series_id}".encode("utf-8")).hexdigest(),
            ),
        )
        if not group:
            continue
        stratum_eps = sum(s.episode_count for s in group)
        target_val = max(1, round(stratum_eps * val_ratio)) if len(group) >= 3 else 0
        target_test = max(1, round(stratum_eps * test_ratio)) if len(group) >= 3 else 0
        counts = {"train": 0, "val": 0, "test": 0}

        for idx, item in enumerate(group):
            if idx == 0 and len(group) >= 3:
                choice = "train"
            else:
                val_deficit = target_val - counts["val"]
                test_deficit = target_test - counts["test"]
                can_val = val_deficit > 0 and item.episode_count <= max(val_deficit * 1.6, 15)
                can_test = test_deficit > 0 and item.episode_count <= max(test_deficit * 1.6, 15)
                if can_val and can_test:
                    choice = "val" if val_deficit >= test_deficit else "test"
                elif can_val:
                    choice = "val"
                elif can_test:
                    choice = "test"
                else:
                    choice = "train"
            splits[item.series_id] = choice
            counts[choice] += item.episode_count

    return splits
