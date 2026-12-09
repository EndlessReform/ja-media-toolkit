"""Command-line boundary for the disposable distribution experiment."""

from __future__ import annotations

import argparse
import json
from pathlib import Path

import uvicorn

from .agent_review import export_packets, import_responses
from .campaign import plan_campaign, run_campaign
from .plots import render_campaign
from .prepared_slice import plan_prepared_slice
from .lab import create_lab
from .web import create_workbench


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)

    plan = commands.add_parser("plan")
    plan.add_argument("input", type=Path)
    plan.add_argument("output", type=Path)
    plan.add_argument("--sample-count", type=int, default=120)
    plan.add_argument("--placements", type=int, default=5)
    plan.add_argument("--window-s", type=float, default=60)
    plan.add_argument("--seed", type=int, default=20260829)
    plan.add_argument("--max-disk", type=_parse_bytes)
    plan.add_argument("--max-working-memory", type=_parse_bytes)

    plan_slice = commands.add_parser("plan-slice")
    plan_slice.add_argument("slice", type=Path)
    plan_slice.add_argument("output", type=Path)
    plan_slice.add_argument("--case", required=True)
    plan_slice.add_argument("--source-index", action="append", type=int, default=[])
    plan_slice.add_argument("--sample-count", type=int, default=4)
    plan_slice.add_argument("--placements", type=int, default=5)
    plan_slice.add_argument("--window-s", type=float, default=60)
    plan_slice.add_argument("--max-disk", type=_parse_bytes)
    plan_slice.add_argument("--max-working-memory", type=_parse_bytes)

    run = commands.add_parser("run")
    run.add_argument("campaign", type=Path)
    run.add_argument("--adapter-url", default="http://127.0.0.1:8000")
    run.add_argument("--concurrency", type=int, default=32)

    render = commands.add_parser("render")
    render.add_argument("campaign", type=Path)

    serve = commands.add_parser("serve")
    serve.add_argument("campaign", type=Path)
    serve.add_argument("--host", default="0.0.0.0")
    serve.add_argument("--port", type=int, default=8765)

    lab = commands.add_parser("lab", help="discover, run, render, and review from one UI")
    lab.add_argument("--source-root", action="append", type=Path, default=[])
    lab.add_argument("--repo-root", type=Path)
    lab.add_argument("--cases", type=Path)
    lab.add_argument("--data-config", type=Path)
    lab.add_argument("--audio-cache-root", type=Path)
    lab.add_argument("--campaign-root", type=Path, default=Path(".distribution-review/campaigns"))
    lab.add_argument("--adapter-url", default="http://127.0.0.1:8000")
    lab.add_argument("--demucs-base-url", default="http://127.0.0.1:8000")
    lab.add_argument("--concurrency", type=int, default=32)
    lab.add_argument("--host", default="0.0.0.0")
    lab.add_argument("--port", type=int, default=8765)

    packet = commands.add_parser("pack-agents")
    packet.add_argument("campaign", type=Path)
    packet.add_argument("--round-id", required=True)
    packet.add_argument("--reviewers", type=int, default=5)
    packet.add_argument("--reviews-per-cue", type=int, default=4)

    imported = commands.add_parser("import-agent-reviews")
    imported.add_argument("campaign", type=Path)
    imported.add_argument("responses", type=Path)
    imported.add_argument("--round-id", required=True)

    args = parser.parse_args()
    if args.command == "plan":
        result = plan_campaign(
            args.input, args.output, sample_count=args.sample_count,
            placements=args.placements, window_s=args.window_s, seed=args.seed,
            max_disk_bytes=args.max_disk, max_working_bytes=args.max_working_memory,
        )
    elif args.command == "plan-slice":
        result = plan_prepared_slice(
            args.slice,
            args.output,
            case_name=args.case,
            source_indexes=args.source_index,
            sample_count=args.sample_count,
            placements=args.placements,
            window_s=args.window_s,
            max_disk_bytes=args.max_disk,
            max_working_bytes=args.max_working_memory,
        )
    elif args.command == "run":
        result = run_campaign(args.campaign, adapter_url=args.adapter_url, concurrency=args.concurrency)
    elif args.command == "render":
        result = render_campaign(args.campaign)
    elif args.command == "pack-agents":
        result = export_packets(
            args.campaign, round_id=args.round_id,
            reviewer_count=args.reviewers, reviews_per_cue=args.reviews_per_cue,
        )
    elif args.command == "import-agent-reviews":
        result = {"imported": import_responses(args.campaign, args.responses, round_id=args.round_id)}
    elif args.command == "serve":
        campaign = args.campaign.resolve()
        store = create_workbench(campaign)
        print(json.dumps({
            "campaign": campaign.name,
            "judgments": str(campaign / "review" / "human-judgments.jsonl"),
            "url": f"http://{args.host}:{args.port}",
            "experimental": True,
        }, indent=2))
        uvicorn.run(store, host=args.host, port=args.port)
        return
    else:
        default_output = Path(__file__).resolve().parents[3] / "forced-alignment-retiming" / "output"
        roots = args.source_root or [default_output]
        app = create_lab(
            source_roots=roots,
            campaign_root=args.campaign_root,
            adapter_url=args.adapter_url,
            concurrency=args.concurrency,
            repo_root=args.repo_root,
            cases_path=args.cases,
            data_config=args.data_config,
            audio_cache_root=args.audio_cache_root,
            demucs_base_url=args.demucs_base_url,
        )
        print(json.dumps({
            "url": f"http://{args.host}:{args.port}/lab",
            "source_roots": [str(path.resolve()) for path in roots],
            "campaign_root": str(args.campaign_root.resolve()),
            "experimental": True,
        }, indent=2))
        uvicorn.run(app, host=args.host, port=args.port)
        return
    print(json.dumps(result, ensure_ascii=False, indent=2))


def _parse_bytes(value: str) -> int:
    units = {"B": 1, "KB": 1000, "MB": 1000**2, "GB": 1000**3, "KIB": 1024, "MIB": 1024**2, "GIB": 1024**3, "TIB": 1024**4}
    normalized = value.strip().upper()
    for suffix in sorted(units, key=len, reverse=True):
        if normalized.endswith(suffix):
            return int(float(normalized[: -len(suffix)]) * units[suffix])
    return int(normalized)
