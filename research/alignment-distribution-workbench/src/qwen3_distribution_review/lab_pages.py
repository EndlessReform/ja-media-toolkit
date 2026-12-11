"""Server-rendered control and progress pages for the experimental lab."""

from __future__ import annotations

from html import escape
from typing import Any, Protocol
from urllib.parse import parse_qs

from .catalog import PreparedCase, discover_campaigns


class CatalogController(Protocol):
    campaign_root: Any

    def sources(self) -> list[PreparedCase]: ...


def index_body(controller: CatalogController) -> str:
    sources = controller.sources()
    choices = "".join(
        f'<option value="{escape(item.source_key)}|{escape(item.case_name)}">'
        f"{escape(item.label)} — {source_summary(item)}</option>"
        for item in sources
    )
    source_rows = "" if sources else (
        '<div class="notice bad">No prepared slices or configured real episode '
        "cohorts were found.</div>"
    )
    campaigns = discover_campaigns(controller.campaign_root)
    campaign_rows = "".join(
        f"""<tr><td>{escape(item.label)}</td><td>{item.captured_count}/{item.request_count}</td>
        <td>{item.rendered_count}</td><td>{item.reviewed_count}</td><td class="actions">
        <form method="post" action="/lab/campaign/{escape(item.campaign_id)}/open"><button>Open review</button></form>
        <form method="post" action="/lab/campaign/{escape(item.campaign_id)}/resume"><button>Resume processing</button></form></td></tr>"""
        for item in campaigns
    ) or '<tr><td colspan="5">No campaigns yet.</td></tr>'
    return f"""{source_rows}<section class="panel"><h2>Start from a real episode cohort</h2>
    <p>Select a cohort. Missing local inputs are pulled and pinned automatically before planning, capture, and rendering.</p>
    <form class="launch" method="post" action="/lab/start"><label>Annotation source<select id="source-choice" name="source">{choices}</select></label>
    <label>Cohort size<select name="sample_count"><option value="20">20 · quick look</option><option value="50">50 · broader look</option><option value="100" selected>100 · review round</option><option value="120">120 · planned campaign</option></select></label>
    <label><input type="checkbox" name="demucs_vocals"> Demucs vocals first · diverse cohort only</label>
    <button {'disabled' if not sources else ''}>Start pilot</button></form></section>
    <table class="forum"><tr><th>Existing campaign</th><th>Captured</th><th>Portable plots cached</th><th>Reviewed</th><th></th></tr>{campaign_rows}</table>"""


def source_summary(source: PreparedCase) -> str:
    if source.source_kind == "canonical-diverse-series":
        return "one episode per usable series · pulled and pinned at launch"
    if source.source_kind == "forced-aligner-cache":
        return "canonical audio already cached · pinned subtitle fetched automatically"
    priority = (
        f" · {len(source.priority_source_indexes)} reviewed crop target"
        if source.priority_source_indexes
        else ""
    )
    return f"{source.cue_count} candidate cues{priority}"


def progress_body(run_id: str, status: dict[str, Any]) -> str:
    return f"""<div id="run-progress" data-status-url="/lab/api/run/{escape(run_id)}">
    <div class="stats"><b class="run-state">{escape(status['status'])}</b> · <span class="run-message">{escape(status['message'])}</span></div>
    <div class="meter"><i style="width:{percent(status)}%"></i></div>
    <p><span class="captured">{status['captured']}</span> of {status['planned']} captures</p>
    <p class="run-action">This page updates automatically. It is safe to close and resume later.</p></div>"""


def percent(status: dict[str, Any]) -> int:
    planned = max(1, int(status["planned"]))
    return min(100, round(int(status["captured"]) / planned * 100))


def fields(body: bytes) -> dict[str, str]:
    result = {key: values[-1] for key, values in parse_qs(body.decode()).items()}
    combined = result.pop("source", "")
    if combined and "|" in combined:
        result["source_key"], result["case_name"] = combined.split("|", 1)
    return result


def page(title: str, body: str) -> str:
    return f"""<!doctype html><html><head><meta charset="utf-8"><meta name="viewport" content="width=device-width">
    <title>{escape(title)} · Qwen Alignment Lab</title><link rel="stylesheet" href="/static/workbench.css"></head>
    <body><div class="shell"><header><h1>QWEN ALIGNMENT LAB :: EXPERIMENTAL</h1><p>one questionable control panel, zero campaign-ID scavenger hunts</p></header>
    <div class="warning">DISPOSABLE RESEARCH WORKBENCH · TRUSTED DEV NETWORK ONLY · NO AUTH · NO STABLE CONTRACT</div>
    <main><div class="category">{escape(title)}</div>{body}</main><footer>Artifacts are input-pinned; this interface is not.</footer></div>
    <script src="/static/workbench.js"></script></body></html>"""
