"""Resolve input-pinned local audio for the experimental capture adapter."""

from __future__ import annotations

import hashlib
from pathlib import Path
from typing import Any

from .io import read_jsonl


def resolve_capture_audio(
    cache: Any,
    campaign: Path,
    audio_id: str,
    *,
    local_source_root: Path | None,
) -> Path:
    """Prefer the canonical cache, then verify a campaign-pinned local path."""

    try:
        return cache.resolve(audio_id)
    except FileNotFoundError:
        pass
    if local_source_root is None:
        raise FileNotFoundError(f"cached audio not found: {audio_id}")
    sample = next(
        (
            row
            for row in read_jsonl(campaign / "sample.jsonl")
            if row.get("audio_id") == audio_id
        ),
        None,
    )
    if sample is None:
        raise FileNotFoundError(f"campaign audio not found: {audio_id}")
    allowed = local_source_root.resolve()
    path = Path(str(sample["source_path"])).resolve()
    if not path.is_relative_to(allowed):
        raise ValueError("campaign audio path leaves the local source root")
    if not path.is_file():
        raise FileNotFoundError(f"campaign audio disappeared: {audio_id}")
    if _sha256(path) != audio_id:
        raise ValueError("campaign audio failed its pinned checksum")
    return path


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()
