"""Reduce forced-alignment token outputs to cue-level review signals."""

from __future__ import annotations

from collections import Counter
from statistics import mean
from typing import Any, Iterable

from ja_media_inference.forced_alignment.audio_probe import audio_edge_distance
from ja_media_inference.forced_alignment.text_units import TokenAlignment


def summarize_token_scores(
    items: Iterable[TokenAlignment],
    *,
    crop_duration_s: float | None = None,
) -> dict[str, Any]:
    """Return distribution, timing, and backend diagnostic signals."""

    tokens = list(items)
    if not tokens:
        return {}
    endpoint_rows = [
        alignment.metadata[key]
        for alignment in tokens
        for key in ("start_distribution", "end_distribution")
        if key in alignment.metadata
    ]
    starts = [item.start_s for item in tokens]
    ends = [item.end_s for item in tokens]
    endpoints = starts + ends
    buckets = Counter(endpoints)
    confidences = [item.confidence for item in tokens if item.confidence is not None]
    if endpoint_rows:
        min_edge_distance_s = min(
            float(row["edge_distance_s"]) for row in endpoint_rows
        )
        distribution_signals: dict[str, float | None] = {
            "min_endpoint_max_probability": min(
                float(row["max_probability"]) for row in endpoint_rows
            ),
            "mean_endpoint_max_probability": mean(
                float(row["max_probability"]) for row in endpoint_rows
            ),
            "min_top_two_probability_margin": min(
                float(row["top_two_probability_margin"]) for row in endpoint_rows
            ),
            "max_normalized_entropy": max(
                float(row["normalized_entropy"]) for row in endpoint_rows
            ),
        }
    else:
        if crop_duration_s is not None:
            min_edge_distance_s = min(
                audio_edge_distance(time_s, crop_duration_s) for time_s in endpoints
            )
        else:
            min_edge_distance_s = min(max(0.0, time_s) for time_s in endpoints)
        distribution_signals = {
            "min_endpoint_max_probability": None,
            "mean_endpoint_max_probability": None,
            "min_top_two_probability_margin": None,
            "max_normalized_entropy": None,
        }
    signals: dict[str, Any] = {
        **distribution_signals,
        "min_edge_distance_s": min_edge_distance_s,
        "zero_duration_token_count": sum(item.end_s == item.start_s for item in tokens),
        "reversed_token_count": sum(item.end_s < item.start_s for item in tokens),
        "repeated_timestamp_count": sum(count - 1 for count in buckets.values()),
        "backward_token_count": sum(
            current.start_s < previous.start_s
            for previous, current in zip(tokens, tokens[1:])
        ),
        "aligned_duration_s": max(endpoints) - min(endpoints),
        "token_confidence_min": min(confidences) if confidences else None,
    }
    if any(
        key in item.metadata
        for item in tokens
        for key in ("cohere_subtokens", "cohere_dropped", "alignment_error")
    ):
        dropped_tokens = [
            item.token.text for item in tokens if item.metadata.get("cohere_dropped")
        ]
        alignment_errors = sorted(
            {
                str(item.metadata["alignment_error"])
                for item in tokens
                if item.metadata.get("alignment_error")
            }
        )
        signals["cohere_dropped_token_count"] = len(dropped_tokens)
        signals["cohere_dropped_tokens"] = dropped_tokens
        signals["alignment_errors"] = alignment_errors
    return signals
