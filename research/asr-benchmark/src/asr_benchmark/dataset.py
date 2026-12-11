"""Export Gold v1 segments from DEV DuckLake + S3 and slice Bronze audio once per episode."""

from __future__ import annotations

from collections import defaultdict
from dataclasses import asdict, dataclass
import json
from pathlib import Path
import random
import subprocess
import tempfile
from typing import Any

import boto3
from botocore.config import Config

from ja_media_data.lakehouse import CatalogConfig, connect_catalog
from ja_media_data.products.canonical_aligned_subtitles.models import (
    GOLD_SUBTITLES_RECIPE_VERSION,
    GoldCue,
)
from ja_media_data.products.canonical_aligned_subtitles.segments import build_asr_segments
from ja_media_data.settings import get_settings

from asr_benchmark.splicer import build_stitched_super_segments, render_stitched_clip


@dataclass(frozen=True)
class BenchmarkSegmentRecord:
    """One materialized audio clip + reference transcript row in manifest.jsonl."""

    segment_id: str
    canonical_id: str
    series_id: str
    episode: str
    split: str
    source_ext: str
    start_s: float
    end_s: float
    duration_s: float
    cue_count: int
    ref_text: str
    clip_relpath: str
    audio_format: str


def _make_s3_client(
    *,
    endpoint_url: str,
    access_key_id: str | None,
    secret_access_key: str | None,
    region: str | None = None,
) -> Any:
    url = endpoint_url if endpoint_url.startswith(("http://", "https://")) else f"http://{endpoint_url}"
    return boto3.client(
        "s3",
        endpoint_url=url,
        aws_access_key_id=access_key_id,
        aws_secret_access_key=secret_access_key,
        region_name=region or "garage",
        config=Config(
            s3={"addressing_style": "path"},
            response_checksum_validation="when_required",
        ),
    )


def _select_stratified_episodes(
    episodes: list[dict[str, Any]],
    limit_episodes: int | None,
    *,
    seed: int = 42,
) -> list[dict[str, Any]]:
    """Round-robin across series so small smoke slices cover every series in the split."""

    if limit_episodes is None or limit_episodes >= len(episodes):
        return episodes
    rng = random.Random(seed)
    by_series: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for ep in episodes:
        by_series[str(ep["series_id"])].append(ep)
    for items in by_series.values():
        rng.shuffle(items)
    series_order = sorted(by_series.keys())
    picked: list[dict[str, Any]] = []
    while len(picked) < limit_episodes and series_order:
        next_order = []
        for sid in series_order:
            if by_series[sid] and len(picked) < limit_episodes:
                picked.append(by_series[sid].pop())
            if by_series[sid]:
                next_order.append(sid)
        series_order = next_order
    return picked


def _slice_clip(
    raw_audio_path: Path,
    clip_path: Path,
    *,
    start_s: float,
    end_s: float,
    audio_format: str,
) -> None:
    clip_path.parent.mkdir(parents=True, exist_ok=True)
    duration = max(0.05, end_s - start_s)
    codec_args = ["-c:a", "pcm_s16le"] if audio_format == "wav" else ["-c:a", "flac"]
    subprocess.run(
        [
            "ffmpeg",
            "-y",
            "-v",
            "error",
            "-ss",
            f"{start_s:.3f}",
            "-t",
            f"{duration:.3f}",
            "-i",
            str(raw_audio_path),
            "-ac",
            "1",
            "-ar",
            "16000",
            *codec_args,
            str(clip_path),
        ],
        check=True,
    )


