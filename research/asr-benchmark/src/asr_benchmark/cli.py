"""CLI entrypoint for Gold v1 Japanese ASR benchmark (export, run, score)."""

from __future__ import annotations

import argparse
import asyncio
import json
from pathlib import Path

from dotenv import load_dotenv

from asr_benchmark.dataset import export_gold_slice
from asr_benchmark.metrics import score_predictions
from asr_benchmark.runner import run_model_rollout, slugify_model
from asr_benchmark.triage import (
    DEFAULT_DECISIONS_MODEL,
    run_decisions_triage,
    summarize_triage_jsonl,
)


def _repo_root() -> Path:
    return Path(__file__).resolve().parents[4]


def _default_output_root() -> Path:
    return Path(__file__).resolve().parents[2] / "output"


def _cmd_export(args: argparse.Namespace) -> None:
    slice_dir = _default_output_root() / "slices" / args.slice_name
    export_gold_slice(
        slice_dir,
        split=args.split,
        limit_episodes=args.limit_episodes,
        max_segment_s=args.max_segment_s,
        max_gap_s=args.max_gap_s,
        pad_s=args.pad_s,
        splice_silence_s=args.splice_silence_s,
        audio_format=args.audio_format,
    )


def _cmd_run(args: argparse.Namespace) -> None:
    slice_dir = _default_output_root() / "slices" / args.slice_name
    out_dir = _default_output_root() / "runs" / args.slice_name
    extra_form: dict[str, str] = {}
    for item in args.extra_form or []:
        if "=" not in item:
            raise SystemExit(f"--extra-form must be KEY=VALUE, got {item!r}")
        k, v = item.split("=", 1)
        extra_form[k.strip()] = v.strip()
    for model in args.model:
        preds_path = out_dir / f"{slugify_model(model)}.jsonl"
        asyncio.run(
            run_model_rollout(
                slice_dir,
                model=model,
                predictions_path=preds_path,
                transport=args.transport,
                endpoint_url=args.endpoint_url,
                language=args.language,
                concurrency=args.concurrency,
                prompt=args.prompt,
                extra_form=extra_form or None,
                limit_segments=args.limit_segments,
            )
        )


def _cmd_score(args: argparse.Namespace) -> None:
    slice_dir = _default_output_root() / "slices" / args.slice_name
    runs_dir = _default_output_root() / "runs" / args.slice_name
    reports_dir = _default_output_root() / "reports"
    reports_dir.mkdir(parents=True, exist_ok=True)

    pred_files = sorted(runs_dir.glob("*.jsonl"))
    if not pred_files:
        raise SystemExit(f"No prediction files found in {runs_dir}")

    summaries = []
    print(
        f"\n{'Model':38s} | {'Surf CER':>8s} | {'Read CER':>8s} | {'Sub':>6s} | {'Del':>6s} | {'Ins':>6s} | {'MacroS':>7s} | {'Segs':>5s}"
    )
    print("-" * 108)
    for pf in pred_files:
        res = score_predictions(slice_dir, pf)
        summaries.append(res)
        sf = res["surface"]
        rd = res["reading"]
        print(
            f"{res['model']:38s} | {sf['cer']*100:7.2f}% | {rd['cer']*100:7.2f}% | "
            f"{sf['sub_rate']*100:5.2f}% | {sf['del_rate']*100:5.2f}% | {sf['ins_rate']*100:5.2f}% | "
            f"{(res['macro_series_surface_cer'] or 0)*100:6.2f}% | {res['scored_segments']:5d}"
        )

    out_json = reports_dir / f"{args.slice_name}-summary.json"
    out_json.write_text(json.dumps(summaries, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"\nSaved full summary + top-50 worst segments -> {out_json}")


def _cmd_triage(args: argparse.Namespace) -> None:
    slice_dir = _default_output_root() / "slices" / args.slice_name
    runs_dir = _default_output_root() / "runs" / args.slice_name
    triage_dir = _default_output_root() / "triage"
    out_jsonl = triage_dir / f"{args.slice_name}-{args.tag}.jsonl"
    only_ids = None
    if args.segment_ids_file:
        only_ids = {
            ln.strip()
            for ln in Path(args.segment_ids_file).read_text(encoding="utf-8").splitlines()
            if ln.strip()
        }
    asyncio.run(
        run_decisions_triage(
            slice_dir,
            runs_dir,
            out_jsonl,
            repo_root=_repo_root(),
            model=args.model,
            min_reading_cer=args.min_reading_cer,
            only_segment_ids=only_ids,
            concurrency=args.concurrency,
        )
    )
    summary = summarize_triage_jsonl(out_jsonl)
    print(json.dumps(summary, ensure_ascii=False, indent=2))


def main() -> None:
    load_dotenv(_repo_root() / ".env", override=False)

    parser = argparse.ArgumentParser(prog="asr-bench")
    sub = parser.add_subparsers(dest="command", required=True)

    p_exp = sub.add_parser("export", help="Materialize Gold v1 segments and audio clips")
    p_exp.add_argument("--slice-name", required=True)
    p_exp.add_argument("--split", default="val", choices=["train", "val", "test"])
    p_exp.add_argument("--limit-episodes", type=int, default=None)
    p_exp.add_argument("--max-segment-s", type=float, default=28.0)
    p_exp.add_argument("--max-gap-s", type=float, default=2.0)
    p_exp.add_argument("--pad-s", type=float, default=0.15)
    p_exp.add_argument("--splice-silence-s", type=float, default=None)
    p_exp.add_argument("--audio-format", default="wav", choices=["wav", "flac"])
    p_exp.set_defaults(func=_cmd_export)

    p_run = sub.add_parser("run", help="Run one or more ASR models over a materialized slice")
    p_run.add_argument("--slice-name", required=True)
    p_run.add_argument("--model", action="append", required=True)
    p_run.add_argument("--transport", default="openrouter", choices=["openrouter", "openai"])
    p_run.add_argument("--endpoint-url", default=None)
    p_run.add_argument("--language", default="ja")
    p_run.add_argument("--concurrency", type=int, default=8)
    p_run.add_argument("--prompt", default=None)
    p_run.add_argument(
        "--extra-form",
        action="append",
        default=None,
        help="Extra multipart form field KEY=VALUE for OpenAI/vLLM endpoints (repeatable, e.g. frequency_penalty=0.3)",
    )
    p_run.add_argument("--limit-segments", type=int, default=None)
    p_run.set_defaults(func=_cmd_run)

    p_sc = sub.add_parser("score", help="Score all prediction JSONLs for a slice")
    p_sc.add_argument("--slice-name", required=True)
    p_sc.set_defaults(func=_cmd_score)

    p_tr = sub.add_parser("triage", help="Classify error segments via OpenRouter Decisions API")
    p_tr.add_argument("--slice-name", required=True)
    p_tr.add_argument("--tag", default="census")
    p_tr.add_argument("--model", default=DEFAULT_DECISIONS_MODEL)
    p_tr.add_argument("--min-reading-cer", type=float, default=0.15)
    p_tr.add_argument("--segment-ids-file", default=None)
    p_tr.add_argument("--concurrency", type=int, default=12)
    p_tr.set_defaults(func=_cmd_triage)

    args = parser.parse_args()
    args.func(args)


if __name__ == "__main__":
    main()
