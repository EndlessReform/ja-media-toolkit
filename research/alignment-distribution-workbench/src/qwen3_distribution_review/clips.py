"""Registered browser clips with small recoverable LRU caches."""

from __future__ import annotations

from collections import OrderedDict
import hashlib
import math
from pathlib import Path
import subprocess
import tempfile
from typing import Any

from .io import read_json


class ClipCache:
    """Materialize only cue/candidate intervals declared by a campaign."""

    def __init__(
        self,
        campaign: Path,
        *,
        max_items: int = 200,
        max_bytes: int = 512 * 1024 * 1024,
        source_items: int = 2,
    ) -> None:
        self.campaign = campaign
        self.root = campaign / "clips"
        self.max_items = max_items
        self.max_bytes = max_bytes
        self.source_items = source_items
        self._sources: OrderedDict[str, Path] = OrderedDict()

    def materialize(
        self,
        *,
        sample: dict[str, Any],
        requests: list[dict[str, Any]],
        candidate_id: str,
    ) -> Path:
        source = self._registered_source(sample)
        start_s, end_s = self._registered_interval(sample, requests, candidate_id)
        return self._transcode(
            source, str(sample["audio_id"]), start_s, end_s, padding_s=1.5
        )

    def materialize_token(
        self,
        *,
        sample: dict[str, Any],
        requests: list[dict[str, Any]],
        candidate_id: str,
        token_id: str,
    ) -> Path:
        """Materialize exactly one registered predicted token interval."""

        source = self._registered_source(sample)
        start_s, end_s = self._registered_token_interval(
            requests, candidate_id, token_id
        )
        return self._transcode(
            source,
            str(sample["audio_id"]),
            start_s,
            end_s,
            padding_s=0,
            minimum_duration_s=.08,
        )

    def materialize_source_window(
        self, *, sample: dict[str, Any], start_s: float
    ) -> Path:
        """Materialize a movable, fixed-duration copy of the source cue span."""

        duration_s = float(sample["end_s"]) - float(sample["start_s"])
        audio_duration_s = float(sample["audio_duration_s"])
        if not math.isfinite(start_s) or duration_s <= 0 or duration_s > 30:
            raise ValueError("source audition window is invalid")
        latest_start = max(0.0, audio_duration_s - duration_s)
        if start_s < 0 or start_s > latest_start:
            raise ValueError("source audition window is outside the episode")
        source = self._registered_source(sample)
        return self._transcode(
            source,
            str(sample["audio_id"]),
            start_s,
            start_s + duration_s,
            padding_s=0,
        )

    def _transcode(
        self,
        source: Path,
        audio_id: str,
        start_s: float,
        end_s: float,
        *,
        padding_s: float,
        minimum_duration_s: float = 0,
    ) -> Path:
        start_s = max(0, start_s - padding_s)
        end_s = max(end_s + padding_s, start_s + minimum_duration_s)
        key = hashlib.sha256(
            f"{audio_id}:{start_s:.3f}:{end_s:.3f}:mono:mp3:q4".encode()
        ).hexdigest()
        output = self.root / f"{key}.mp3"
        if output.exists():
            output.touch()
            return output
        self.root.mkdir(parents=True, exist_ok=True)
        with tempfile.NamedTemporaryFile(suffix=".mp3", dir=self.root, delete=False) as stream:
            temporary = Path(stream.name)
        try:
            result = subprocess.run(
                [
                    "ffmpeg", "-nostdin", "-hide_banner", "-loglevel", "error",
                    "-ss", f"{start_s:.3f}", "-to", f"{end_s:.3f}", "-i", str(source),
                    "-vn", "-ac", "1", "-codec:a", "libmp3lame", "-q:a", "4", "-y", str(temporary),
                ],
                check=False,
                capture_output=True,
                text=True,
            )
            if result.returncode:
                raise RuntimeError("registered clip transcoding failed")
            temporary.replace(output)
        finally:
            temporary.unlink(missing_ok=True)
        self._evict()
        return output

    def _registered_token_interval(
        self,
        requests: list[dict[str, Any]],
        candidate_id: str,
        token_id: str,
    ) -> tuple[float, float]:
        request = next(
            (row for row in requests if row["placement_id"] == candidate_id), None
        )
        if request is None:
            raise KeyError(candidate_id)
        compact = read_json(self.campaign / "compact" / f"{request['request_id']}.json")
        rows = [
            row for row in compact["endpoints"]
            if str(row["token_id"]) == token_id and row.get("target_cue", True)
        ]
        starts = [float(row["episode_argmax_s"]) for row in rows if row["endpoint"] == "start"]
        ends = [float(row["episode_argmax_s"]) for row in rows if row["endpoint"] == "end"]
        if not starts or not ends:
            raise KeyError(token_id)
        boundaries = [min(starts), max(ends)]
        return min(boundaries), max(boundaries)

    def _registered_source(self, sample: dict[str, Any]) -> Path:
        raw = sample.get("source_path")
        if not raw:
            raise FileNotFoundError("sample has no registered source path")
        source = Path(str(raw)).resolve()
        if not source.is_file():
            raise FileNotFoundError("registered source is unavailable")
        audio_id = str(sample["audio_id"])
        self._sources[audio_id] = source
        self._sources.move_to_end(audio_id)
        while len(self._sources) > self.source_items:
            self._sources.popitem(last=False)
        return source

    def _registered_interval(
        self,
        sample: dict[str, Any],
        requests: list[dict[str, Any]],
        candidate_id: str,
    ) -> tuple[float, float]:
        if candidate_id == "source":
            return float(sample["start_s"]), float(sample["end_s"])
        request = next(
            (row for row in requests if row["placement_id"] == candidate_id), None
        )
        if request is None:
            raise KeyError(candidate_id)
        compact = read_json(self.campaign / "compact" / f"{request['request_id']}.json")
        endpoints = compact["endpoints"]
        starts = [row["episode_argmax_s"] for row in endpoints if row["endpoint"] == "start"]
        ends = [row["episode_argmax_s"] for row in endpoints if row["endpoint"] == "end"]
        if not starts or not ends:
            raise RuntimeError("candidate has no registered interval")
        return min(starts), max(ends)

    def _evict(self) -> None:
        files = sorted(self.root.glob("*.mp3"), key=lambda path: path.stat().st_mtime)
        total = sum(path.stat().st_size for path in files)
        while files and (len(files) > self.max_items or total > self.max_bytes):
            victim = files.pop(0)
            total -= victim.stat().st_size
            victim.unlink()
