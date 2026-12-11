"""Detect one isolated placement collapse without judging alignment quality."""

from __future__ import annotations

from collections.abc import Mapping
import math
from typing import Any


MINIMUM_SEPARATION_S = 3.0
MINIMUM_SEPARATION_MULTIPLE = 8.0
WIDE_SEPARATION_S = 8.0
MAXIMUM_OTHER_FOUR_RANGE_S = 4.0
EXPECTED_PLACEMENTS = 5


def is_crop_edge(local_s: float, duration_s: float, *, timestamp_step_s: float) -> bool:
    """Return whether an argmax is within one timestamp step of a crop boundary."""

    return local_s <= timestamp_step_s or local_s >= duration_s - timestamp_step_s


def isolated_extreme(
    values: Mapping[str, float], *, timestamp_step_s: float
) -> dict[str, dict[str, float | bool]]:
    """Flag one extreme only when the other four define a much tighter range.

    This is deliberately a display diagnostic. It removes a lone collapsed
    placement from chart fitting but makes no claim that the remaining timing is
    correct, ordered, or suitable as a quality target.
    """

    finite = [
        (identity, float(value))
        for identity, value in values.items()
        if math.isfinite(float(value))
    ]
    if len(finite) != EXPECTED_PLACEMENTS:
        return {}
    finite.sort(key=lambda item: item[1])
    candidates = [
        (finite[0], finite[1][1] - finite[0][1], finite[-1][1] - finite[1][1]),
        (finite[-1], finite[-1][1] - finite[-2][1], finite[-2][1] - finite[0][1]),
    ]
    matches = []
    for (identity, _), separation, remaining_range in candidates:
        denominator = max(timestamp_step_s, remaining_range)
        multiple = separation / denominator
        relative_extreme = (
            separation >= MINIMUM_SEPARATION_S
            and multiple >= MINIMUM_SEPARATION_MULTIPLE
        )
        wide_extreme = (
            separation >= WIDE_SEPARATION_S
            and remaining_range <= MAXIMUM_OTHER_FOUR_RANGE_S
        )
        if relative_extreme or wide_extreme:
            matches.append((identity, separation, remaining_range, multiple))
    if len(matches) != 1:
        return {}
    identity, separation, remaining_range, multiple = matches[0]
    return {
        identity: {
            "extreme_outlier": True,
            "outlier_separation_s": separation,
            "other_four_range_s": remaining_range,
            "outlier_separation_multiple": multiple,
        }
    }


def endpoint_extremes(
    placement_rows: list[tuple[str, list[dict[str, Any]]]],
    *,
    timestamp_step_s: float,
) -> dict[tuple[str, str, str], dict[str, float | bool]]:
    """Index isolated extremes by placement, token, and endpoint."""

    groups: dict[tuple[str, str], dict[str, float]] = {}
    for placement_id, rows in placement_rows:
        for row in rows:
            key = (str(row["token_id"]), str(row["endpoint"]))
            groups.setdefault(key, {})[placement_id] = float(row["episode_argmax_s"])
    result = {}
    for (token_id, endpoint), values in groups.items():
        for placement_id, details in isolated_extreme(
            values, timestamp_step_s=timestamp_step_s
        ).items():
            result[(placement_id, token_id, endpoint)] = details
    return result
