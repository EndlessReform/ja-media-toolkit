"""Dynamic dispatch to the campaign currently selected in the lab UI."""

from __future__ import annotations

from pathlib import Path
from typing import Any, Protocol

from fastapi import FastAPI
from fastapi.responses import RedirectResponse

from .web import create_workbench


class ReviewController(Protocol):
    active: Path | None


class ActiveReviewApp:
    """Dispatch `/review` to the currently selected immutable campaign."""

    def __init__(self, controller: ReviewController) -> None:
        self.controller = controller
        self._path: Path | None = None
        self._app: FastAPI | None = None

    async def __call__(self, scope: dict[str, Any], receive: Any, send: Any) -> None:
        campaign = self.controller.active
        if campaign is None:
            await RedirectResponse("/lab", status_code=303)(scope, receive, send)
            return
        if campaign != self._path:
            self._path = campaign
            self._app = create_workbench(campaign, base_path="/review")
        assert self._app is not None
        await self._app(scope, receive, send)
