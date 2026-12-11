"""Read-only campaign projection plus append-only review writes."""

from __future__ import annotations

from pathlib import Path
from datetime import datetime, timezone
import math
from typing import Any

import numpy as np

from .distributions import probabilities
from .io import append_jsonl, fingerprint, read_json, read_jsonl
from .outliers import endpoint_extremes, is_crop_edge
from .uncertainty import strength_metrics


class CampaignStore:
    """Join immutable campaign files for the disposable web process."""

    def __init__(self, root: Path) -> None:
        self.root = root.resolve()
        self.manifest = read_json(self.root / "manifest.json")
        if not self.manifest.get("experimental"):
            raise ValueError("workbench accepts only experimental campaigns")
        self.samples = read_jsonl(self.root / "sample.jsonl")
        self.requests = read_jsonl(self.root / "requests.jsonl")

    @property
    def judgments_path(self) -> Path:
        return self.root / "review" / "human-judgments.jsonl"

    def judgments(self) -> list[dict[str, Any]]:
        return read_jsonl(self.judgments_path)

    def agent_reviews(self) -> list[dict[str, Any]]:
        return read_jsonl(self.root / "review" / "agent-reviews.jsonl")

    def sample(self, cue_id: str) -> dict[str, Any]:
        return next(row for row in self.samples if str(row["cue_id"]) == cue_id)

    def requests_for(self, cue_id: str) -> list[dict[str, Any]]:
        return sorted(
            [row for row in self.requests if str(row["cue_id"]) == cue_id],
            key=lambda row: row["placement_id"],
        )

    def compact(self, request_id: str) -> dict[str, Any]:
        if request_id not in {row["request_id"] for row in self.requests}:
            raise KeyError(request_id)
        return read_json(self.root / "compact" / f"{request_id}.json")

    def endpoint(self, request_id: str, row: int) -> dict[str, Any]:
        compact = self.compact(request_id)
        full = self._row_probabilities(request_id, row)
        return {
            "request_id": request_id,
            "row": row,
            "endpoint_count": len(compact["endpoints"]),
            "endpoint_labels": [
                {
                    "row": item["row"],
                    "token_text": item["token_text"],
                    "endpoint": item["endpoint"],
                    "target_cue": item.get("target_cue", True),
                }
                for item in compact["endpoints"]
            ],
            "summary": compact["endpoints"][row],
            "probabilities": [float(value) for value in full],
        }

    def cue_comparison(self, cue_id: str) -> dict[str, Any]:
        """Project target endpoints onto one episode clock for human review."""

        sample = self.sample(cue_id)
        requests = self.requests_for(cue_id)
        step_s = self._timestamp_step_s()
        request_rows = []
        by_endpoint: dict[tuple[str, str], list[tuple[str, float]]] = {}
        for request in requests:
            placement_id = str(request["placement_id"])
            target = [
                row for row in self.compact(request["request_id"])["endpoints"]
                if row.get("target_cue", True)
            ]
            request_rows.append((request, target))
            for row in target:
                key = (str(row["token_id"]), str(row["endpoint"]))
                by_endpoint.setdefault(key, []).append(
                    (placement_id, float(row["episode_argmax_s"]))
                )
        extremes = endpoint_extremes(
            [(str(request["placement_id"]), rows) for request, rows in request_rows],
            timestamp_step_s=step_s,
        )
        placements = []
        edge_hits = 0
        endpoint_count = 0
        tokens: list[dict[str, str]] = []
        seen_tokens: set[str] = set()
        for ordinal, (request, raw_target) in enumerate(request_rows, 1):
            placement_id = str(request["placement_id"])
            target = []
            for row in raw_target:
                key = (placement_id, str(row["token_id"]), str(row["endpoint"]))
                local_s = float(row["argmax_s"])
                duration = float(request["crop_end_s"]) - float(request["crop_start_s"])
                is_edge = is_crop_edge(local_s, duration, timestamp_step_s=step_s)
                extreme = extremes.get(key, {})
                target.append({
                    **row,
                    "crop_edge": is_edge,
                    "consensus_extreme": bool(extreme),
                    "excluded_from_fit": is_edge or bool(extreme),
                    **extreme,
                })
            placement_edge_hits = 0
            for row in target:
                placement_edge_hits += int(row["crop_edge"])
                edge_hits += int(row["crop_edge"])
                endpoint_count += 1
                token_id = str(row["token_id"])
                if token_id not in seen_tokens:
                    seen_tokens.add(token_id)
                    tokens.append({"token_id": token_id, "text": str(row["token_text"])})
            starts = [float(row["episode_argmax_s"]) for row in target if row["endpoint"] == "start" and not row["excluded_from_fit"]]
            ends = [float(row["episode_argmax_s"]) for row in target if row["endpoint"] == "end" and not row["excluded_from_fit"]]
            crop_start = float(request["crop_start_s"])
            crop_end = float(request["crop_end_s"])
            placements.append({
                "placement_id": placement_id,
                "placement_number": ordinal,
                "crop_start_s": crop_start,
                "crop_end_s": crop_end,
                "reference_local_start_s": float(sample["start_s"]) - crop_start,
                "reference_local_end_s": float(sample["end_s"]) - crop_start,
                "predicted_episode_start_s": min(starts) if starts else None,
                "predicted_episode_end_s": max(ends) if ends else None,
                "crop_edge_hits": placement_edge_hits,
                "extreme_outlier_endpoints": sum(
                    bool(row["consensus_extreme"]) for row in target
                ),
                "excluded_endpoint_count": sum(
                    bool(row["excluded_from_fit"]) for row in target
                ),
                "request_id": str(request["request_id"]),
                "endpoints": target,
            })
        spreads = [max(value for _, value in rows) - min(value for _, value in rows) for rows in by_endpoint.values() if len(rows) > 1]
        excluded = {
            (placement["placement_id"], str(row["token_id"]), str(row["endpoint"]))
            for placement in placements
            for row in placement["endpoints"]
            if row["excluded_from_fit"]
        }
        retained_spreads = []
        for (token_id, endpoint), rows in by_endpoint.items():
            values = [
                value for placement_id, value in rows
                if (placement_id, token_id, endpoint) not in excluded
            ]
            if len(values) > 1:
                retained_spreads.append(max(values) - min(values))
        return {
            "cue_id": cue_id,
            "text": sample.get("text", cue_id),
            "reference_start_s": float(sample["start_s"]),
            "reference_end_s": float(sample["end_s"]),
            "audio_duration_s": float(sample["audio_duration_s"]),
            "timestamp_step_s": step_s,
            "tokens": tokens,
            "placements": placements,
            "diagnostics": {
                "endpoint_count": endpoint_count,
                "crop_edge_hits": edge_hits,
                "extreme_outlier_endpoints": len(extremes),
                "excluded_endpoint_count": sum(
                    placement["excluded_endpoint_count"] for placement in placements
                ),
                "widest_placement_disagreement_s": max(spreads, default=0.0),
                "widest_retained_disagreement_s": max(retained_spreads, default=0.0),
            },
        }

    def endpoint_comparison(
        self, cue_id: str, token_id: str, endpoint: str
    ) -> dict[str, Any]:
        """Return one target endpoint across placements, clipped to valid audio."""

        if endpoint not in {"start", "end"}:
            raise ValueError("endpoint must be start or end")
        sample = self.sample(cue_id)
        step_s = self._timestamp_step_s()
        pending = []
        for request in self.requests_for(cue_id):
            row = next(
                item for item in self.compact(request["request_id"])["endpoints"]
                if str(item["token_id"]) == token_id and item["endpoint"] == endpoint
            )
            duration = float(request["crop_end_s"]) - float(request["crop_start_s"])
            valid_count = min(
                len(self._row_probabilities(request["request_id"], int(row["row"]))),
                math.ceil(duration / step_s),
            )
            values = self._row_probabilities(request["request_id"], int(row["row"]))[:valid_count]
            pending.append((request, row, values))
        extremes = endpoint_extremes(
            [(str(request["placement_id"]), [row]) for request, row, _ in pending],
            timestamp_step_s=step_s,
        )
        series = []
        for request, row, values in pending:
            key = (str(request["placement_id"]), str(token_id), endpoint)
            duration = float(request["crop_end_s"]) - float(request["crop_start_s"])
            is_edge = is_crop_edge(
                float(row["argmax_s"]), duration, timestamp_step_s=step_s
            )
            extreme = extremes.get(key, {})
            series.append({
                "placement_id": request["placement_id"],
                "episode_start_s": float(request["crop_start_s"]),
                "episode_end_s": float(request["crop_end_s"]),
                "argmax_episode_s": float(row["episode_argmax_s"]),
                "probabilities": [float(value) for value in values],
                "strength": strength_metrics(row, timestamp_step_s=step_s),
                "crop_edge": is_edge,
                "consensus_extreme": bool(extreme),
                "excluded_from_fit": is_edge or bool(extreme),
                **extreme,
            })
        return {
            "cue_id": cue_id,
            "token_id": token_id,
            "token_text": str(pending[0][1]["token_text"]),
            "endpoint": endpoint,
            "step_s": step_s,
            "reference_start_s": float(sample["start_s"]),
            "reference_end_s": float(sample["end_s"]),
            "series": series,
        }

    def _row_probabilities(self, request_id: str, row: int) -> np.ndarray:
        index = read_json(self.root / "rows" / f"{request_id}.index.json")
        if row < 0 or row >= int(index["shape"][0]):
            raise IndexError(row)
        matrix = np.memmap(
            self.root / "rows" / f"{request_id}.fp16",
            dtype="<f2",
            mode="r",
            shape=tuple(index["shape"]),
        )
        return probabilities(np.asarray(matrix[row : row + 1], dtype=np.float32))[0]

    def _timestamp_step_s(self) -> float:
        return float(self.manifest.get("selection", {}).get("timestamp_step_ms", 80)) / 1000

    def queue(self, *, state: str = "all", stratum: str = "all") -> list[dict[str, Any]]:
        reviewed = {str(row["cue_id"]) for row in self.judgments()}
        result = []
        for sample in self.samples:
            cue_id = str(sample["cue_id"])
            row = {**sample, "reviewed": cue_id in reviewed}
            if state == "reviewed" and not row["reviewed"]:
                continue
            if state == "pending" and row["reviewed"]:
                continue
            if stratum != "all" and row.get("stratum") != stratum:
                continue
            result.append(row)
        return result

    def save_judgment(self, cue_id: str, value: dict[str, Any]) -> dict[str, Any]:
        self.sample(cue_id)
        allowed = {
            "timing_stability": {"one_clear_timing", "competing_timings", "no_stable_timing", "cannot_assess"},
            "crop_edge_attraction": {"present", "absent", "uncertain"},
            "start_end_plausibility": {"plausible", "implausible", "mixed", "uncertain"},
            "full_rows_added_distinction": {"yes", "no", "uncertain"},
        }
        for field, choices in allowed.items():
            if value.get(field) not in choices:
                raise ValueError(f"invalid {field}")
        placements = {row["placement_id"] for row in self.requests_for(cue_id)}
        preferred = value.get("preferred_placement") or None
        if preferred not in placements | {None}:
            raise ValueError("preferred placement is not registered")
        history = [row for row in self.judgments() if str(row["cue_id"]) == cue_id]
        record = {
            "schema_version": "human-judgment:v1",
            "cue_id": cue_id,
            "revision": len(history) + 1,
            "supersedes": history[-1]["judgment_id"] if history else None,
            "recorded_at": datetime.now(timezone.utc).isoformat(),
            **value,
        }
        record["judgment_id"] = f"{cue_id}:human:v{record['revision']}:{fingerprint(record)[:10]}"
        append_jsonl(self.judgments_path, record)
        return record
