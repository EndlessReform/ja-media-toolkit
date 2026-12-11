"""CTC forward-backward endpoint posterior distributions for Cohere Transcribe 2.0.

Cohere Transcribe 2.0's encoder layer-8 alignment head emits CTC frame logits
at an 80 ms frame step (identical to Qwen3-ForcedAligner's 80 ms timestamp
grid). While ``align_word_timestamps`` extracts a single Viterbi path (and
refines word borders to 10 ms via layer 24), running exact CTC forward-backward
over the same CTC log-probabilities yields true sequence-conditioned marginal
distributions ``P(start_frame = t | audio, text)`` and
``P(end_frame = t | audio, text)`` for every CTC label.

Because every valid CTC alignment enters and exits each label state exactly
once, both start and end marginals sum to 1.0 over time by construction.
"""

from __future__ import annotations

import base64
from collections.abc import Sequence
from typing import Any
import zlib

import numpy as np

from span_mapping import MappedTokenTiming

TIMESTAMP_CLASSES = 5000
TIMESTAMP_STEP_MS = 80.0
_NEG_INF = -1e30


def ctc_label_endpoint_posteriors(
    log_probs: np.ndarray,
    labels: Sequence[int],
    *,
    blank_id: int,
    frame_start_s: Sequence[float] | None = None,
    frame_step_s: float = TIMESTAMP_STEP_MS / 1000.0,
    num_classes: int = TIMESTAMP_CLASSES,
) -> tuple[np.ndarray, np.ndarray]:
    """Compute exact CTC start and end time posteriors for each label.

    Args:
        log_probs: 2D array of shape ``(T, V)`` containing per-frame log
            probabilities over the CTC vocabulary (including ``blank_id``).
        labels: Sequence of ``L`` non-blank CTC label IDs.
        blank_id: CTC blank class index.
        frame_start_s: Optional start time in seconds of each frame ``0..T-1``.
            Defaults to ``t * frame_step_s``.
        frame_step_s: Nominal duration of one frame in seconds (0.08 s for
            Cohere's 80 ms encoder frames).
        num_classes: Output timestamp bin count (default 5000 at 80 ms = 400 s).

    Returns:
        Tuple ``(start_probs, end_probs)``, each float32 of shape
        ``(len(labels), num_classes)``, with every row summing to 1.0.
    """

    label_list = [int(label) for label in labels]
    label_count = len(label_list)
    if label_count == 0:
        empty = np.zeros((0, num_classes), dtype=np.float32)
        return empty, empty

    lp = np.asarray(log_probs, dtype=np.float64)
    if lp.ndim != 2 or lp.shape[0] == 0:
        raise ValueError(f"log_probs must be non-empty 2D, got {lp.shape}")

    num_frames = lp.shape[0]
    if frame_start_s is None:
        starts = np.arange(num_frames, dtype=np.float64) * frame_step_s
    else:
        starts = np.asarray(frame_start_s, dtype=np.float64)
        if len(starts) != num_frames:
            raise ValueError("frame_start_s length must match log_probs frames")

    repeats = sum(
        left == right for left, right in zip(label_list, label_list[1:])
    )
    min_frames = label_count + repeats
    effective_step_s = frame_step_s
    if num_frames < min_frames:
        if num_frames * 2 >= min_frames:
            lp = np.repeat(lp, 2, axis=0)
            half = frame_step_s / 2.0
            starts = np.repeat(starts, 2) + np.tile(
                np.array([0.0, half], dtype=np.float64), num_frames
            )
            effective_step_s = half
        else:
            pad_count = min_frames - num_frames
            last_start = float(starts[-1]) if len(starts) else 0.0
            pad_lp = np.zeros((pad_count, lp.shape[1]), dtype=np.float64)
            lp = np.concatenate([lp, pad_lp], axis=0)
            pad_starts = last_start + effective_step_s * np.arange(
                1, pad_count + 1, dtype=np.float64
            )
            starts = np.concatenate([starts, pad_starts])

    total_frames = lp.shape[0]
    state_count = 2 * label_count + 1
    state_ids = np.full(state_count, int(blank_id), dtype=np.int64)
    state_ids[1::2] = np.asarray(label_list, dtype=np.int64)

    emit = lp[:, state_ids]  # (T, U)
    can_skip = np.zeros(state_count, dtype=bool)
    for idx in range(3, state_count, 2):
        if state_ids[idx] != state_ids[idx - 2]:
            can_skip[idx] = True

    can_skip_fwd = np.zeros(state_count, dtype=bool)
    for idx in range(1, state_count - 2, 2):
        if state_ids[idx] != state_ids[idx + 2]:
            can_skip_fwd[idx] = True

    alpha = np.full((total_frames, state_count), _NEG_INF, dtype=np.float64)
    alpha[0, 0] = emit[0, 0]
    alpha[0, 1] = emit[0, 1]
    for t in range(1, total_frames):
        prev = alpha[t - 1]
        acc = prev.copy()
        acc[1:] = np.logaddexp(acc[1:], prev[:-1])
        skip_vals = np.full(state_count, _NEG_INF, dtype=np.float64)
        skip_vals[2:] = prev[:-2]
        acc = np.where(can_skip, np.logaddexp(acc, skip_vals), acc)
        alpha[t] = acc + emit[t]

    log_z = float(np.logaddexp(alpha[-1, -1], alpha[-1, -2]))
    if not np.isfinite(log_z) or log_z <= _NEG_INF / 2:
        raise RuntimeError("CTC forward-backward produced a non-finite normalizer")

    beta = np.full((total_frames, state_count), _NEG_INF, dtype=np.float64)
    beta[-1, -1] = 0.0
    beta[-1, -2] = 0.0
    for t in range(total_frames - 2, -1, -1):
        nxt = emit[t + 1] + beta[t + 1]
        acc = nxt.copy()
        acc[:-1] = np.logaddexp(acc[:-1], nxt[1:])
        skip_vals = np.full(state_count, _NEG_INF, dtype=np.float64)
        skip_vals[:-2] = nxt[2:]
        acc = np.where(can_skip_fwd, np.logaddexp(acc, skip_vals), acc)
        beta[t] = acc

    label_states = np.arange(1, state_count, 2)  # length L
    label_can_skip = can_skip[label_states]
    label_can_skip_fwd = can_skip_fwd[label_states]

    # Exact entry probabilities: P(enter state s = 2k+1 at frame t)
    log_enter = np.full((total_frames, label_count), _NEG_INF, dtype=np.float64)
    log_enter[0, 0] = 0.0
    if total_frames > 1:
        enter_from_blank = alpha[:-1, label_states - 1]
        enter_from_prev_label = np.full_like(enter_from_blank, _NEG_INF)
        if label_count > 1:
            enter_from_prev_label[:, 1:] = alpha[:-1, label_states[1:] - 2]
        log_enter[1:] = np.where(
            label_can_skip[None, :],
            np.logaddexp(enter_from_blank, enter_from_prev_label),
            enter_from_blank,
        )
    p_start_frames = np.exp(
        np.clip(log_enter + emit[:, label_states] + beta[:, label_states] - log_z, -700.0, 0.0)
    )

    # Exact exit probabilities: P(exit state s = 2k+1 after frame t)
    log_exit = np.full((total_frames, label_count), _NEG_INF, dtype=np.float64)
    log_exit[-1, -1] = 0.0
    if total_frames > 1:
        nxt_emit_beta = emit[1:] + beta[1:]
        exit_to_blank = nxt_emit_beta[:, label_states + 1]
        exit_to_next_label = np.full_like(exit_to_blank, _NEG_INF)
        if label_count > 1:
            exit_to_next_label[:, :-1] = nxt_emit_beta[:, label_states[:-1] + 2]
        log_exit[:-1] = np.where(
            label_can_skip_fwd[None, :],
            np.logaddexp(exit_to_blank, exit_to_next_label),
            exit_to_blank,
        )
    p_end_frames = np.exp(
        np.clip(alpha[:, label_states] + log_exit - log_z, -700.0, 0.0)
    )

    step_s = TIMESTAMP_STEP_MS / 1000.0
    start_bins = np.clip(np.rint(starts / step_s).astype(np.int64), 0, num_classes - 1)
    end_bins = np.clip(
        np.rint((starts + effective_step_s) / step_s).astype(np.int64),
        0,
        num_classes - 1,
    )

    start_probs = _project_to_bins(p_start_frames.T, start_bins, num_classes)
    end_probs = _project_to_bins(p_end_frames.T, end_bins, num_classes)
    return start_probs, end_probs


