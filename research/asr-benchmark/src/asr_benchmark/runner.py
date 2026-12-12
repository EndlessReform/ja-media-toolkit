"""Async HTTP ASR runner with append-only JSONL resume and retry/backoff."""

from __future__ import annotations

import asyncio
import base64
import json
import os
from pathlib import Path
import random
import time
from typing import Any

import httpx

OPENROUTER_TRANSCRIPTIONS_URL = "https://openrouter.ai/api/v1/audio/transcriptions"


def slugify_model(model: str) -> str:
    return model.replace("/", "__").replace(":", "_")


def load_existing_ids(predictions_path: Path) -> set[str]:
    if not predictions_path.is_file():
        return set()
    seen: set[str] = set()
    with predictions_path.open("r", encoding="utf-8") as fh:
        for line in fh:
            line = line.strip()
            if not line:
                continue
            row = json.loads(line)
            if not row.get("error"):
                seen.add(str(row["segment_id"]))
    return seen


async def _transcribe_openrouter(
    client: httpx.AsyncClient,
    *,
    url: str,
    api_key: str,
    model: str,
    clip_path: Path,
    audio_format: str,
    language: str,
    prompt: str | None = None,
    keyterms: list[str] | None = None,
) -> dict[str, Any]:
    encoded = base64.b64encode(clip_path.read_bytes()).decode("ascii")
    payload: dict[str, Any] = {
        "model": model,
        "input_audio": {"data": encoded, "format": audio_format},
        "language": language,
        "response_format": "json",
    }
    if prompt:
        payload["prompt"] = prompt
    if keyterms:
        payload["keyterms"] = keyterms
    resp = await client.post(
        url,
        headers={
            "Authorization": f"Bearer {api_key}",
            "Content-Type": "application/json",
        },
        json=payload,
    )
    resp.raise_for_status()
    return resp.json()


async def _transcribe_openai_multipart(
    client: httpx.AsyncClient,
    *,
    url: str,
    api_key: str | None,
    model: str,
    clip_path: Path,
    language: str,
    prompt: str | None = None,
    extra_form: dict[str, str] | None = None,
) -> dict[str, Any]:
    headers = {"Authorization": f"Bearer {api_key}"} if api_key else {}
    data: dict[str, str] = {
        "model": model,
        "language": language,
        "response_format": "json",
    }
    if prompt:
        data["prompt"] = prompt
    if extra_form:
        data.update(extra_form)
    mime = "audio/wav" if clip_path.suffix == ".wav" else "audio/flac"
    files = {"file": (clip_path.name, clip_path.read_bytes(), mime)}
    resp = await client.post(url, headers=headers, data=data, files=files)
    resp.raise_for_status()
    return resp.json()


