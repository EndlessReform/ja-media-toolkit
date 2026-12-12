"""OpenRouter Decisions API error-taxonomy triage runner for Gold v1 ASR outputs."""

from __future__ import annotations

import asyncio
from collections import Counter, defaultdict
import json
import os
from pathlib import Path
import random
import time
from typing import Any

import httpx
import jiwer

from asr_benchmark.metrics import normalize_reading_ja, normalize_surface_ja
from asr_benchmark.series_context import load_series_contexts
from asr_benchmark.triage_schema import DECISION_QUESTIONS, NOUL_KEYS, build_decision_state

OPENROUTER_DECISIONS_URL = "https://openrouter.ai/api/alpha/decisions"
DEFAULT_DECISIONS_MODEL = "typesafe/jev-1.14"

DEFAULT_MODELS: tuple[tuple[str, str], ...] = (
    ("MAI-2.5", "microsoft__mai-transcribe-2.5"),
    ("Qwen-3.1", "qwen__qwen-audio-3.1-asr-flash"),
    ("Cohere-2", "cohere__transcribe-2"),
)


def _cer(a: str, b: str) -> float:
    if not a:
        return 0.0
    out = jiwer.process_characters(a, b)
    return (out.substitutions + out.deletions + out.insertions) / len(a)


def collect_error_items(
    slice_dir: Path,
    runs_dir: Path,
    *,
    min_reading_cer: float = 0.15,
    only_segment_ids: set[str] | None = None,
) -> list[dict[str, Any]]:
    """Join manifest + 3-model predictions + neighbor subtitles and filter to error items."""

    manifest_rows = [
        json.loads(line)
        for line in (slice_dir / "manifest.jsonl").read_text(encoding="utf-8").splitlines()
        if line.strip()
    ]
    by_ep: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for row in manifest_rows:
        by_ep[str(row["canonical_id"])].append(row)
    for segs in by_ep.values():
        segs.sort(key=lambda r: float(r["start_s"]))

    neighbors: dict[str, tuple[str | None, float | None, str | None, float | None]] = {}
    for segs in by_ep.values():
        for i, seg in enumerate(segs):
            prev_t = str(segs[i - 1]["ref_text"])[-30:] if i > 0 else None
            gap_b = max(0.0, float(seg["start_s"]) - float(segs[i - 1]["end_s"])) if i > 0 else None
            next_h = str(segs[i + 1]["ref_text"])[:30] if i + 1 < len(segs) else None
            gap_a = max(0.0, float(segs[i + 1]["start_s"]) - float(seg["end_s"])) if i + 1 < len(segs) else None
            neighbors[str(seg["segment_id"])] = (prev_t, gap_b, next_h, gap_a)

    preds: dict[str, dict[str, tuple[str, bool]]] = {}
    for name, stem in DEFAULT_MODELS:
        d: dict[str, tuple[str, bool]] = {}
        for line in (runs_dir / f"{stem}.jsonl").read_text(encoding="utf-8").splitlines():
            if not line.strip():
                continue
            r = json.loads(line)
            sid = str(r["segment_id"])
            err = r.get("error") or ""
            if not err:
                d[sid] = (str(r.get("hyp_text", "")), False)
            elif "ASR_RESPONSE_HAVE_NO_WORDS" in err and sid not in d:
                d[sid] = ("", True)
        preds[name] = d

    items: list[dict[str, Any]] = []
    for seg in manifest_rows:
        sid = str(seg["segment_id"])
        if only_segment_ids is not None and sid not in only_segment_ids:
            continue
        if not all(sid in preds[name] for name, _ in DEFAULT_MODELS):
            continue
        ref = str(seg["ref_text"])
        rs = normalize_surface_ja(ref)
        if not rs:
            continue
        rr, _, _, _ = normalize_reading_ja(ref)
        dur = float(seg["duration_s"])
        model_entries = []
        max_read = 0.0
        for name, _ in DEFAULT_MODELS:
            hyp, nw = preds[name][sid]
            hs = normalize_surface_ja(hyp)
            hr, _, _, _ = normalize_reading_ja(hyp)
            rc = _cer(rr, hr)
            max_read = max(max_read, rc)
            model_entries.append(
                {
                    "name": name,
                    "hyp": hyp,
                    "hyp_reading": hr,
                    "surf_cer": round(_cer(rs, hs), 4),
                    "read_cer": round(rc, 4),
                    "nowords": nw,
                }
            )
        if only_segment_ids is None and max_read < min_reading_cer:
            continue
        prev_t, gap_b, next_h, gap_a = neighbors[sid]
        items.append(
            {
                "segment_id": sid,
                "canonical_id": str(seg["canonical_id"]),
                "series_id": str(seg["series_id"]),
                "source_ext": str(seg["source_ext"]),
                "duration_s": round(dur, 2),
                "cue_count": int(seg["cue_count"]),
                "chars_per_s": round(len(rs) / max(dur, 0.1), 2),
                "ref": ref,
                "ref_reading": rr,
                "prev_tail": prev_t,
                "gap_before_s": gap_b,
                "next_head": next_h,
                "gap_after_s": gap_a,
                "models": model_entries,
            }
        )
    items.sort(key=lambda x: (x["series_id"], x["segment_id"]))
    return items