def map_posteriors_to_tokens(
    *,
    mapped_timings: Sequence[MappedTokenTiming],
    words: Sequence[tuple[str, Sequence[int]]],
    label_start_probs: np.ndarray,
    label_end_probs: np.ndarray,
    step_ms: float = TIMESTAMP_STEP_MS,
    num_classes: int = TIMESTAMP_CLASSES,
) -> np.ndarray:
    """Project per-label CTC posteriors onto ``(2 * len(tokens), num_classes)`` fp16 rows.

    Each caller token produces two rows: ``row 2*i`` for its start endpoint and
    ``row 2*i + 1`` for its end endpoint. Dropped punctuation-only tokens that
    have no CTC labels receive a point-mass row at their fallback anchor time.
    """

    timeable_label_ranges: list[tuple[int, int]] = []
    cursor = 0
    for _word, word_labels in words:
        count = len(word_labels)
        if count > 0:
            timeable_label_ranges.append((cursor, cursor + count - 1))
            cursor += count

    rows = np.zeros((len(mapped_timings) * 2, num_classes), dtype=np.float32)
    step_s = step_ms / 1000.0
    for index, timing in enumerate(mapped_timings):
        start_row = index * 2
        end_row = start_row + 1
        if (
            not timing.cohere_dropped
            and timing.first_chunk_index is not None
            and timing.last_chunk_index is not None
            and timing.last_chunk_index < len(timeable_label_ranges)
        ):
            first_label = timeable_label_ranges[timing.first_chunk_index][0]
            last_label = timeable_label_ranges[timing.last_chunk_index][1]
            rows[start_row] = label_start_probs[first_label]
            rows[end_row] = label_end_probs[last_label]
        else:
            start_bin = int(np.clip(round(timing.start_s / step_s), 0, num_classes - 1))
            end_bin = int(np.clip(round(timing.end_s / step_s), 0, num_classes - 1))
            rows[start_row, start_bin] = 1.0
            rows[end_row, end_bin] = 1.0
    return rows.astype("<f2")


