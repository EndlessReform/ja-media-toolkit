"""Merge prepared cases with confirmed cached forced-alignment cohorts."""

from __future__ import annotations

from dataclasses import replace
from pathlib import Path

from .catalog import PreparedCase
from .cached_cohorts import materialize_cached_cohort
from .diverse_source import materialize_diverse_cohort


def discover_diverse_cohorts() -> list[PreparedCase]:
    """Offer one virtual source whose exact inputs are resolved at launch."""

    return [PreparedCase(
        source_key="canonical-diverse-series:v1",
        slice_path=Path(),
        case_name="canonical-diverse-series-25",
        label="Fresh canonical mix · up to 25 different series",
        cue_count=100,
        slice_label="Current canonical inputs and Kitsunekko subtitles",
        priority_source_indexes=(),
        source_kind="canonical-diverse-series",
    )]


def merge_configured_cohorts(
    prepared: list[PreparedCase], cases_path: Path,
    cached_cohorts: list[PreparedCase] | None = None,
) -> list[PreparedCase]:
    """Prefer prepared inputs and confirmed forced-aligner cache entries."""

    references = cached_cohorts or []
    by_name = {item.case_name: item for item in references}
    enriched = [
        replace(
            item,
            label=by_name.get(item.case_name, item).label,
            priority_source_indexes=(
                item.priority_source_indexes
                or by_name.get(item.case_name, item).priority_source_indexes
            ),
        )
        for item in prepared
    ]
    prepared_names = {item.case_name for item in enriched}
    return enriched + [
        item for item in references if item.case_name not in prepared_names
    ]


def materialize_cohort(
    source: PreparedCase,
    *,
    cases_path: Path,
    output_root: Path,
    audio_cache: Path | None = None,
    data_config: Path | None = None,
) -> Path:
    """Materialize one confirmed cached cohort into the prepared-slice shape."""

    if source.source_kind == "forced-aligner-cache":
        return materialize_cached_cohort(
            source,
            cases_path=cases_path,
            output_root=output_root,
            audio_cache=(audio_cache or output_root.parent / "audio-cache"),
        )
    if source.source_kind == "canonical-diverse-series":
        if data_config is None:
            raise ValueError("the diverse-series cohort requires a data config")
        return materialize_diverse_cohort(
            output_root=output_root,
            data_config=data_config,
            target_series=25,
        )

    raise ValueError(f"unsupported cohort source: {source.source_kind}")
