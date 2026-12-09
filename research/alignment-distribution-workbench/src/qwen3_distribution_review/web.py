"""Loopback-only, server-rendered campaign review workbench."""

from __future__ import annotations

from html import escape
import json
from pathlib import Path
from urllib.parse import parse_qs, quote

from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse, Response
from starlette.concurrency import run_in_threadpool
from fastapi.staticfiles import StaticFiles

from .cue_page import cue_body
from .store import CampaignStore
from .clips import ClipCache
from .plots import render_plot


def create_workbench(campaign: Path, *, base_path: str = "") -> FastAPI:
    store = CampaignStore(campaign)
    clips = ClipCache(store.root)
    app = FastAPI(title="Experimental Qwen distribution review", version="0.0.1")
    static = Path(__file__).parent / "static"
    app.mount("/static", StaticFiles(directory=static), name="static")

    @app.get("/", response_class=HTMLResponse)
    async def overview() -> str:
        judgments = store.judgments()
        completed = len(list((store.root / "rows").glob("*.index.json")))
        bytes_written = sum(path.stat().st_size for path in (store.root / "rows").glob("*.fp16"))
        strata: dict[str, int] = {}
        for row in store.samples:
            strata[row.get("stratum", "unclassified")] = strata.get(row.get("stratum", "unclassified"), 0) + 1
        body = f"""
        <div class="stats"><b>Campaign ID:</b> {escape(store.manifest['campaign_id'])} &nbsp;
        <b>Captured model requests:</b> {completed}/{store.manifest['request_count']} &nbsp;
        <b>Reviewed subtitle cues:</b> {len({row['cue_id'] for row in judgments})}/{len(store.samples)} &nbsp;
        <b>Raw distribution storage:</b> {bytes_written / 1048576:.1f} MiB</div>
        <table class="forum"><tr><th>Sampling group</th><th>Subtitle cue count</th><th>Review queue</th></tr>
        {''.join(f'<tr><td><span class="folder">◆</span> {escape(name)}</td><td>{count}</td><td><a href="{base_path}/queue?stratum={quote(name)}">Open this group</a></td></tr>' for name, count in sorted(strata.items()))}
        </table>
        <p><a class="button" href="{base_path}/queue?state=pending">Review cues awaiting judgment »</a>
        {'<a href="/lab">Experiment control panel</a>' if base_path else ''}</p>"""
        return _page("Campaign overview", body)

    @app.get("/queue", response_class=HTMLResponse)
    async def queue(state: str = "all", stratum: str = "all") -> str:
        rows = store.queue(state=state, stratum=stratum)
        strata = sorted({str(row.get("stratum", "unclassified")) for row in store.samples})
        topics = []
        for ordinal, row in enumerate(rows, 1):
            cue_id = str(row["cue_id"])
            icon = "✓" if row["reviewed"] else "●"
            status = "Reviewed" if row["reviewed"] else "Awaiting review"
            source_index = row.get("source_index")
            source_label = f"Source cue {source_index}" if source_index is not None else "Source cue number unavailable"
            topics.append(f"""<tr class="{'reviewed' if row['reviewed'] else ''}">
            <td class="state"><span aria-hidden="true">{icon}</span><span class="status-word">{status}</span></td>
            <td><a data-cue-link href="{base_path}/cue/{quote(cue_id)}" lang="ja">{escape(str(row.get('text') or cue_id))}</a><br>
            <small>Series: {escape(str(row.get('series', 'unknown')))} · {escape(source_label)}</small></td>
            <td>{_clock(float(row['start_s']))}–{_clock(float(row['end_s']))}</td>
            <td>{escape(str(row.get('stratum', 'unclassified')))}</td>
            <td>{ordinal} of {len(rows)}</td></tr>""")
        state_options = _labeled_options(state, [
            ("all", "All review statuses"),
            ("pending", "Awaiting review"),
            ("reviewed", "Reviewed"),
        ])
        stratum_options = _labeled_options(
            stratum,
            [("all", "All sampling groups"), *[(name, name) for name in strata]],
        )
        body = f"""<p class="queue-guide">Review one subtitle cue at a time. The source interval
        comes from the subtitle file and may itself be offset; it is a listening reference, not
        token-level truth. Keyboard: <kbd>J</kbd>/<kbd>K</kbd> moves through cues and
        <kbd>Enter</kbd> opens the focused row.</p>
        <form class="filters" method="get"><label>Review status <select name="state">
        {state_options}</select></label>
        <label>Sampling group <select name="stratum">{stratum_options}</select></label>
        <button>Apply filters</button> <a href="{base_path}/queue">Clear filters</a></form>
        <table class="forum queue"><tr><th>Review status</th><th>Subtitle cue</th>
        <th>Source subtitle interval<br><small>episode clock</small></th><th>Sampling group</th>
        <th>Queue position</th></tr>{''.join(topics)}</table>"""
        return _page("Cue review queue", body)

    @app.get("/cue/{cue_id}", response_class=HTMLResponse)
    async def cue(cue_id: str) -> str:
        try:
            sample = store.sample(cue_id)
        except StopIteration as exc:
            raise HTTPException(status_code=404) from exc
        requests = store.requests_for(cue_id)
        history = [row for row in store.judgments() if str(row["cue_id"]) == cue_id]
        agent_rows = [row for row in store.agent_reviews() if str(row["cue_id"]) == cue_id] if history else []
        comparison = ""
        if history:
            comparison = f"<details><summary>Codex review comparison ({len(agent_rows)})</summary><pre>{escape(json.dumps(agent_rows, ensure_ascii=False, indent=2))}</pre></details>"
        body = cue_body(
            cue_id,
            sample,
            requests,
            base_path=base_path,
            judgment_form=_judgment_form(cue_id, requests, base_path=base_path),
            history_count=len(history),
            comparison_history=comparison,
        )
        return _page(f"Cue {cue_id}", body)

    @app.get("/api/endpoint/{request_id}")
    async def endpoint(request_id: str, row: int = 0) -> JSONResponse:
        try:
            return JSONResponse(store.endpoint(request_id, row))
        except (KeyError, IndexError, FileNotFoundError):
            raise HTTPException(status_code=404)

    @app.get("/api/cue/{cue_id}/comparison")
    async def cue_comparison(cue_id: str) -> JSONResponse:
        try:
            return JSONResponse(store.cue_comparison(cue_id))
        except (KeyError, StopIteration, FileNotFoundError):
            raise HTTPException(status_code=404)

    @app.get("/api/cue/{cue_id}/distribution")
    async def distribution(
        cue_id: str, token_id: str, endpoint: str = "start"
    ) -> JSONResponse:
        try:
            return JSONResponse(store.endpoint_comparison(cue_id, token_id, endpoint))
        except (KeyError, IndexError, StopIteration, FileNotFoundError):
            raise HTTPException(status_code=404)
        except ValueError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc

    @app.get("/plot/{cue_id}/{placement_id}")
    async def plot(cue_id: str, placement_id: str, full: bool = False) -> Response:
        request_row = next(
            (
                row for row in store.requests_for(cue_id)
                if row["placement_id"] == placement_id
            ),
            None,
        )
        if request_row is None:
            raise HTTPException(status_code=404)
        try:
            path = await run_in_threadpool(
                render_plot,
                store.root,
                str(request_row["request_id"]),
                full_prompt=full,
            )
        except FileNotFoundError:
            raise HTTPException(status_code=404)
        except RuntimeError as exc:
            raise HTTPException(status_code=507, detail=str(exc)) from exc
        return Response(path.read_bytes(), media_type="image/png")

    @app.get("/clip/{cue_id}/{candidate_id}")
    async def clip(cue_id: str, candidate_id: str) -> Response:
        try:
            path = clips.materialize(
                sample=store.sample(cue_id),
                requests=store.requests_for(cue_id),
                candidate_id=candidate_id,
            )
        except (FileNotFoundError, KeyError):
            raise HTTPException(status_code=404)
        except RuntimeError as exc:
            raise HTTPException(status_code=502, detail=str(exc)) from exc
        return Response(path.read_bytes(), media_type="audio/mpeg")

    @app.get("/clip/{cue_id}/{candidate_id}/token")
    async def token_clip(cue_id: str, candidate_id: str, token_id: str) -> Response:
        try:
            path = clips.materialize_token(
                sample=store.sample(cue_id),
                requests=store.requests_for(cue_id),
                candidate_id=candidate_id,
                token_id=token_id,
            )
        except (FileNotFoundError, KeyError):
            raise HTTPException(status_code=404)
        except RuntimeError as exc:
            raise HTTPException(status_code=502, detail=str(exc)) from exc
        return Response(path.read_bytes(), media_type="audio/mpeg")

    @app.get("/clip/{cue_id}/audition/source-window")
    async def source_window(cue_id: str, start_s: float) -> Response:
        try:
            path = clips.materialize_source_window(
                sample=store.sample(cue_id), start_s=start_s
            )
        except (FileNotFoundError, KeyError):
            raise HTTPException(status_code=404)
        except ValueError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc
        except RuntimeError as exc:
            raise HTTPException(status_code=502, detail=str(exc)) from exc
        return Response(path.read_bytes(), media_type="audio/mpeg")

    @app.post("/cue/{cue_id}/judgment")
    async def judgment(cue_id: str, request: Request) -> RedirectResponse:
        fields = {key: values[-1] for key, values in parse_qs((await request.body()).decode()).items()}
        try:
            store.save_judgment(cue_id, fields)
        except (ValueError, StopIteration) as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc
        return RedirectResponse(f"{base_path}/cue/{quote(cue_id)}", status_code=303)

    return app


