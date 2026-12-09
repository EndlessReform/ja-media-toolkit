from qwen3_distribution_review.outliers import is_crop_edge, isolated_extreme


def test_crop_edge_covers_one_timestamp_step_at_either_boundary() -> None:
    assert is_crop_edge(.08, 60, timestamp_step_s=.08)
    assert is_crop_edge(59.92, 60, timestamp_step_s=.08)
    assert not is_crop_edge(.16, 60, timestamp_step_s=.08)


def test_flags_one_far_endpoint_against_four_tight_placements() -> None:
    result = isolated_extreme(
        {"p1": 10.0, "p2": 10.08, "p3": 10.16, "p4": 10.24, "p5": 30.0},
        timestamp_step_s=.08,
    )

    assert set(result) == {"p5"}
    assert result["p5"]["extreme_outlier"] is True
    assert result["p5"]["outlier_separation_s"] > 19


def test_does_not_choose_between_two_extremes() -> None:
    result = isolated_extreme(
        {"p1": 0.0, "p2": 20.0, "p3": 20.08, "p4": 20.16, "p5": 40.0},
        timestamp_step_s=.08,
    )

    assert result == {}


def test_accepts_wide_gap_when_other_four_stay_within_four_seconds() -> None:
    result = isolated_extreme(
        {"p1": 10.0, "p2": 11.0, "p3": 12.0, "p4": 13.0, "p5": 30.0},
        timestamp_step_s=.08,
    )

    assert set(result) == {"p5"}


def test_requires_all_five_placements_and_three_seconds() -> None:
    assert isolated_extreme(
        {"p1": 10.0, "p2": 10.0, "p3": 10.0, "p4": 12.99, "p5": 10.0},
        timestamp_step_s=.08,
    ) == {}
    assert isolated_extreme(
        {"p1": 10.0, "p2": 10.0, "p3": 10.0, "p4": 30.0},
        timestamp_step_s=.08,
    ) == {}
