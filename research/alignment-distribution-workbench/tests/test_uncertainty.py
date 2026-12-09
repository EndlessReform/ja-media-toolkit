from qwen3_distribution_review.uncertainty import strength_metrics


def test_projects_probability_concentration_metrics() -> None:
    result = strength_metrics({
        "normalized_entropy": .25,
        "max_probability": .7,
        "top_two_probability_margin": .55,
        "top64_retained_mass": .98,
        "mass_intervals": {"0.8": [100, 112]},
        "distribution_kind": "logits",
    }, timestamp_step_s=.08)

    assert result == {
        "normalized_entropy": .25,
        "peak_probability": .7,
        "runner_up_margin": .55,
        "top64_retained_mass": .98,
        "mass_80_width_s": .96,
        "distribution_kind": "logits",
    }
