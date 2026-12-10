"""Direct HTTP Cohere forced-alignment runner, S3 marker cache, and residual scorer."""

from __future__ import annotations

from collections.abc import Iterator, Sequence
from concurrent.futures import ThreadPoolExecutor, as_completed
from dataclasses import asdict
import json
import time

from ja_media_core.kitsunekko import KitsunekkoSubtitlesClient
from ja_media_data.products.forced_alignment.candidates import select_best_candidate
from ja_media_data.products.forced_alignment.client import (
    AlignmentAdapterClient,
    CohereHttpAdapterClient,
    ResidualSummary,
    align_segmented_fallback,
    score_alignment_residuals,
)
from ja_media_data.products.forced_alignment.models import (
    CanonicalEpisodeSource,
    CompiledForcedAlignmentBatch,
    FORCED_ALIGNMENT_RECIPE_VERSION,
    ForcedAlignmentCueRow,
    ForcedAlignmentEpisodeRow,
)
from ja_media_data.products.identities import fingerprint
from ja_media_data.workers.marker_store import MarkerStore

__all__ = [
    "AlignmentAdapterClient",
    "CohereHttpAdapterClient",
    "ResidualSummary",
    "align_episodes_in_checkpoints",
    "score_alignment_residuals",
]


def align_episodes_in_checkpoints(
    sources: Sequence[CanonicalEpisodeSource],
    *,
    aligner: AlignmentAdapterClient,
    kitsunekko: KitsunekkoSubtitlesClient,
    markers: MarkerStore | None = None,
    recipe_version: str = FORCED_ALIGNMENT_RECIPE_VERSION,
    concurrency: int = 3,
    checkpoint_size: int = 500,
) -> Iterator[CompiledForcedAlignmentBatch]:
    """Align canonical episodes with ``bsz=1`` pipelining and yield checkpoint batches."""

    if checkpoint_size < 1:
        raise ValueError("checkpoint_size must be >= 1")
    marker_subprefix = f"forced-alignment/{recipe_version}"
    existing_markers = markers.list_keys(marker_subprefix) if markers is not None else set()

    batch_episodes: list[ForcedAlignmentEpisodeRow] = []
    batch_cues: list[ForcedAlignmentCueRow] = []

    with ThreadPoolExecutor(max_workers=max(1, concurrency)) as pool:
        futures = {
            pool.submit(
                _process_one,
                source,
                aligner=aligner,
                kitsunekko=kitsunekko,
                markers=markers,
                marker_subprefix=marker_subprefix,
                existing_markers=existing_markers,
                recipe_version=recipe_version,
            ): source
            for source in sources
        }
        for fut in as_completed(futures):
            ep_row, cue_rows = fut.result()
            batch_episodes.append(ep_row)
            batch_cues.extend(cue_rows)
            if len(batch_episodes) >= checkpoint_size:
                yield _freeze_batch(batch_episodes, batch_cues, recipe_version)
                batch_episodes.clear()
                batch_cues.clear()

    if batch_episodes:
        yield _freeze_batch(batch_episodes, batch_cues, recipe_version)


