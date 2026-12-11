"""Derive a prepared slice whose alignment audio is Demucs vocals."""

from __future__ import annotations

import hashlib
import json
from pathlib import Path
import shutil
import time
from typing import Any
from urllib.parse import urljoin

import httpx

from .io import fingerprint, write_json_atomic


def materialize_vocal_slice(
    source_slice: Path,
    output_root: Path,
    *,
    base_url: str,
    client: httpx.Client | None = None,
    poll_seconds: float = 0.5,
) -> Path:
    """Separate every episode once and pin a resumable vocals-only slice."""

    source = json.loads(source_slice.read_text(encoding="utf-8"))
    if source.get("schema_name") != "ja-media.forced-alignment.prepared-slice":
        raise ValueError(f"not a prepared alignment slice: {source_slice}")
    source_digest = hashlib.sha256(source_slice.read_bytes()).hexdigest()
    root = output_root / f"demucs-vocals-{source_digest[:12]}"
    slice_path = root / "slice.json"
    if _slice_is_complete(slice_path, source_digest):
        return slice_path

    owns_client = client is None
    service = client or httpx.Client(base_url=base_url, timeout=3600.0)
    cases: list[dict[str, str]] = []
    try:
        for item in source.get("cases", []):
            name = str(item["case"])
            source_manifest = _case_manifest(source_slice, item, name)
            derived_manifest = _materialize_case(
                root, name, source_manifest, service, poll_seconds=poll_seconds
            )
            cases.append({"case": name, "case_manifest": str(derived_manifest.resolve())})
    finally:
        if owns_client:
            service.close()

    write_json_atomic(slice_path, {
        **source,
        "cohort_kind": "demucs-vocals",
        "source_cohort_kind": source.get("cohort_kind"),
        "source_slice": str(source_slice.resolve()),
        "source_slice_sha256": source_digest,
        "separation": {"service": "demucs", "base_url": base_url, "residual": False},
        "cases": cases,
    })
    return slice_path


def _materialize_case(
    root: Path,
    name: str,
    source_manifest: Path,
    client: httpx.Client,
    *,
    poll_seconds: float,
) -> Path:
    source_root = source_manifest.parent
    source_case = json.loads(source_manifest.read_text(encoding="utf-8"))
    source_audio = source_case["audio"]
    source_path = (source_root / source_audio["relative_path"]).resolve()
    case_root = root / name
    manifest_path = case_root / "case.json"
    vocals_path = case_root / "audio" / f"{source_audio['sha256']}.vocals.wav"
    if _case_is_complete(manifest_path, vocals_path, str(source_audio["sha256"])):
        return manifest_path

    job = separate_vocals(
        source_path, vocals_path, client=client, poll_seconds=poll_seconds
    )
    cues_name = Path(source_case["cleaned_subtitle"]["input_cues"]).name
    cues_path = case_root / cues_name
    cues_path.parent.mkdir(parents=True, exist_ok=True)
    shutil.copyfile(source_root / source_case["cleaned_subtitle"]["input_cues"], cues_path)
    vocals_hash = _file_hash(vocals_path)
    derived = {
        **source_case,
        "cleaned_subtitle": {
            **source_case["cleaned_subtitle"],
            "input_cues": cues_name,
        },
        "audio": {
            "duration_s": source_audio["duration_s"],
            "relative_path": str(vocals_path.relative_to(case_root)),
            "sha256": vocals_hash,
            "codec": "wav",
            "derived_from": {
                "sha256": source_audio["sha256"],
                "object_bucket": source_audio.get("object_bucket"),
                "object_key": source_audio.get("object_key"),
            },
            "separation": {
                "service": "demucs",
                "job_id": job["id"],
                "shift_seed": job.get("shift_seed"),
                "elapsed_seconds": job.get("elapsed_seconds"),
                "peak_vram_mb": job.get("peak_vram_mb"),
                "source_sha256": source_audio["sha256"],
            },
        },
    }
    write_json_atomic(manifest_path, derived)
    return manifest_path


def separate_vocals(
    source: Path,
    destination: Path,
    *,
    client: httpx.Client,
    poll_seconds: float = 0.5,
) -> dict[str, Any]:
    """Upload one episode, wait for Demucs, and atomically download vocals."""

    while True:
        with source.open("rb") as stream:
            response = client.post(
                "/jobs/upload",
                params={"filename": source.name, "residual": "false", "shift_seed": 0},
                content=stream,
                headers={"Content-Type": "application/octet-stream"},
            )
        if response.status_code != 429:
            response.raise_for_status()
            accepted = response.json()
            break
        time.sleep(max(1.0, float(response.headers.get("Retry-After", "5"))))

    status_url = str(accepted["status_url"])
    while True:
        response = client.get(status_url)
        response.raise_for_status()
        job = response.json()
        if job["status"] == "succeeded":
            break
        if job["status"] == "failed":
            raise RuntimeError(f"Demucs job {job['id']} failed: {job['error']}")
        time.sleep(poll_seconds)

    destination.parent.mkdir(parents=True, exist_ok=True)
    temporary = destination.with_suffix(destination.suffix + ".part")
    with client.stream("GET", urljoin(str(client.base_url), job["vocals_url"])) as download:
        download.raise_for_status()
        with temporary.open("wb") as output:
            for chunk in download.iter_bytes(chunk_size=1024 * 1024):
                output.write(chunk)
    temporary.replace(destination)
    return job


def _case_manifest(slice_path: Path, item: dict[str, Any], name: str) -> Path:
    path = Path(str(item["case_manifest"]))
    return path if path.is_file() else slice_path.parent / name / "case.json"


def _slice_is_complete(path: Path, source_digest: str) -> bool:
    if not path.is_file():
        return False
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
        return payload.get("source_slice_sha256") == source_digest and all(
            Path(item["case_manifest"]).is_file() for item in payload["cases"]
        )
    except (OSError, KeyError, json.JSONDecodeError):
        return False


def _case_is_complete(path: Path, audio: Path, source_hash: str) -> bool:
    if not path.is_file() or not audio.is_file():
        return False
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
        return payload["audio"]["separation"]["source_sha256"] == source_hash
    except (OSError, KeyError, json.JSONDecodeError):
        return False


def _file_hash(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()
