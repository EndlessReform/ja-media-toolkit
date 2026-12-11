"""Series-level OP/ED structural segment compiler backed by ``ja_media_media.oped``."""

from __future__ import annotations

from collections.abc import Callable, Sequence
from concurrent.futures import ThreadPoolExecutor, as_completed
import os
from pathlib import Path
import subprocess
import tempfile
from typing import Any

import boto3
from botocore.config import Config

from ja_media_media.oped import (
    EpisodeFingerprintInput,
    OpedConfig,
    detect_recurring_segments,
    extract_chromaprint_window,
)

from ja_media_data.products.episode_structural_segments.models import (
    STRUCTURAL_SEGMENTS_RECIPE_VERSION,
    SeriesEpisodeAudio,
    StructuralSegmentRow,
    compute_series_fingerprint,
)
from ja_media_data.settings import BronzeSettings

AudioDownloader = Callable[[SeriesEpisodeAudio, Path], None]


def probe_audio_duration_s(audio_path: Path, *, ffprobe_bin: str = "ffprobe") -> float:
    """Return audio duration in seconds via ``ffprobe``."""
    proc = subprocess.run(
        [
            ffprobe_bin,
            "-v",
            "error",
            "-show_entries",
            "format=duration",
            "-of",
            "default=noprint_wrappers=1:nokey=1",
            str(audio_path),
        ],
        capture_output=True,
        text=True,
        check=True,
    )
    return float(proc.stdout.strip())


def make_bronze_downloader(bronze_cfg: BronzeSettings) -> AudioDownloader:
    """Build a thread-safe S3 downloader for Bronze episode audio objects."""
    url = (
        bronze_cfg.endpoint_url
        if bronze_cfg.endpoint_url.startswith(("http://", "https://"))
        else f"http://{bronze_cfg.endpoint_url}"
    )

    def _download(ep: SeriesEpisodeAudio, dest: Path) -> None:
        client: Any = boto3.client(
            "s3",
            endpoint_url=url,
            aws_access_key_id=bronze_cfg.access_key_id,
            aws_secret_access_key=bronze_cfg.secret_access_key,
            region_name="garage",
            config=Config(
                s3={"addressing_style": bronze_cfg.addressing_style},
                response_checksum_validation="when_required",
            ),
        )
        client.download_file(ep.audio_object_bucket, ep.audio_object_key, str(dest))

    return _download


def compile_series_structural_segments(
    episodes: Sequence[SeriesEpisodeAudio],
    *,
    downloader: AudioDownloader,
    config: OpedConfig = OpedConfig(),
    recipe_version: str = STRUCTURAL_SEGMENTS_RECIPE_VERSION,
    max_workers: int | None = None,
    fpcalc_bin: str = "fpcalc",
    ffmpeg_bin: str = "ffmpeg",
    ffprobe_bin: str = "ffprobe",
) -> tuple[StructuralSegmentRow, ...]:
    """Extract OP/ED Chromaprint windows in parallel and cluster recurring spans for one series."""
    if len(episodes) < 2:
        return ()

    workers = max(1, max_workers or (os.cpu_count() or 4))
    series_fp = compute_series_fingerprint(episodes)
    ep_by_id = {ep.canonical_id: ep for ep in episodes}

    def _extract_one(
        ep: SeriesEpisodeAudio, tmp_dir: Path
    ) -> tuple[str, float, EpisodeFingerprintInput, EpisodeFingerprintInput]:
        ext = Path(ep.audio_object_key).suffix or ".audio"
        local_audio = tmp_dir / f"{ep.canonical_id}{ext}"
        try:
            downloader(ep, local_audio)
            dur_s = probe_audio_duration_s(local_audio, ffprobe_bin=ffprobe_bin)
            op_len = min(config.op_window_s, dur_s * 0.45)
            op_fp = extract_chromaprint_window(
                local_audio,
                start_s=0.0,
                duration_s=op_len,
                fpcalc_bin=fpcalc_bin,
                ffmpeg_bin=ffmpeg_bin,
            )
            ed_start = max(0.0, dur_s - config.ed_window_s)
            ed_fp = extract_chromaprint_window(
                local_audio,
                start_s=ed_start,
                duration_s=max(1.0, dur_s - ed_start),
                fpcalc_bin=fpcalc_bin,
                ffmpeg_bin=ffmpeg_bin,
            )
            return (
                ep.canonical_id,
                dur_s,
                EpisodeFingerprintInput(ep.canonical_id, ep.episode, 0.0, op_fp),
                EpisodeFingerprintInput(ep.canonical_id, ep.episode, ed_start, ed_fp),
            )
        finally:
            local_audio.unlink(missing_ok=True)

    durations: dict[str, float] = {}
    op_inputs: list[EpisodeFingerprintInput] = []
    ed_inputs: list[EpisodeFingerprintInput] = []

    with tempfile.TemporaryDirectory(prefix="ja_media_oped_") as tmp_str:
        tmp_dir = Path(tmp_str)
        with ThreadPoolExecutor(max_workers=min(workers, len(episodes))) as pool:
            futs = [pool.submit(_extract_one, ep, tmp_dir) for ep in episodes]
            for fut in as_completed(futs):
                cid, dur_s, op_in, ed_in = fut.result()
                durations[cid] = dur_s
                op_inputs.append(op_in)
                ed_inputs.append(ed_in)

    op_detected = detect_recurring_segments(op_inputs, kind="op", config=config)
    ed_detected = detect_recurring_segments(ed_inputs, kind="ed", config=config)

    rows: list[StructuralSegmentRow] = []
    for detected in (op_detected, ed_detected):
        for cid, seg in sorted(detected.items()):
            ep = ep_by_id[cid]
            rows.append(
                StructuralSegmentRow(
                    canonical_id=cid,
                    namespace=ep.namespace,
                    series_id=ep.series_id,
                    episode=ep.episode,
                    audio_capture_id=ep.audio_capture_id,
                    kind=seg.kind,
                    cluster_label=seg.cluster_label,
                    start_s=seg.start_s,
                    end_s=seg.end_s,
                    duration_s=seg.duration_s,
                    audio_duration_s=round(durations[cid], 2),
                    mean_sim=seg.mean_sim,
                    peer_count=seg.peer_count,
                    series_input_fingerprint=series_fp,
                    recipe_version=recipe_version,
                )
            )
    rows.sort(key=lambda r: (r.series_id, r.canonical_id, r.kind))
    return tuple(rows)
