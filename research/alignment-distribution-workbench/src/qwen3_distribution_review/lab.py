"""UI-owned discovery, capture, rendering, and review orchestration."""

from __future__ import annotations

from pathlib import Path

from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse
from fastapi.staticfiles import StaticFiles

from .catalog import PreparedCase
from .lab_pages import fields, index_body, page, progress_body
from .lab_controller import ActiveReviewApp, LabController


def create_lab(
    *,
    source_roots: list[Path],
    campaign_root: Path,
    adapter_url: str,
    concurrency: int = 32,
    repo_root: Path | None = None,
    cases_path: Path | None = None,
    data_config: Path | None = None,
    demucs_base_url: str = "http://127.0.0.1:8000",
    audio_cache_root: Path | None = None,
    audio_sources: list[PreparedCase] | None = None,
) -> FastAPI:
    """Create the trusted-LAN control plane for the whole experiment flow."""

    repository = (repo_root or Path.cwd().parents[1]).resolve()
    controller = LabController(
        source_roots,
        campaign_root,
        adapter_url,
        concurrency,
        repo_root=repository,
        cases_path=cases_path
        or repository / "research" / "forced-alignment-retiming" / "cases.toml",
        data_config=data_config
        or repository / "packages" / "data" / "config.local.toml",
        demucs_base_url=demucs_base_url,
        audio_cache_root=audio_cache_root,
        audio_sources=audio_sources,
    )
    app = FastAPI(title="Experimental distribution lab", version="0.0.1")
    app.state.controller = controller
    app.mount("/static", StaticFiles(directory=Path(__file__).parent / "static"), name="static")
    app.mount("/review", ActiveReviewApp(controller))

    @app.get("/", include_in_schema=False)
    async def root() -> RedirectResponse:
        return RedirectResponse("/lab")

    @app.get("/lab", response_class=HTMLResponse)
    async def index() -> str:
        return page("Experiment control panel", index_body(controller))

    @app.post("/lab/start")
    async def start(request: Request) -> RedirectResponse:
        submitted = fields(await request.body())
        try:
            count = int(submitted.get("sample_count", "100"))
            if count not in {20, 50, 100, 120}:
                raise ValueError("choose one of the bounded cohort sizes")
            campaign_id = controller.start(
                submitted["source_key"],
                submitted["case_name"],
                count,
                demucs_vocals=submitted.get("demucs_vocals") == "on",
            )
        except (KeyError, ValueError, FileNotFoundError) as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc
        return RedirectResponse(f"/lab/run/{campaign_id}", status_code=303)

    @app.post("/lab/campaign/{campaign_id}/resume")
    async def resume(campaign_id: str) -> RedirectResponse:
        try:
            controller.resume(campaign_id)
        except (ValueError, FileNotFoundError) as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        return RedirectResponse(f"/lab/run/{campaign_id}", status_code=303)

    @app.post("/lab/campaign/{campaign_id}/open")
    async def activate(campaign_id: str) -> RedirectResponse:
        try:
            controller.activate(campaign_id)
        except (ValueError, FileNotFoundError) as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        return RedirectResponse("/review/", status_code=303)

    @app.get("/lab/run/{campaign_id}", response_class=HTMLResponse)
    async def progress(campaign_id: str) -> str:
        try:
            status = controller.status(campaign_id)
        except (ValueError, FileNotFoundError, StopIteration) as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        return page("Preparing review material", progress_body(campaign_id, status))

    @app.get("/lab/api/run/{campaign_id}")
    async def status(campaign_id: str) -> JSONResponse:
        try:
            return JSONResponse(controller.status(campaign_id))
        except (ValueError, FileNotFoundError, StopIteration) as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc

    return app