def _process_one(
    source: CanonicalEpisodeSource,
    *,
    aligner: AlignmentAdapterClient,
    kitsunekko: KitsunekkoSubtitlesClient,
    markers: MarkerStore | None,
    marker_subprefix: str,
    existing_markers: set[str],
    recipe_version: str,
) -> tuple[ForcedAlignmentEpisodeRow, list[ForcedAlignmentCueRow]]:
    t0 = time.monotonic()
    marker_key = (
        f"{markers.prefix}/{marker_subprefix}/{source.canonical_id}_{source.input_fingerprint[:16]}.json"
        if markers is not None
        else None
    )
    if markers is not None and marker_key in existing_markers:
        cached = markers.read_text(marker_key)
        if cached is not None:
            return _decode_marker(cached)

    try:
        audio_sha256, audio_duration_s = aligner.cache_audio(
            bucket=source.audio_object_bucket,
            key=source.audio_object_key,
            codec=source.audio_codec,
        )
    except Exception as exc:  # noqa: BLE001
        return _failed_episode(source, recipe_version, f"audio_cache_error:{type(exc).__name__}", time.monotonic() - t0), []

    outcome = select_best_candidate(
        client=kitsunekko,
        anilist_id=int(source.series_id),
        episode_number=int(source.episode),
        audio_duration_s=audio_duration_s,
    )
    if outcome.candidate is None:
        row = ForcedAlignmentEpisodeRow(
            canonical_id=source.canonical_id,
            namespace=source.namespace,
            series_id=source.series_id,
            episode=source.episode,
            audio_capture_id=source.audio_capture_id,
            audio_sha256=audio_sha256,
            audio_duration_s=round(audio_duration_s, 3),
            subtitle_id=None,
            subtitle_sha256=None,
            source_ext=None,
            candidate_rank=None,
            status="no_usable_subtitle",
            reason=outcome.reason,
            local_mad_s=None,
            local_inlier_ratio_1s=None,
            median_offset_s=None,
            span_ratio=None,
            cue_count=0,
            dropped_style_cues=0,
            wall_s=round(time.monotonic() - t0, 3),
            marker_key=marker_key,
            input_fingerprint=source.input_fingerprint,
            recipe_version=recipe_version,
        )
        _save_marker(markers, marker_key, row, [])
        return row, []

    cand = outcome.candidate
    try:
        aligned = aligner.align_episode(
            audio_id=audio_sha256,
            duration_s=audio_duration_s,
            cues=cand.cues,
        )
    except Exception as exc:  # noqa: BLE001
        return _failed_episode(
            source,
            recipe_version,
            f"align_error:{type(exc).__name__}",
            time.monotonic() - t0,
            audio_sha256=audio_sha256,
            audio_duration_s=audio_duration_s,
        ), []

    source_starts = [c.source_start_s for c in cand.cues]
    scores = score_alignment_residuals(source_starts, [a[0] for a in aligned])
    accepted = _is_accepted(scores)
    reason = "ok"

    if not accepted:
        # Use a safe offset hint from Pass-1 only if Pass-1 wasn't a huge runaway
        hint = scores.median_offset_s if abs(scores.median_offset_s) <= 120.0 else 0.0
        try:
            seg_aligned = align_segmented_fallback(
                aligner=aligner,
                audio_id=audio_sha256,
                audio_duration_s=audio_duration_s,
                cues=cand.cues,
                offset_hint_s=hint,
            )
            seg_scores = score_alignment_residuals(source_starts, [a[0] for a in seg_aligned])
            if (
                seg_scores.local_inlier_ratio_1s > scores.local_inlier_ratio_1s
                or (
                    seg_scores.local_inlier_ratio_1s == scores.local_inlier_ratio_1s
                    and seg_scores.local_mad_s < scores.local_mad_s
                )
            ):
                aligned = seg_aligned
                scores = seg_scores
                accepted = _is_accepted(scores)
                reason = "ok_segmented_fallback" if accepted else f"fallback_residual(mad={scores.local_mad_s:.2f}s,run={scores.max_contiguous_outlier_run})"
            else:
                reason = f"high_local_residual(mad={scores.local_mad_s:.2f}s,run={scores.max_contiguous_outlier_run})"
        except Exception:  # noqa: BLE001
            reason = f"high_local_residual(mad={scores.local_mad_s:.2f}s,run={scores.max_contiguous_outlier_run})"

    cue_rows = [
        ForcedAlignmentCueRow(
            canonical_id=source.canonical_id,
            recipe_version=recipe_version,
            cue_index=cue.cue_index,
            source_index=cue.source_index,
            source_start_s=round(cue.source_start_s, 3),
            source_end_s=round(cue.source_end_s, 3),
            aligned_start_s=round(a_start, 3),
            aligned_end_s=round(a_end, 3),
            delta_start_s=round(a_start - cue.source_start_s, 3),
            local_residual_s=residual,
            display_text=cue.display_text,
            alignment_text=cue.alignment_text,
            flags=",".join(cue.flags),
        )
        for cue, (a_start, a_end), residual in zip(
            cand.cues, aligned, scores.per_cue_residuals, strict=True
        )
    ]
    ep_row = ForcedAlignmentEpisodeRow(
        canonical_id=source.canonical_id,
        namespace=source.namespace,
        series_id=source.series_id,
        episode=source.episode,
        audio_capture_id=source.audio_capture_id,
        audio_sha256=audio_sha256,
        audio_duration_s=round(audio_duration_s, 3),
        subtitle_id=cand.subtitle_id,
        subtitle_sha256=cand.subtitle_sha256,
        source_ext=cand.source_ext,
        candidate_rank=cand.candidate_rank,
        status="accepted" if accepted else "needs_fallback",
        reason=reason,
        local_mad_s=scores.local_mad_s,
        local_inlier_ratio_1s=scores.local_inlier_ratio_1s,
        median_offset_s=scores.median_offset_s,
        span_ratio=cand.span_ratio,
        cue_count=len(cue_rows),
        dropped_style_cues=cand.dropped_style_cues,
        wall_s=round(time.monotonic() - t0, 3),
        marker_key=marker_key,
        input_fingerprint=source.input_fingerprint,
        recipe_version=recipe_version,
    )
    _save_marker(markers, marker_key, ep_row, cue_rows)
    return ep_row, cue_rows


