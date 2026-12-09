"""Input-pinned sample planning and resumable adapter capture."""

from __future__ import annotations

from collections import defaultdict, deque
from concurrent.futures import ThreadPoolExecutor
import json
from pathlib import Path
import random
from typing import Any

import httpx

from .campaign_plan import write_campaign_plan
from .io import read_json, read_jsonl
from .remote_capture import (
    capture_stateless_request,
    supports_stateless_distributions,
)
from .resources import available_memory


def plan_campaign(
    input_path: Path,
    output_root: Path,
    *,
    sample_count: int = 120,
    placements: int = 5,
    window_s: float = 60,
    seed: int = 20260829,
    max_disk_bytes: int | None = None,
    max_working_bytes: int | None = None,
) -> dict[str, Any]:
    """Pin a balanced review cohort and report exact raw fp16 storage."""

    source = _load_source(input_path)
    selected, boundaries = _select(source, count=sample_count, seed=seed)
    settings = {
        "sample_count": sample_count,
        "placements": placements,
        "window_s": window_s,
        "seed": seed,
        "timestamp_classes": 5000,
        "timestamp_step_ms": 80,
    }
    return write_campaign_plan(
        selected,
        output_root,
        settings=settings,
        selection_details={"quantile_boundaries": boundaries},
        max_disk_bytes=max_disk_bytes,
        max_working_bytes=max_working_bytes,
    )


def run_campaign(
    campaign: Path, *, adapter_url: str, concurrency: int = 32
) -> dict[str, int]:
    """Resume planned requests through the explicit capture route."""

    manifest = read_json(campaign / "manifest.json")
    if manifest.get("status") != "ready-experimental":
        raise RuntimeError(
            "campaign is blocked by resource limits: "
            + "; ".join(manifest.get("resource_diagnostics", []))
        )
    requests = read_jsonl(campaign / "requests.jsonl")
    pending = [
        request
        for request in requests
        if not (campaign / "rows" / f"{request['request_id']}.index.json").exists()
    ]
    completed = 0
    failed = 0
    safe_concurrency = _capture_concurrency(
        manifest, concurrency, available_bytes=available_memory()["available_bytes"]
    )
    limits = httpx.Limits(max_connections=safe_concurrency)
    with httpx.Client(timeout=360, limits=limits, trust_env=False) as client:
        for audio in manifest.get("audio_sources", []):
            response = client.post(f"{adapter_url.rstrip('/')}/audio/cache", json=audio)
            response.raise_for_status()
            if response.json().get("audio_id") != audio["sha256"]:
                raise RuntimeError("adapter cached audio under an unexpected identity")

        stateless = supports_stateless_distributions(client, adapter_url)

        def capture(request: dict[str, Any]) -> tuple[str, int, str]:
            if stateless:
                return capture_stateless_request(
                    client=client,
                    adapter_url=adapter_url,
                    campaign=campaign,
                    campaign_id=str(manifest["campaign_id"]),
                    request=request,
                )
            response = client.post(
                f"{adapter_url.rstrip('/')}/experimental/distributions/capture",
                json={"campaign_id": manifest["campaign_id"], **request},
            )
            return request["request_id"], response.status_code, response.text

        with ThreadPoolExecutor(max_workers=safe_concurrency) as pool:
            results = list(pool.map(capture, pending))
        for request_id, status_code, response_text in results:
            if status_code == 200:
                completed += 1
            else:
                failed += 1
                print(f"{request_id}: HTTP {status_code}: {response_text}")
    return {
        "planned": len(requests), "completed_now": completed,
        "failed_now": failed, "concurrency": safe_concurrency,
    }


def _capture_concurrency(
    manifest: dict[str, Any], requested: int, *, available_bytes: int
) -> int:
    """Use as much requested parallelism as fits the aggregate RAM ceiling."""

    working_limit = min(
        int(manifest["capture_limits"]["max_working_bytes"]),
        int(available_bytes * 0.5),
        32_000_000_000,
    )
    per_request = max(1, int(manifest["largest_request_working_bytes"]))
    if per_request > working_limit:
        raise RuntimeError("current available RAM is below the campaign's largest request")
    return max(1, min(requested, working_limit // per_request))


def _load_source(path: Path) -> list[dict[str, Any]]:
    if path.suffix == ".jsonl":
        rows = read_jsonl(path)
    else:
        value = json.loads(path.read_text(encoding="utf-8"))
        if isinstance(value, list):
            rows = value
        elif isinstance(value, dict):
            rows = next(
                (value[key] for key in ("cues", "records", "items") if key in value),
                [],
            )
        else:
            rows = []
    if not isinstance(rows, list) or not rows:
        raise ValueError("input must contain a non-empty cues/records/items list")
    required = {"cue_id", "audio_id", "audio_duration_s", "start_s", "end_s", "tokens"}
    for index, row in enumerate(rows):
        missing = required - set(row) if isinstance(row, dict) else required
        if not isinstance(row, dict) or missing:
            raise ValueError(f"input row {index} is missing {sorted(missing)}")
    return rows


def _select(
    rows: list[dict[str, Any]], *, count: int, seed: int
) -> tuple[list[dict[str, Any]], dict[str, float]]:
    entropy_values = sorted(float(row.get("normalized_entropy", 0)) for row in rows)
    agreement_values = sorted(float(row.get("agreement", 1)) for row in rows)
    entropy_cut = entropy_values[len(entropy_values) // 2]
    agreement_cut = agreement_values[len(agreement_values) // 2]
    rng = random.Random(seed)
    groups: dict[tuple[str, str], list[dict[str, Any]]] = defaultdict(list)
    forced: list[dict[str, Any]] = []
    for row in rows:
        item = dict(row)
        entropy = float(item.get("normalized_entropy", 0))
        agreement = float(item.get("agreement", 1))
        item["stratum"] = (
            ("high" if entropy >= entropy_cut else "low")
            + "-entropy/"
            + ("high" if agreement >= agreement_cut else "low")
            + "-agreement"
        )
        if item.get("review_priority") in {"control", "crop-position-target"}:
            forced.append(item)
        else:
            groups[(item["stratum"], str(item.get("series", "unknown")))].append(item)
    for group in groups.values():
        rng.shuffle(group)
    chosen = list({str(item["cue_id"]): item for item in forced}.values())[:count]
    queues = deque(deque(group) for _, group in sorted(groups.items()) if group)
    while queues and len(chosen) < min(count, len(rows)):
        queue = queues.popleft()
        candidate = queue.popleft()
        if all(item["cue_id"] != candidate["cue_id"] for item in chosen):
            chosen.append(candidate)
        if queue:
            queues.append(queue)
    return chosen, {"entropy_median": entropy_cut, "agreement_median": agreement_cut}
