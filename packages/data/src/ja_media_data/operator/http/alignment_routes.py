"""Corpus-grain forced-alignment review routes, clip streaming, and SRT export."""

from __future__ import annotations

from pathlib import Path

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from fastapi.responses import HTMLResponse, PlainTextResponse, Response
from fastapi.templating import Jinja2Templates

from ja_media_core.transcripts import SubtitleCue, format_srt
from ja_media_data.operator.alignment_queries import (
    get_alignment_episode,
    list_alignment_episodes,
    render_episode_clip_mp3,
)
from ja_media_data.operator.application import OperatorApplication
from ja_media_data.operator.http.dependencies import get_application


templates = Jinja2Templates(directory=str(Path(__file__).parent / "templates"))
router = APIRouter(prefix="/operator/alignments", tags=["operator-alignments"])


@router.get("", response_class=HTMLResponse)
def alignments_index(
    request: Request,
    status: str = Query(default="all"),
    series_id: str = Query(default=""),
    source_ext: str = Query(default="all"),
    sort: str = Query(default="mad_desc"),
    limit: int = Query(default=200, ge=1, le=1000),
    application: OperatorApplication = Depends(get_application),
) -> HTMLResponse:
    summary, episodes = list_alignment_episodes(
        application.repository.connection,
        status=status,
        series_id=series_id or None,
        source_ext=source_ext,
        sort=sort,
        limit=limit,
    )
    return templates.TemplateResponse(
        request,
        "alignments.html",
        {
            "summary": summary,
            "episodes": episodes,
            "filters": {
                "status": status,
                "series_id": series_id,
                "source_ext": source_ext,
                "sort": sort,
                "limit": limit,
            },
        },
    )


@router.get("/{canonical_id}", response_class=HTMLResponse)
def alignment_episode_detail(
    request: Request,
    canonical_id: str,
    outliers_only: bool = Query(default=False),
    application: OperatorApplication = Depends(get_application),
) -> HTMLResponse:
    detail = get_alignment_episode(
        application.repository.connection,
        canonical_id,
        outliers_only=outliers_only,
    )
    if detail is None:
        raise HTTPException(status_code=404, detail=f"alignment not found: {canonical_id}")
    return templates.TemplateResponse(
        request,
        "alignment_episode.html",
        {
            "detail": detail,
            "outliers_only": outliers_only,
        },
    )


@router.get("/{canonical_id}/clip")
def alignment_episode_clip(
    canonical_id: str,
    start_s: float = Query(ge=0.0),
    end_s: float = Query(gt=0.0),
    pad_s: float = Query(default=0.0, ge=0.0, le=2.0),
    application: OperatorApplication = Depends(get_application),
) -> Response:
    detail = get_alignment_episode(application.repository.connection, canonical_id)
    if detail is None or not detail.audio_object_key:
        raise HTTPException(status_code=404, detail="episode audio locator not found")
    try:
        mp3 = render_episode_clip_mp3(
            audio_object_key=detail.audio_object_key,
            audio_sha256=detail.episode.audio_sha256,
            audio_codec=detail.audio_codec,
            start_s=start_s,
            end_s=max(start_s + 0.2, end_s),
            pad_s=pad_s,
        )
    except Exception as exc:  # noqa: BLE001
        raise HTTPException(status_code=502, detail=f"clip render failed: {exc}") from exc
    return Response(content=mp3, media_type="audio/mpeg")


@router.get("/{canonical_id}/srt", response_class=PlainTextResponse)
def alignment_episode_srt(
    canonical_id: str,
    application: OperatorApplication = Depends(get_application),
) -> PlainTextResponse:
    detail = get_alignment_episode(application.repository.connection, canonical_id)
    if detail is None:
        raise HTTPException(status_code=404, detail=f"alignment not found: {canonical_id}")
    cues = [
        SubtitleCue(
            source_path=None,
            index=c.cue_index,
            start_s=c.aligned_start_s,
            end_s=max(c.aligned_start_s + 0.05, c.aligned_end_s),
            text=c.display_text,
        )
        for c in detail.cues
    ]
    filename = f"anilist-{detail.episode.series_id}-e{detail.episode.episode}-aligned.srt"
    return PlainTextResponse(
        content=format_srt(cues),
        headers={"Content-Disposition": f'attachment; filename="{filename}"'},
    )