def _page(title: str, body: str) -> str:
    return f"""<!doctype html><html><head><meta charset="utf-8"><meta name="viewport" content="width=device-width">
    <title>{escape(title)} · Qwen Alignment Lab</title><link rel="stylesheet" href="/static/workbench.css"></head>
    <body><div class="shell"><header><h1>QWEN ALIGNMENT LAB :: EXPERIMENTAL</h1><p>distribution review control panel</p></header>
    <div class="warning">DISPOSABLE RESEARCH WORKBENCH · TRUSTED DEV NETWORK ONLY · NO AUTH · NO STABLE CONTRACT</div>
    <main><div class="category">{escape(title)}</div>{body}</main><footer>Powered by questionable CSS and input-pinned artifacts.</footer></div>
    <script src="/static/outliers.js"></script><script src="/static/uncertainty.js"></script>
    <script src="/static/workbench.js"></script>
    <script src="/static/cue-audio.js"></script>
    <script src="/static/source-window.js"></script></body></html>"""


def _options(selected: str, values: list[str]) -> str:
    return "".join(f'<option value="{escape(value)}" {"selected" if value == selected else ""}>{escape(value)}</option>' for value in values)


def _labeled_options(selected: str, values: list[tuple[str, str]]) -> str:
    return "".join(
        f'<option value="{escape(value)}" {"selected" if value == selected else ""}>{escape(label)}</option>'
        for value, label in values
    )