def _project_to_bins(
    probs: np.ndarray, bins: np.ndarray, num_classes: int
) -> np.ndarray:
    out = np.zeros((probs.shape[0], num_classes), dtype=np.float64)
    for frame_idx, bin_idx in enumerate(bins):
        out[:, bin_idx] += probs[:, frame_idx]
    sums = out.sum(axis=1, keepdims=True)
    out = np.divide(out, sums, out=out, where=sums > 0)
    return out.astype(np.float32)


def extract_cohere_distributions(
    *,
    processor: Any,
    alignment_logits: Any,
    attention_mask: Any,
    words: Sequence[tuple[str, Sequence[int]]],
    labels: Sequence[int],
    mapped_timings: Sequence[MappedTokenTiming],
    num_classes: int = TIMESTAMP_CLASSES,
) -> np.ndarray:
    """Build ``(2 * len(tokens), num_classes)`` fp16 posteriors from Cohere logits."""

    subsampling = int(processor.subsampling_factor)
    hop_duration = (
        float(processor.feature_extractor.hop_length)
        / float(processor.feature_extractor.sampling_rate)
    )
    blank_id = int(
        processor.alignment_tokenizer.convert_tokens_to_ids(
            processor.word_start_token
        )
    )
    lengths = [int(x) for x in attention_mask.sum(-1).tolist()]
    num_frames = [-(-length // subsampling) for length in lengths]
    chunk_starts = np.cumsum([0, *lengths[:-1]], dtype=np.float64)
    frame_start_s = np.concatenate(
        [
            (start + subsampling * np.arange(count, dtype=np.float64)) * hop_duration
            for start, count in zip(chunk_starts, num_frames, strict=True)
        ]
    )
    wt_logits = alignment_logits.word_timestamp_logits
    log_prob_chunks = [
        wt_logits[row, :count].detach().float().log_softmax(-1).cpu().numpy()
        for row, count in enumerate(num_frames)
    ]
    concat_log_probs = np.concatenate(log_prob_chunks, axis=0)
    start_probs, end_probs = ctc_label_endpoint_posteriors(
        concat_log_probs,
        labels,
        blank_id=blank_id,
        frame_start_s=frame_start_s,
        frame_step_s=subsampling * hop_duration,
        num_classes=num_classes,
    )
    return map_posteriors_to_tokens(
        mapped_timings=mapped_timings,
        words=words,
        label_start_probs=start_probs,
        label_end_probs=end_probs,
        step_ms=TIMESTAMP_STEP_MS,
        num_classes=num_classes,
    )


def encode_rows_fp16_zlib(rows: np.ndarray) -> str:
    """Zlib-compress little-endian float16 rows into a compact base64 string."""

    raw = np.asarray(rows, dtype="<f2").tobytes(order="C")
    return base64.b64encode(zlib.compress(raw, level=1)).decode("ascii")