def export_gold_slice(
    out_dir: Path,
    *,
    split: str = "val",
    limit_episodes: int | None = None,
    max_segment_s: float = 28.0,
    max_gap_s: float = 2.0,
    pad_s: float = 0.15,
    splice_silence_s: float | None = None,
    audio_format: str = "wav",
    gold_recipe_version: str = GOLD_SUBTITLES_RECIPE_VERSION,
) -> Path:
    """Materialize Gold v1 segments + 16 kHz mono audio clips under ``out_dir``."""

    if audio_format not in {"wav", "flac"}:
        raise ValueError(f"Unsupported audio_format: {audio_format}")

    out_dir.mkdir(parents=True, exist_ok=True)
    clips_root = out_dir / "clips"
    manifest_path = out_dir / "manifest.jsonl"

    catalog_cfg = CatalogConfig.from_settings()
    bronze_cfg = get_settings().bronze
    gold_s3 = _make_s3_client(
        endpoint_url=str(catalog_cfg.s3_endpoint_url),
        access_key_id=catalog_cfg.s3_key_id,
        secret_access_key=catalog_cfg.s3_secret,
        region=catalog_cfg.s3_region,
    )
    bronze_s3 = _make_s3_client(
        endpoint_url=str(bronze_cfg.endpoint_url),
        access_key_id=bronze_cfg.access_key_id,
        secret_access_key=bronze_cfg.secret_access_key,
    )

    with connect_catalog(catalog_cfg, initialize_catalog=False) as con:
        rows = con.execute(
            """
            SELECT canonical_id, series_id, episode, split, source_ext,
                   audio_object_bucket, audio_object_key, audio_duration_s,
                   manifest_object_bucket, manifest_object_key
            FROM canonical_aligned_subtitles
            WHERE gold_recipe_version = ?
              AND split = ?
            ORDER BY series_id, canonical_id
            """,
            [gold_recipe_version, split],
        ).fetchall()

    cols = (
        "canonical_id", "series_id", "episode", "split", "source_ext",
        "audio_object_bucket", "audio_object_key", "audio_duration_s",
        "manifest_object_bucket", "manifest_object_key",
    )
    episodes = _select_stratified_episodes(
        [dict(zip(cols, row, strict=True)) for row in rows],
        limit_episodes=limit_episodes,
    )

    records: list[BenchmarkSegmentRecord] = []
    with tempfile.TemporaryDirectory(prefix="asr_bench_bronze_") as tmpdir:
        tmp = Path(tmpdir)
        for idx, ep in enumerate(episodes, start=1):
            cid = str(ep["canonical_id"])
            obj = gold_s3.get_object(
                Bucket=str(ep["manifest_object_bucket"]),
                Key=str(ep["manifest_object_key"]),
            )
            manifest_json = json.loads(obj["Body"].read().decode("utf-8"))
            cues = [
                GoldCue(
                    cue_index=int(c["cue_index"]),
                    source_index=int(c["source_index"]),
                    start_s=float(c["start_s"]),
                    end_s=float(c["end_s"]),
                    duration_s=float(c["duration_s"]),
                    text=str(c["text"]),
                    display_text=str(c.get("display_text", c["text"])),
                    local_residual_s=float(c["local_residual_s"]),
                    chars_per_s=float(c.get("chars_per_s", 0.0)),
                    flags=tuple(c.get("flags", ())),
                    is_series_repeat=bool(c.get("is_series_repeat", False)),
                    benchmark_eligible=bool(c.get("benchmark_eligible", False)),
                )
                for c in manifest_json["cues"]
            ]
            if splice_silence_s is not None:
                stitched = build_stitched_super_segments(
                    cues,
                    max_segment_s=max_segment_s,
                    inner_max_gap_s=max_gap_s,
                    pad_s=pad_s,
                    splice_silence_s=splice_silence_s,
                    audio_duration_s=ep["audio_duration_s"],
                )
                if not stitched:
                    continue
                ep_clip_dir = clips_root / cid
                needed_st = [
                    ss for ss in stitched
                    if not (ep_clip_dir / f"seg_{ss.segment_index:04d}.{audio_format}").is_file()
                ]
                if needed_st:
                    raw_ext = Path(str(ep["audio_object_key"])).suffix or ".bin"
                    raw_path = tmp / f"{cid}{raw_ext}"
                    bronze_s3.download_file(str(ep["audio_object_bucket"]), str(ep["audio_object_key"]), str(raw_path))
                    try:
                        for ss in needed_st:
                            render_stitched_clip(
                                raw_path,
                                ep_clip_dir / f"seg_{ss.segment_index:04d}.{audio_format}",
                                super_seg=ss,
                                splice_silence_s=splice_silence_s,
                                audio_format=audio_format,
                            )
                    finally:
                        raw_path.unlink(missing_ok=True)
                for ss in stitched:
                    records.append(
                        BenchmarkSegmentRecord(
                            segment_id=f"{cid}:seg_{ss.segment_index:04d}",
                            canonical_id=cid,
                            series_id=str(ep["series_id"]),
                            episode=str(ep["episode"]),
                            split=str(ep["split"]),
                            source_ext=str(ep["source_ext"]),
                            start_s=ss.spans[0].start_s,
                            end_s=ss.spans[-1].end_s,
                            duration_s=ss.duration_s,
                            cue_count=ss.cue_count,
                            ref_text=ss.text,
                            clip_relpath=f"clips/{cid}/seg_{ss.segment_index:04d}.{audio_format}",
                            audio_format=audio_format,
                        )
                    )
                print(
                    f"  [{idx:3d}/{len(episodes)}] {cid} ({ep['series_id']}, .{ep['source_ext']}): "
                    f"{len(stitched)} stitched segments ({sum(s.duration_s for s in stitched)/60:.1f} min)",
                    flush=True,
                )
                continue

            segments = build_asr_segments(
                cues,
                max_segment_s=max_segment_s,
                max_gap_s=max_gap_s,
                pad_s=pad_s,
                audio_duration_s=ep["audio_duration_s"],
            )
            if not segments:
                continue

            ep_clip_dir = clips_root / cid
            needed = [
                seg
                for seg in segments
                if not (ep_clip_dir / f"seg_{seg.segment_index:04d}.{audio_format}").is_file()
            ]
            if needed:
                raw_ext = Path(str(ep["audio_object_key"])).suffix or ".bin"
                raw_path = tmp / f"{cid}{raw_ext}"
                bronze_s3.download_file(
                    str(ep["audio_object_bucket"]),
                    str(ep["audio_object_key"]),
                    str(raw_path),
                )
                try:
                    for seg in needed:
                        clip_path = ep_clip_dir / f"seg_{seg.segment_index:04d}.{audio_format}"
                        _slice_clip(
                            raw_path,
                            clip_path,
                            start_s=seg.start_s,
                            end_s=seg.end_s,
                            audio_format=audio_format,
                        )
                finally:
                    raw_path.unlink(missing_ok=True)

            for seg in segments:
                rel = f"clips/{cid}/seg_{seg.segment_index:04d}.{audio_format}"
                records.append(
                    BenchmarkSegmentRecord(
                        segment_id=f"{cid}:seg_{seg.segment_index:04d}",
                        canonical_id=cid,
                        series_id=str(ep["series_id"]),
                        episode=str(ep["episode"]),
                        split=str(ep["split"]),
                        source_ext=str(ep["source_ext"]),
                        start_s=seg.start_s,
                        end_s=seg.end_s,
                        duration_s=seg.duration_s,
                        cue_count=len(seg.cue_indices),
                        ref_text=seg.text,
                        clip_relpath=rel,
                        audio_format=audio_format,
                    )
                )
            print(
                f"  [{idx:3d}/{len(episodes)}] {cid} ({ep['series_id']}, .{ep['source_ext']}): "
                f"{len(segments)} segments ({sum(s.duration_s for s in segments)/60:.1f} min)",
                flush=True,
            )

    with manifest_path.open("w", encoding="utf-8") as fh:
        for rec in records:
            fh.write(json.dumps(asdict(rec), ensure_ascii=False) + "\n")

    total_h = sum(r.duration_s for r in records) / 3600.0
    print(
        f"Exported {len(records):,} segments across {len(episodes)} episodes "
        f"({total_h:.2f} padded audio hours) -> {manifest_path}",
        flush=True,
    )
    return manifest_path
