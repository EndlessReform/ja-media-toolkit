"""Human-readable concentration metrics for one timestamp distribution."""

from __future__ import annotations

from typing import Any


def strength_metrics(row: dict[str, Any], *, timestamp_step_s: float) -> dict[str, Any]:
    """Project existing compact values without re-reading or changing the row."""

    interval = row.get("mass_intervals", {}).get("0.8", [0, 0])
    return {
        "normalized_entropy": float(row["normalized_entropy"]),
        "peak_probability": float(row["max_probability"]),
        "runner_up_margin": float(row["top_two_probability_margin"]),
        "top64_retained_mass": float(row["top64_retained_mass"]),
        "mass_80_width_s": max(0, int(interval[1]) - int(interval[0]))
        * timestamp_step_s,
        "distribution_kind": str(row["distribution_kind"]),
    }
