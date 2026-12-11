"""Portable PNG plots generated from captured matrices and compact rows."""

from __future__ import annotations

from pathlib import Path
import math
import shutil
import time
from typing import Any

import numpy as np
from PIL import Image, ImageDraw, ImageFont

from .distributions import probabilities
from .io import read_json


INK = "#102f44"
BLUE = "#006699"
PALE = "#eef3f7"
ORANGE = "#f3a43b"


def render_campaign(campaign: Path) -> dict[str, float | int]:
    """Render the portable plot set explicitly requested for packet export."""

    manifest = read_json(campaign / "manifest.json")
    max_campaign_bytes = int(manifest["capture_limits"]["max_campaign_bytes"])
    reserve_bytes = int(manifest["capture_limits"]["disk_reserve_bytes"])
    written_bytes = sum(
        path.stat().st_size for path in campaign.rglob("*") if path.is_file()
    )
    indexes = sorted((campaign / "rows").glob("*.index.json"))
    latencies: list[float] = []
    rendered = 0
    for index_path in indexes:
        started = time.perf_counter()
        index = read_json(index_path)
        request_id = index_path.name.removesuffix(".index.json")
        raw_path = campaign / "rows" / f"{request_id}.fp16"
        matrix = np.memmap(raw_path, dtype="<f2", mode="r", shape=tuple(index["shape"]))
        compact = read_json(campaign / "compact" / f"{request_id}.json")
        cue_id = index["rows"][0]["cue_id"]
        placement_id = index["rows"][0]["placement_id"]
        output = campaign / "plots" / cue_id / f"{placement_id}.png"
        full_output = output.with_name(f"{placement_id}.full.png")
        if output.exists() and full_output.exists():
            rendered += 1
            continue
        prior_bytes = sum(
            path.stat().st_size
            for path in (output, full_output)
            if path.exists()
        )
        free = shutil.disk_usage(campaign).free
        render_headroom = 32 * 1024 * 1024
        if (
            written_bytes - prior_bytes + render_headroom > max_campaign_bytes
            or free - render_headroom < reserve_bytes
        ):
            raise RuntimeError("plot rendering would cross the campaign disk ceiling")
        render_triangle(matrix, compact["endpoints"], output)
        render_triangle(
            matrix,
            compact["endpoints"],
            full_output,
            full_prompt=True,
        )
        written_bytes = written_bytes - prior_bytes + sum(
            path.stat().st_size
            for path in (output, full_output)
        )
        latencies.append(time.perf_counter() - started)
        rendered += 1
    ordered = sorted(latencies)
    return {
        "rendered": rendered,
        "plot_latency_p50_s": ordered[len(ordered) // 2] if ordered else 0,
        "plot_latency_p95_s": ordered[min(len(ordered) - 1, int(len(ordered) * .95))] if ordered else 0,
    }


def render_plot(campaign: Path, request_id: str, *, full_prompt: bool) -> Path:
    """Render one explicitly requested portable PNG and cache it on disk."""

    index_path = campaign / "rows" / f"{request_id}.index.json"
    if not index_path.is_file():
        raise FileNotFoundError(request_id)
    index = read_json(index_path)
    cue_id = str(index["rows"][0]["cue_id"])
    placement_id = str(index["rows"][0]["placement_id"])
    suffix = ".full.png" if full_prompt else ".png"
    output = campaign / "plots" / cue_id / f"{placement_id}{suffix}"
    if output.exists():
        return output

    manifest = read_json(campaign / "manifest.json")
    written_bytes = sum(
        path.stat().st_size for path in campaign.rglob("*") if path.is_file()
    )
    render_headroom = 32 * 1024 * 1024
    if (
        written_bytes + render_headroom
        > int(manifest["capture_limits"]["max_campaign_bytes"])
        or shutil.disk_usage(campaign).free - render_headroom
        < int(manifest["capture_limits"]["disk_reserve_bytes"])
    ):
        raise RuntimeError("plot rendering would cross the campaign disk ceiling")

    matrix = np.memmap(
        campaign / "rows" / f"{request_id}.fp16",
        dtype="<f2",
        mode="r",
        shape=tuple(index["shape"]),
    )
    compact = read_json(campaign / "compact" / f"{request_id}.json")
    render_triangle(matrix, compact["endpoints"], output, full_prompt=full_prompt)
    return output


def render_triangle(
    matrix: np.ndarray,
    endpoints: list[dict[str, Any]],
    output: Path,
    *,
    full_prompt: bool = False,
) -> None:
    """Render a log-scaled endpoint-by-time heatmap with argmax traces."""

    indexes = _display_indexes(endpoints, full_prompt=full_prompt)
    display_endpoints = [endpoints[index] for index in indexes]
    if full_prompt:
        group_size = max(1, math.ceil(len(indexes) / 800))
        values = np.asarray([
            probabilities(
                np.asarray(matrix[start : min(len(matrix), start + group_size)], dtype=np.float32)
            ).max(axis=0)
            for start in range(0, len(matrix), group_size)
        ])
        display_endpoints = display_endpoints[::group_size]
    else:
        values = probabilities(np.asarray(matrix[indexes], dtype=np.float32))
    width = 1000
    left = 190
    row_height = 6 if full_prompt else 24
    height = 76 + row_height * len(values)
    image = Image.new("RGB", (width, height), PALE)
    draw = ImageDraw.Draw(image)
    font = ImageFont.load_default()
    plot_width = width - left - 18
    clipped = np.clip((np.log10(values + 1e-6) + 6) / 6, 0, 1)
    boundaries = np.linspace(0, clipped.shape[1], plot_width + 1, dtype=int)
    reduced = np.stack(
        [
            clipped[:, boundaries[index] : boundaries[index + 1]].max(axis=1)
            for index in range(plot_width)
        ],
        axis=1,
    )
    for row_number, row in enumerate(reduced):
        y = 54 + row_number * row_height
        for x, strength in enumerate(row):
            color = (
                int(238 - strength * 210),
                int(243 - strength * 120),
                int(247 - strength * 60),
            )
            draw.line((left + x, y, left + x, y + row_height - 3), fill=color)
        endpoint = display_endpoints[row_number]
        if not full_prompt or row_number % 4 == 0:
            label = f"{endpoint['token_text'][:16]} · {endpoint['endpoint']}"
            draw.text((8, y + (5 if not full_prompt else 0)), label, fill=INK, font=font)
        argmax_x = left + int(endpoint["argmax_index"] / values.shape[1] * plot_width)
        draw.line((argmax_x, y, argmax_x, y + row_height - 3), fill=ORANGE, width=2)
    draw.rectangle((left, 54, left + plot_width, 54 + len(values) * row_height), outline=INK)
    draw.rectangle((0, 0, width, 34), fill=BLUE)
    draw.text((12, 11), "QWEN ALIGNMENT LAB :: DISTRIBUTION TRIANGLE", fill="white", font=font)
    draw.text((left, 40), "crop-local time  →", fill=INK, font=font)
    output.parent.mkdir(parents=True, exist_ok=True)
    image.save(output, format="PNG", optimize=True)


def _display_indexes(endpoints: list[dict[str, Any]], *, full_prompt: bool) -> list[int]:
    if full_prompt:
        return list(range(len(endpoints)))
    target = [index for index, row in enumerate(endpoints) if row.get("target_cue", True)]
    if not target:
        target = list(range(min(32, len(endpoints))))
    first = max(0, min(target) - 4)
    last = min(len(endpoints), max(target) + 5)
    return list(range(first, last))