def _clock(seconds: float) -> str:
    minutes, remainder = divmod(seconds, 60)
    return f"{int(minutes):02d}:{remainder:06.3f}"


def _judgment_form(cue_id: str, requests: list[dict], *, base_path: str = "") -> str:
    placement_options = "".join(
        f'<option value="{escape(str(row["placement_id"]))}">Placement {ordinal} '
        f'({escape(str(row["placement_id"]).upper())})</option>'
        for ordinal, row in enumerate(requests, 1)
    )
    return f"""<form class="judgment" method="post" action="{base_path}/cue/{quote(cue_id)}/judgment"><h3>Human-first judgment</h3>
    <p>Judge whether the five placements return one stable episode timing. “Preferred placement”
    means the crop position whose prediction is most plausible after listening; abstain if the
    placements agree or none is trustworthy.</p>
    {_radio('timing_stability', ['one_clear_timing', 'competing_timings', 'no_stable_timing', 'cannot_assess'])}
    {_radio('crop_edge_attraction', ['present', 'absent', 'uncertain'])}
    {_radio('start_end_plausibility', ['plausible', 'implausible', 'mixed', 'uncertain'])}
    {_radio('full_rows_added_distinction', ['yes', 'no', 'uncertain'])}
    <label>Preferred placement <select name="preferred_placement"><option value="">abstain</option>{placement_options}</select></label>
    <label>Diagnostic <textarea name="diagnostic" maxlength="800" required></textarea></label><button>Save judgment</button></form>"""


def _radio(name: str, values: list[str]) -> str:
    return f'<fieldset><legend>{escape(name.replace("_", " "))}</legend>' + " ".join(f'<label><input required type="radio" name="{name}" value="{value}">{value.replace("_", " ")}</label>' for value in values) + "</fieldset>"