async def run_model_rollout(
    slice_dir: Path,
    *,
    model: str,
    predictions_path: Path,
    transport: str = "openrouter",
    endpoint_url: str | None = None,
    language: str = "ja",
    concurrency: int = 8,
    max_retries: int = 5,
    prompt: str | None = None,
    keyterms: list[str] | None = None,
    prompt_by_series: dict[str, str] | None = None,
    keyterms_by_series: dict[str, list[str]] | None = None,
    extra_form: dict[str, str] | None = None,
    limit_segments: int | None = None,
) -> Path:
    """Run one ASR model over all pending segments in ``slice_dir/manifest.jsonl``."""

    manifest_path = slice_dir / "manifest.jsonl"
    segments = [
        json.loads(line)
        for line in manifest_path.read_text(encoding="utf-8").splitlines()
        if line.strip()
    ]
    if limit_segments is not None:
        segments = segments[:limit_segments]

    predictions_path.parent.mkdir(parents=True, exist_ok=True)
    completed = load_existing_ids(predictions_path)
    pending = [s for s in segments if str(s["segment_id"]) not in completed]

    print(
        f"[{model}] {len(completed)}/{len(segments)} already cached; running {len(pending)} pending "
        f"(concurrency={concurrency}, transport={transport})",
        flush=True,
    )
    if not pending:
        return predictions_path

    api_key = os.environ.get("OPENROUTER_API_KEY") if transport == "openrouter" else os.environ.get("OPENAI_API_KEY")
    if transport == "openrouter" and not api_key:
        raise RuntimeError("OPENROUTER_API_KEY is not set in environment")
    url = endpoint_url or OPENROUTER_TRANSCRIPTIONS_URL

    sem = asyncio.Semaphore(max(1, concurrency))
    write_lock = asyncio.Lock()
    stats = {"done": 0, "errors": 0, "audio_s": 0.0}
    t_start = time.perf_counter()

    async with httpx.AsyncClient(timeout=httpx.Timeout(120.0, connect=20.0)) as client:
        async def _worker(seg: dict[str, Any]) -> None:
            clip_path = slice_dir / str(seg["clip_relpath"])
            seg_id = str(seg["segment_id"])
            last_err: str | None = None
            t0 = time.perf_counter()
            raw: dict[str, Any] | None = None

            seg_series = str(seg.get("series_id", ""))
            seg_prompt = (prompt_by_series or {}).get(seg_series, prompt)
            seg_keyterms = (keyterms_by_series or {}).get(seg_series, keyterms)

            async with sem:
                for attempt in range(max_retries):
                    try:
                        if transport == "openrouter":
                            raw = await _transcribe_openrouter(
                                client,
                                url=url,
                                api_key=str(api_key),
                                model=model,
                                clip_path=clip_path,
                                audio_format=str(seg["audio_format"]),
                                language=language,
                                prompt=seg_prompt,
                                keyterms=seg_keyterms,
                            )
                        else:
                            raw = await _transcribe_openai_multipart(
                                client,
                                url=url,
                                api_key=api_key,
                                model=model,
                                clip_path=clip_path,
                                language=language,
                                prompt=seg_prompt,
                                extra_form=extra_form,
                            )
                        last_err = None
                        break
                    except httpx.HTTPStatusError as exc:
                        code = exc.response.status_code
                        body = exc.response.text[:300]
                        last_err = f"HTTP {code}: {body}"
                        retryable = code in {408, 429, 500, 502, 503, 504} or (
                            code == 402 and "in_flight_budget_exhausted" in body
                        )
                        if not retryable or attempt + 1 == max_retries:
                            break
                        delay = min(30.0, (2.0**attempt) + random.uniform(0.0, 1.0))
                        await asyncio.sleep(delay)
                    except (httpx.HTTPError, OSError) as exc:
                        last_err = f"{type(exc).__name__}: {exc}"
                        if attempt + 1 == max_retries:
                            break
                        delay = min(30.0, (2.0**attempt) + random.uniform(0.0, 1.0))
                        await asyncio.sleep(delay)

            latency_s = round(time.perf_counter() - t0, 3)
            record = {
                "segment_id": seg_id,
                "canonical_id": seg["canonical_id"],
                "series_id": seg["series_id"],
                "duration_s": seg["duration_s"],
                "model": model,
                "hyp_text": str(raw.get("text", "")) if raw is not None else "",
                "latency_s": latency_s,
                "usage": raw.get("usage") if isinstance(raw, dict) else None,
                "error": last_err,
            }
            async with write_lock:
                with predictions_path.open("a", encoding="utf-8") as fh:
                    fh.write(json.dumps(record, ensure_ascii=False) + "\n")
                stats["done"] += 1
                stats["audio_s"] += float(seg["duration_s"])
                if last_err:
                    stats["errors"] += 1
                if stats["done"] % 25 == 0 or stats["done"] == len(pending):
                    elapsed = time.perf_counter() - t_start
                    print(
                        f"  [{model}] {stats['done']}/{len(pending)} "
                        f"({stats['audio_s']/60:.1f} min audio, {stats['errors']} errs, {elapsed:.1f}s)",
                        flush=True,
                    )

        await asyncio.gather(*(_worker(seg) for seg in pending))

    return predictions_path