async def run_decisions_triage(
    slice_dir: Path,
    runs_dir: Path,
    out_jsonl: Path,
    *,
    repo_root: Path,
    model: str = DEFAULT_DECISIONS_MODEL,
    min_reading_cer: float = 0.15,
    only_segment_ids: set[str] | None = None,
    concurrency: int = 12,
    max_retries: int = 5,
) -> Path:
    """Classify error segments via OpenRouter Decisions API with append-only JSONL resume."""

    api_key = os.environ.get("OPENROUTER_API_KEY")
    if not api_key:
        raise RuntimeError("OPENROUTER_API_KEY is not set")

    items = collect_error_items(
        slice_dir,
        runs_dir,
        min_reading_cer=min_reading_cer,
        only_segment_ids=only_segment_ids,
    )
    contexts = load_series_contexts({i["series_id"] for i in items}, repo_root=repo_root)

    out_jsonl.parent.mkdir(parents=True, exist_ok=True)
    done_ids: set[str] = set()
    if out_jsonl.is_file():
        for line in out_jsonl.read_text(encoding="utf-8").splitlines():
            if line.strip():
                row = json.loads(line)
                if not row.get("error"):
                    done_ids.add(str(row["segment_id"]))

    pending = [it for it in items if it["segment_id"] not in done_ids]
    print(f"[{model}] {len(done_ids)}/{len(items)} cached; classifying {len(pending)} pending", flush=True)
    if not pending:
        return out_jsonl

    sem = asyncio.Semaphore(max(1, concurrency))
    lock = asyncio.Lock()
    stats = {"done": 0, "errors": 0, "cost": 0.0}
    t0 = time.perf_counter()

    async with httpx.AsyncClient(timeout=httpx.Timeout(60.0, connect=15.0)) as client:
        async def _worker(it: dict[str, Any]) -> None:
            state = build_decision_state(it, contexts.get(it["series_id"]))
            payload = {"model": model, "state": state, "questions": DECISION_QUESTIONS}
            raw: dict[str, Any] | None = None
            last_err: str | None = None
            async with sem:
                for attempt in range(max_retries):
                    try:
                        resp = await client.post(
                            OPENROUTER_DECISIONS_URL,
                            headers={
                                "Authorization": f"Bearer {api_key}",
                                "Content-Type": "application/json",
                            },
                            json=payload,
                        )
                        resp.raise_for_status()
                        raw = resp.json()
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
                        await asyncio.sleep(min(20.0, (2.0**attempt) + random.uniform(0.0, 1.0)))
                    except (httpx.HTTPError, OSError) as exc:
                        last_err = f"{type(exc).__name__}: {exc}"
                        if attempt + 1 == max_retries:
                            break
                        await asyncio.sleep(min(20.0, (2.0**attempt) + random.uniform(0.0, 1.0)))

            rec = {
                "segment_id": it["segment_id"],
                "series_id": it["series_id"],
                "model": model,
                "answers": raw.get("answers") if isinstance(raw, dict) else None,
                "usage": raw.get("usage") if isinstance(raw, dict) else None,
                "error": last_err,
            }
            async with lock:
                with out_jsonl.open("a", encoding="utf-8") as fh:
                    fh.write(json.dumps(rec, ensure_ascii=False) + "\n")
                stats["done"] += 1
                if last_err:
                    stats["errors"] += 1
                elif isinstance(rec["usage"], dict):
                    stats["cost"] += float(rec["usage"].get("cost") or 0.0)
                if stats["done"] % 50 == 0 or stats["done"] == len(pending):
                    print(
                        f"  [{model}] {stats['done']}/{len(pending)} "
                        f"(errs={stats['errors']}, cost=${stats['cost']:.4f}, {time.perf_counter()-t0:.1f}s)",
                        flush=True,
                    )

        await asyncio.gather(*(_worker(it) for it in pending))
    return out_jsonl


def summarize_triage_jsonl(triage_jsonl: Path) -> dict[str, Any]:
    """Aggregate primary_owner counts, multi-label noul prevalence, escape hatch, and cost."""

    latest: dict[str, dict[str, Any]] = {}
    for line in triage_jsonl.read_text(encoding="utf-8").splitlines():
        if not line.strip():
            continue
        row = json.loads(line)
        sid = str(row["segment_id"])
        if sid not in latest or not row.get("error"):
            latest[sid] = row

    owners: Counter[str] = Counter()
    nouls: Counter[str] = Counter()
    low_conf = 0
    none_of_above = 0
    total_cost = 0.0
    errors = 0
    scored = 0

    for row in latest.values():
        if row.get("error") or not isinstance(row.get("answers"), dict):
            errors += 1
            continue
        scored += 1
        if isinstance(row.get("usage"), dict):
            total_cost += float(row["usage"].get("cost") or 0.0)
        ans = row["answers"]
        po = ans.get("primary_owner") or {}
        if po.get("type") == "choice":
            owners[str(po["choice"])] += 1
            if float(po.get("confidence", 1.0)) < 0.60:
                low_conf += 1
        else:
            owners["REFUSAL_OR_MISSING"] += 1

        any_noul_hit = False
        for flag in NOUL_KEYS:
            fa = ans.get(flag) or {}
            if fa.get("type") == "noul" and float(fa.get("noul", 0.0)) >= 0.5:
                nouls[flag] += 1
                any_noul_hit = True
        if not any_noul_hit:
            none_of_above += 1

    return {
        "scored": scored,
        "errors": errors,
        "low_confidence_lt_0_60": low_conf,
        "all_nouls_below_0_50": none_of_above,
        "total_cost_usd": round(total_cost, 5),
        "primary_owner_counts": dict(owners.most_common()),
        "noul_true_counts": dict(nouls.most_common()),
    }