def _is_accepted(scores: ResidualSummary) -> bool:
    return (
        scores.local_mad_s <= 0.35
        and scores.local_inlier_ratio_1s >= 0.85
        and scores.max_contiguous_outlier_run < 8
    )


def _failed_episode(
    source: CanonicalEpisodeSource,
    recipe_version: str,
    reason: str,
    wall_s: float,
    *,
    audio_sha256: str = "",
    audio_duration_s: float | None = None,
) -> ForcedAlignmentEpisodeRow:
    return ForcedAlignmentEpisodeRow(
        canonical_id=source.canonical_id,
        namespace=source.namespace,
        series_id=source.series_id,
        episode=source.episode,
        audio_capture_id=source.audio_capture_id,
        audio_sha256=audio_sha256,
        audio_duration_s=round(audio_duration_s, 3) if audio_duration_s else None,
        subtitle_id=None,
        subtitle_sha256=None,
        source_ext=None,
        candidate_rank=None,
        status="failed",
        reason=reason[:200],
        local_mad_s=None,
        local_inlier_ratio_1s=None,
        median_offset_s=None,
        span_ratio=None,
        cue_count=0,
        dropped_style_cues=0,
        wall_s=round(wall_s, 3),
        marker_key=None,
        input_fingerprint=source.input_fingerprint,
        recipe_version=recipe_version,
    )


def _save_marker(
    markers: MarkerStore | None,
    key: str | None,
    ep: ForcedAlignmentEpisodeRow,
    cues: list[ForcedAlignmentCueRow],
) -> None:
    if markers is None or key is None:
        return
    body = json.dumps(
        {"episode": asdict(ep), "cues": [asdict(c) for c in cues]},
        ensure_ascii=False,
    )
    markers.write_text(key, body)


def _decode_marker(body: str) -> tuple[ForcedAlignmentEpisodeRow, list[ForcedAlignmentCueRow]]:
    payload = json.loads(body)
    ep = ForcedAlignmentEpisodeRow(**payload["episode"])
    cues = [ForcedAlignmentCueRow(**c) for c in payload["cues"]]
    return ep, cues


def _freeze_batch(
    episodes: list[ForcedAlignmentEpisodeRow],
    cues: list[ForcedAlignmentCueRow],
    recipe_version: str,
) -> CompiledForcedAlignmentBatch:
    ordered_eps = tuple(sorted(episodes, key=lambda e: e.canonical_id))
    ordered_cues = tuple(sorted(cues, key=lambda c: (c.canonical_id, c.cue_index)))
    fp = fingerprint(
        recipe_version,
        [(e.canonical_id, e.input_fingerprint, e.status, e.cue_count) for e in ordered_eps],
    )
    return CompiledForcedAlignmentBatch(ordered_eps, ordered_cues, fp)
