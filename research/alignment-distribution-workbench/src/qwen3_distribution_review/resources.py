"""Bounded host resource observations for campaign planning."""

from __future__ import annotations

from pathlib import Path
import shutil
import subprocess
from typing import Any


def estimate_working_bytes(raw_fp16_bytes: int) -> int:
    """Bound response, selected-row, compact-object, and serialization overlap."""

    return raw_fp16_bytes * 6 + 512 * 1024 * 1024


def estimate_campaign_bytes(raw_fp16_bytes: int, request_count: int) -> int:
    """Include compact JSON, indexes, focused/full PNGs, and cache headroom."""

    return int(raw_fp16_bytes * 2.25) + request_count * 5_000_000 + 512 * 1024 * 1024


def resource_defaults(
    path: Path, *, max_disk_bytes: int | None, max_working_bytes: int | None
) -> dict[str, Any]:
    """Choose automatic limits from current disk and available system memory."""

    disk = shutil.disk_usage(path)
    memory = available_memory()
    disk_reserve = max(20_000_000_000, int(disk.total * 0.05))
    experiment_root = path.parent if path.name in {"campaigns", "distribution-campaign"} else path
    existing_experiment = sum(
        item.stat().st_size
        for item in experiment_root.rglob("*")
        if item.is_file()
    )
    automatic_disk = min(
        max(0, 100_000_000_000 - existing_experiment),
        max(0, disk.free - disk_reserve),
    )
    automatic_memory = min(32_000_000_000, int(memory["available_bytes"] * 0.5))
    return {
        "observations": {
            "disk_total_bytes": disk.total,
            "disk_free_bytes": disk.free,
            "existing_experiment_bytes": existing_experiment,
            "memory_total_bytes": memory["total_bytes"],
            "memory_available_bytes": memory["available_bytes"],
            "gpus": _gpu_memory(),
        },
        "limits": {
            "max_campaign_bytes": max_disk_bytes or automatic_disk,
            "disk_reserve_bytes": disk_reserve,
            "max_working_bytes": max_working_bytes or automatic_memory,
        },
    }


def available_memory() -> dict[str, int]:
    proc_meminfo = Path("/proc/meminfo")
    if proc_meminfo.is_file():
        values: dict[str, int] = {}
        for line in proc_meminfo.read_text(encoding="utf-8").splitlines():
            key, raw = line.split(":", 1)
            values[key] = int(raw.strip().split()[0]) * 1024
        return {
            "total_bytes": values["MemTotal"],
            "available_bytes": values["MemAvailable"],
        }
    return _macos_memory()


def _macos_memory() -> dict[str, int]:
    total = int(
        subprocess.check_output(["sysctl", "-n", "hw.memsize"], text=True).strip()
    )
    vm = subprocess.check_output(["vm_stat"], text=True)
    page_size = 4096
    pages: dict[str, int] = {}
    for line in vm.splitlines():
        if "page size of" in line:
            page_size = int(line.split("page size of", 1)[1].split()[0])
        elif ":" in line:
            key, raw = line.split(":", 1)
            digits = raw.strip().rstrip(".")
            if digits.isdigit():
                pages[key.strip()] = int(digits)
    avail_pages = (
        pages.get("Pages free", 0)
        + pages.get("Pages inactive", 0)
        + pages.get("Pages speculative", 0)
        + pages.get("Pages purgeable", 0)
    )
    available = min(total, avail_pages * page_size) if avail_pages else total // 2
    return {"total_bytes": total, "available_bytes": available}


def _gpu_memory() -> list[dict[str, Any]]:
    try:
        result = subprocess.run(
            [
                "nvidia-smi", "--query-gpu=name,memory.total,memory.free",
                "--format=csv,noheader,nounits",
            ],
            capture_output=True,
            text=True,
            check=False,
        )
    except OSError:
        return []
    if result.returncode:
        return []
    rows = []
    for line in result.stdout.splitlines():
        name, total, free = (part.strip() for part in line.split(","))
        rows.append({
            "name": name,
            "total_bytes": int(total) * 1024 * 1024,
            "free_bytes": int(free) * 1024 * 1024,
        })
    return rows
