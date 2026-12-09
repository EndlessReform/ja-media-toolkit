"""Discover prepared annotation slices and prior experimental campaigns."""

from __future__ import annotations

from dataclasses import dataclass
import json
from pathlib import Path
import re
import tomllib
from typing import Any

from .io import fingerprint, read_json


_CASE_NAME = re.compile(r"anilist-(?P<series>[0-9]+)-e(?P<episode>[0-9]+)-")


@dataclass(frozen=True)
class PreparedCase:
    """One readable UI choice backed by an exact prepared case manifest."""

    source_key: str
    slice_path: Path
    case_name: str
    label: str
    cue_count: int
    slice_label: str
    priority_source_indexes: tuple[int, ...]
    source_kind: str = "prepared"


@dataclass(frozen=True)
class CampaignSummary:
    """Small projection of a campaign used by the lab index."""

    campaign_id: str
    root: Path
    label: str
    cue_count: int
    request_count: int
    captured_count: int
    rendered_count: int
    reviewed_count: int


def discover_prepared_cases(roots: list[Path]) -> list[PreparedCase]:
    """Find valid prepared slices below explicitly configured source roots."""

    found: list[PreparedCase] = []
    seen: set[Path] = set()
    for root in roots:
        resolved = root.expanduser().resolve()
        candidates = [resolved] if resolved.name == "slice.json" else resolved.glob("**/slice.json")
        for path in sorted(candidates):
            if path in seen or not path.is_file():
                continue
            seen.add(path)
            try:
                payload = read_json(path)
                if payload.get("schema_name") != "ja-media.forced-alignment.prepared-slice":
                    continue
                found.extend(_slice_cases(path, payload))
            except (OSError, ValueError, KeyError, json.JSONDecodeError):
                continue
    return sorted(found, key=lambda item: (item.slice_label, item.label, item.case_name))


def discover_campaigns(root: Path) -> list[CampaignSummary]:
    """List only direct, manifest-bearing children of the experiment root."""

    if not root.is_dir():
        return []
    campaigns = []
    for path in sorted(root.iterdir(), reverse=True):
        manifest_path = path / "manifest.json"
        if not path.is_dir() or not manifest_path.is_file():
            continue
        try:
            manifest = read_json(manifest_path)
            if not manifest.get("experimental"):
                continue
            selected_case = str(manifest.get("selection", {}).get("case") or "")
            if selected_case.startswith("anime-audio-"):
                continue
            sample = _first_jsonl(path / "sample.jsonl")
            campaigns.append(CampaignSummary(
                campaign_id=str(manifest["campaign_id"]),
                root=path,
                label=_campaign_label(sample, manifest),
                cue_count=int(manifest.get("cue_count", 0)),
                request_count=int(manifest.get("request_count", 0)),
                captured_count=len(list((path / "rows").glob("*.index.json"))),
                rendered_count=sum(
                    not plot.name.endswith(".full.png")
                    for plot in (path / "plots").glob("*/*.png")
                ),
                reviewed_count=_jsonl_lines(path / "review" / "human-judgments.jsonl"),
            ))
        except (OSError, ValueError, KeyError, json.JSONDecodeError):
            continue
    return campaigns


def _slice_cases(path: Path, payload: dict[str, Any]) -> list[PreparedCase]:
    result = []
    source_key = fingerprint({"slice": str(path), "schema": payload.get("schema_version")})[:16]
    slice_label = f"Prepared slice · episode {payload.get('episode', '?')} · {path.parent.name}"
    labels = _configured_labels(path)
    priorities = _reviewed_priorities(path)
    for item in payload.get("cases", []):
        case_name = str(item["case"])
        manifest_path = Path(str(item["case_manifest"]))
        if not manifest_path.is_file():
            manifest_path = path.parent / case_name / "case.json"
        manifest = read_json(manifest_path)
        cleaned = manifest.get("cleaned_subtitle", {})
        cues_path = manifest_path.parent / str(cleaned.get("input_cues", ""))
        result.append(PreparedCase(
            source_key=source_key,
            slice_path=path,
            case_name=case_name,
            label=_case_label(case_name, labels),
            cue_count=_jsonl_lines(cues_path),
            slice_label=slice_label,
            priority_source_indexes=tuple(priorities.get(case_name, [])),
        ))
    return result


def _case_label(case_name: str, labels: dict[tuple[str, int], str] | None = None) -> str:
    match = _CASE_NAME.match(case_name)
    if not match:
        return case_name.replace("-", " ")
    identity = (match["series"], int(match["episode"]))
    if labels and identity in labels:
        return labels[identity]
    return f"AniList series {identity[0]} · episode {identity[1]}"


def _campaign_label(sample: dict[str, Any], manifest: dict[str, Any]) -> str:
    series = str(sample.get("series") or "Prepared annotations")
    return f"{_case_label(series)} · {int(manifest.get('cue_count', 0))} cues"


def _configured_labels(slice_path: Path) -> dict[tuple[str, int], str]:
    config = next((parent / "cases.toml" for parent in slice_path.parents if (parent / "cases.toml").is_file()), None)
    if config is None:
        return {}
    payload = tomllib.loads(config.read_text(encoding="utf-8"))
    result = {}
    for item in payload.get("case", []):
        series = str(item.get("series_id") or "")
        episode = int(item.get("episode") or 0)
        name = str(item.get("name") or "").strip()
        if series and episode and name:
            title = name.replace("-cleaned", "").replace("-netflix", " · Netflix").replace("-", " ").title()
            result[(series, episode)] = title
    return result


def _reviewed_priorities(slice_path: Path) -> dict[str, list[int]]:
    targets = next(
        (parent / "edge-dialogue-targets.json" for parent in slice_path.parents if (parent / "edge-dialogue-targets.json").is_file()),
        None,
    )
    if targets is None:
        return {}
    payload = read_json(targets)
    result: dict[str, list[int]] = {}
    for item in payload.get("targets", []):
        result.setdefault(str(item["case"]), []).append(int(item["source_index"]))
    return result


def _first_jsonl(path: Path) -> dict[str, Any]:
    if not path.is_file():
        return {}
    with path.open(encoding="utf-8") as stream:
        for line in stream:
            if line.strip():
                value = json.loads(line)
                return value if isinstance(value, dict) else {}
    return {}


def _jsonl_lines(path: Path) -> int:
    if not path.is_file():
        return 0
    with path.open(encoding="utf-8") as stream:
        return sum(bool(line.strip()) for line in stream)
