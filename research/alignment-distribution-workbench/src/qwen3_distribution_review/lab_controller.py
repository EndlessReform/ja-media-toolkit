"""State and background work for the disposable distribution lab."""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from pathlib import Path
from threading import Lock
import time
from typing import Any

from .active_review import ActiveReviewApp
from .cached_cohorts import discover_cached_cohorts, is_current_cached_materialization
from .campaign import run_campaign
from .catalog import PreparedCase, discover_campaigns, discover_prepared_cases
from .demucs_vocals import materialize_vocal_slice
from .io import fingerprint, require_safe_id
from .multi_slice import plan_multi_slice
from .prepared_slice import plan_prepared_slice
from .source_cohorts import (
    discover_diverse_cohorts,
    materialize_cohort,
    merge_configured_cohorts,
)


@dataclass
class Job:
    status: str
    message: str
    campaign: Path | None = None


class LabController:
    """Own one disposable run queue and the active review campaign."""

    def __init__(
        self,
        source_roots: list[Path],
        campaign_root: Path,
        adapter_url: str,
        concurrency: int,
        *,
        repo_root: Path,
        cases_path: Path,
        data_config: Path,
        demucs_base_url: str,
        audio_cache_root: Path | None = None,
        audio_sources: list[PreparedCase] | None = None,
    ) -> None:
        self.source_roots = source_roots
        self.campaign_root = campaign_root.resolve()
        self.adapter_url = adapter_url
        self.concurrency = concurrency
        self.repo_root = repo_root.resolve()
        self.cases_path = cases_path.resolve()
        self.data_config = data_config.resolve()
        self.demucs_base_url = demucs_base_url.rstrip("/")
        self.source_cache = self.campaign_root.parent / "source-cache"
        self.audio_cache = (
            audio_cache_root or self.campaign_root.parent / "audio-cache"
        ).resolve()
        self.active: Path | None = None
        self.jobs: dict[str, Job] = {}
        self._audio_sources = audio_sources
        self._lock = Lock()
        self._worker = ThreadPoolExecutor(
            max_workers=1, thread_name_prefix="distribution-lab"
        )

    def sources(self) -> list[PreparedCase]:
        prepared = [
            item
            for item in discover_prepared_cases(self.source_roots + [self.source_cache])
            if not item.case_name.startswith("anime-audio-")
            and not (
                item.slice_path.is_relative_to(self.source_cache)
                and not is_current_cached_materialization(item.slice_path)
            )
        ]
        if self._audio_sources is None:
            self._audio_sources = discover_cached_cohorts(
                self.cases_path, self.audio_cache
            )
        return discover_diverse_cohorts() + merge_configured_cohorts(
            prepared, self.cases_path, self._audio_sources
        )

    def campaign(self, campaign_id: str) -> Path:
        safe = require_safe_id(campaign_id, "campaign ID")
        path = (self.campaign_root / safe).resolve()
        if path.parent != self.campaign_root or not (path / "manifest.json").is_file():
            raise FileNotFoundError(campaign_id)
        return path

    def start(
        self,
        source_key: str,
        case_name: str,
        sample_count: int,
        *,
        demucs_vocals: bool = False,
    ) -> str:
        source = next(
            (
                item
                for item in self.sources()
                if item.source_key == source_key and item.case_name == case_name
            ),
            None,
        )
        if source is None:
            raise ValueError("the selected real cohort is no longer available")
        if demucs_vocals and source.source_kind != "canonical-diverse-series":
            raise ValueError("Demucs-first alignment is limited to the diverse cohort")
        launch_id = "launch-" + fingerprint({
            "source": source_key,
            "case": case_name,
            "demucs_vocals": demucs_vocals,
            "time": time.time_ns(),
        })[:16]
        with self._lock:
            self.jobs[launch_id] = Job(
                "preparing", "Pulling and pinning the selected real cohort"
            )
        self._worker.submit(
            self._prepare_and_process,
            launch_id,
            source,
            sample_count,
            demucs_vocals,
        )
        return launch_id

    def resume(self, campaign_id: str) -> None:
        campaign = self.campaign(campaign_id)
        with self._lock:
            self.active = campaign
            current = self.jobs.get(campaign_id)
            if current and current.status in {"queued", "capturing", "rendering"}:
                return
            self.jobs[campaign_id] = Job(
                "queued", "Waiting for the capture worker", campaign
            )
        self._worker.submit(self._process, campaign_id, campaign)

    def activate(self, campaign_id: str) -> None:
        with self._lock:
            self.active = self.campaign(campaign_id)

    def status(self, campaign_id: str) -> dict[str, Any]:
        job = self.jobs.get(campaign_id)
        if job is not None and job.campaign is None:
            return {
                "status": job.status,
                "message": job.message,
                "captured": 0,
                "planned": 0,
                "rendered": 0,
                "review_url": None,
            }
        campaign = job.campaign if job and job.campaign else self.campaign(campaign_id)
        summary = next(
            item for item in discover_campaigns(self.campaign_root) if item.root == campaign
        )
        if job is None and summary.captured_count == summary.request_count:
            job = Job("ready", "Review material is ready", campaign)
        job = job or Job("idle", "Ready to resume or review", campaign)
        return {
            "status": job.status,
            "message": job.message,
            "captured": summary.captured_count,
            "planned": summary.request_count,
            "rendered": summary.rendered_count,
            "review_url": "/review/" if job.status == "ready" else None,
        }

    def _prepare_and_process(
        self,
        launch_id: str,
        source: PreparedCase,
        sample_count: int,
        demucs_vocals: bool,
    ) -> None:
        try:
            slice_path = source.slice_path
            if source.source_kind in {
                "forced-aligner-cache",
                "canonical-diverse-series",
            }:
                slice_path = materialize_cohort(
                    source,
                    cases_path=self.cases_path,
                    output_root=self.source_cache,
                    audio_cache=self.audio_cache,
                    data_config=self.data_config,
                )
            if demucs_vocals:
                self.jobs[launch_id].message = (
                    "Separating and pinning episode vocals with Demucs"
                )
                slice_path = materialize_vocal_slice(
                    slice_path,
                    self.source_cache,
                    base_url=self.demucs_base_url,
                )
            if source.source_kind == "canonical-diverse-series":
                result = plan_multi_slice(
                    slice_path,
                    self.campaign_root,
                    sample_count=sample_count,
                    placements=5,
                    window_s=60,
                )
            else:
                result = plan_prepared_slice(
                    slice_path,
                    self.campaign_root,
                    case_name=source.case_name,
                    source_indexes=list(source.priority_source_indexes),
                    sample_count=sample_count,
                    placements=5,
                    window_s=60,
                )
            campaign = Path(str(result["campaign_dir"])).resolve()
            with self._lock:
                self.active = campaign
                self.jobs[launch_id].campaign = campaign
            self._process(launch_id, campaign)
        except Exception as exc:
            self.jobs[launch_id] = Job("failed", str(exc))

    def _process(self, campaign_id: str, campaign: Path) -> None:
        try:
            self.jobs[campaign_id] = Job(
                "capturing", "Capturing distributions from the aligner", campaign
            )
            result = run_campaign(
                campaign,
                adapter_url=self.adapter_url,
                concurrency=self.concurrency,
            )
            if result["failed_now"]:
                self.jobs[campaign_id] = Job(
                    "failed",
                    f"{result['failed_now']} requests failed; retry is safe",
                    campaign,
                )
            else:
                self.jobs[campaign_id] = Job(
                    "ready",
                    f"Review material is ready · capture concurrency {result['concurrency']}",
                    campaign,
                )
        except Exception as exc:
            self.jobs[campaign_id] = Job("failed", str(exc), campaign)


__all__ = ["ActiveReviewApp", "LabController"]
