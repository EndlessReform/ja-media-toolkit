"""Within-series OP/ED structural segment detection via Chromaprint (fpcalc -raw).

Algorithm overview:
1. Extract 32-bit Chromaprint sub-fingerprints (~8.08 frames/s, 0.1238 s hop) over
   the opening window ``[0, op_window_s]`` and ending window ``[dur - ed_window_s, dur]``.
   Opening windows read source audio directly via ``fpcalc``; ending windows stream
   11025 Hz mono PCM from ``ffmpeg`` to ``fpcalc`` stdin with zero temp files.
2. Build two 16-bit half-word inverted indices (strided by ``index_stride`` frames)
   and accumulate binned timestamp-offset votes per unordered episode pair in NumPy.
3. Verify each episode's top-K candidate peers along candidate diagonals using
   vectorized 32-bit Hamming distance and a Kadane maximum-scoring interval
   (cliff-edge detector), which cleanly rejects Next-Episode-Preview dialogue over
   recurring BGM without rolling-window forward smear.
4. Cluster matched episodes via connected components into cour-aware groups
   (``OP-1``, ``OP-2``, ``ED-1``, ``ED-2``) and take the median start/end per episode.
"""

from __future__ import annotations

from collections import Counter, defaultdict
from collections.abc import Sequence
from dataclasses import dataclass
import re
from typing import Literal

import numpy as np

from ja_media_media.chromaprint import (
    extract_chromaprint_window as extract_chromaprint_window,
    resolve_fpcalc_binary as resolve_fpcalc_binary,
)

FRAME_S: float = 1365.0 / 11025.0
WINDOW_MID_S: float = 1.11  # Midpoint of Chromaprint's ~2.23 s lookahead window

_POPCOUNT8 = np.array([bin(i).count("1") for i in range(256)], dtype=np.uint8)


@dataclass(frozen=True)
class OpedConfig:
    """Tuning parameters for within-series Chromaprint OP/ED detection."""

    op_window_s: float = 360.0
    ed_window_s: float = 270.0
    hamming_pivot: float = 8.5
    min_span_s: float = 40.0
    max_span_s: float = 135.0
    min_mean_sim: float = 0.75
    index_stride: int = 1
    delta_bin_frames: int = 4
    min_offset_votes: int = 6
    max_peers_per_episode: int = 8
    inward_trim_s: float = 0.0


@dataclass(frozen=True)
class EpisodeFingerprintInput:
    """Chromaprint window extracted for one episode."""

    episode_id: str
    episode_label: str
    window_start_s: float
    fingerprint: np.ndarray  # 1-D uint32 array


@dataclass(frozen=True)
class DetectedStructuralSegment:
    """Consensus recurring OP or ED interval for one episode."""

    episode_id: str
    kind: Literal["op", "ed"]
    cluster_label: str
    start_s: float
    end_s: float
    duration_s: float
    mean_sim: float
    peer_count: int


def _popcount32(x: np.ndarray) -> np.ndarray:
    u = x.view(np.uint32)
    return (
        _POPCOUNT8[u & 0xFF]
        + _POPCOUNT8[(u >> 8) & 0xFF]
        + _POPCOUNT8[(u >> 16) & 0xFF]
        + _POPCOUNT8[(u >> 24) & 0xFF]
    )


def _episode_sort_key(label: str) -> tuple[int, str]:
    match = re.search(r"(\d+)", str(label))
    return (int(match.group(1)) if match else 999_999, str(label))


def _find_best_diagonal_span(
    fp_a: np.ndarray,
    fp_b: np.ndarray,
    delta: int,
    config: OpedConfig,
) -> tuple[int, int, int, int, float] | None:
    """Verify diagonal ``b_idx = a_idx + delta`` via Kadane maximum-scoring segment."""
    n_a, n_b = len(fp_a), len(fp_b)
    a0 = max(0, -delta)
    a1 = min(n_a, n_b - delta)
    if a1 - a0 < int(config.min_span_s / FRAME_S):
        return None

    ham = _popcount32(np.bitwise_xor(fp_a[a0:a1], fp_b[a0 + delta : a1 + delta])).astype(np.float32)
    scores = np.clip(config.hamming_pivot - ham, -8.0, 5.0)

    # Vectorized Kadane via prefix sums: max(P[j] - min_{i<j} P[i])
    prefix = np.empty(len(scores) + 1, dtype=np.float64)
    prefix[0] = 0.0
    np.cumsum(scores, out=prefix[1:])
    running_min = np.minimum.accumulate(prefix)
    gains = prefix - running_min
    best_e = int(np.argmax(gains))
    if best_e == 0 or gains[best_e] <= 0.0:
        return None
    best_s = int(np.argmin(prefix[:best_e]))

    span_s = (best_e - best_s) * FRAME_S
    if not (config.min_span_s <= span_s <= config.max_span_s):
        return None

    mean_sim = float(1.0 - np.mean(ham[best_s:best_e]) / 32.0)
    if mean_sim < config.min_mean_sim:
        return None
    return (a0 + best_s, a0 + best_e, a0 + delta + best_s, a0 + delta + best_e, mean_sim)


def _collect_offset_votes(
    inputs: Sequence[EpisodeFingerprintInput],
    config: OpedConfig,
) -> dict[tuple[int, int], Counter[int]]:
    """Accumulate binned offset votes across two 16-bit half-word inverted indices."""
    stride = max(1, config.index_stride)
    bin_w = max(1, config.delta_bin_frames)
    n_eps = len(inputs)
    max_postings = max(64, n_eps * 4)

    ep_chunks: list[np.ndarray] = []
    fr_chunks: list[np.ndarray] = []
    hi_chunks: list[np.ndarray] = []
    lo_chunks: list[np.ndarray] = []

    for ei, item in enumerate(inputs):
        fp = np.asarray(item.fingerprint, dtype=np.uint32)
        if len(fp) == 0:
            continue
        idx = np.arange(0, len(fp), stride, dtype=np.int32)
        sampled = fp[idx]
        ep_chunks.append(np.full(len(idx), ei, dtype=np.int32))
        fr_chunks.append(idx)
        hi_chunks.append((sampled >> 16).astype(np.uint16))
        lo_chunks.append((sampled & 0xFFFF).astype(np.uint16))

    if not ep_chunks:
        return {}

    all_ep = np.concatenate(ep_chunks)
    all_fr = np.concatenate(fr_chunks)
    pair_votes: dict[tuple[int, int], Counter[int]] = defaultdict(Counter)

    # Vectorized bucket grouping per 16-bit half-word
    for keys in (np.concatenate(hi_chunks), np.concatenate(lo_chunks)):
        order = np.argsort(keys, kind="mergesort")
        s_keys = keys[order]
        s_ep = all_ep[order]
        s_fr = all_fr[order]
        change = np.flatnonzero(np.diff(s_keys)) + 1
        starts = np.concatenate(([0], change))
        ends = np.concatenate((change, [len(s_keys)]))
        sizes = ends - starts
        valid = np.flatnonzero((sizes >= 2) & (sizes <= max_postings))

        packed_votes: list[np.ndarray] = []
        for bi in valid:
            lo_i, hi_i = int(starts[bi]), int(ends[bi])
            eps_b = s_ep[lo_i:hi_i]
            frs_b = s_fr[lo_i:hi_i]
            p_idx, q_idx = np.triu_indices(hi_i - lo_i, k=1)
            e1 = eps_b[p_idx]
            e2 = eps_b[q_idx]
            diff_ep = e1 != e2
            if not np.any(diff_ep):
                continue
            e1 = e1[diff_ep]
            e2 = e2[diff_ep]
            f1 = frs_b[p_idx[diff_ep]]
            f2 = frs_b[q_idx[diff_ep]]
            # Canonicalize unordered pair so e_lo < e_hi
            swap = e1 > e2
            e_lo = np.where(swap, e2, e1).astype(np.int64)
            e_hi = np.where(swap, e1, e2).astype(np.int64)
            delta = np.where(swap, f1 - f2, f2 - f1) // bin_w
            # Pack (e_lo, e_hi, delta + 32768) into one int64 for fast np.unique counting
            packed_votes.append((e_lo << 36) | (e_hi << 16) | ((delta + 32768) & 0xFFFF))

        if not packed_votes:
            continue
        uniq, cnts = np.unique(np.concatenate(packed_votes), return_counts=True)
        keep = cnts >= 2
        for code, cnt in zip(uniq[keep].tolist(), cnts[keep].tolist(), strict=True):
            e_lo = int(code >> 36)
            e_hi = int((code >> 16) & 0xFFFFF)
            delta_bin = int((code & 0xFFFF) - 32768)
            pair_votes[(e_lo, e_hi)][delta_bin] += int(cnt)

    return pair_votes


def detect_recurring_segments(
    inputs: Sequence[EpisodeFingerprintInput],
    *,
    kind: Literal["op", "ed"],
    config: OpedConfig = OpedConfig(),
) -> dict[str, DetectedStructuralSegment]:
    """Detect recurring OP or ED spans across episodes of a single series."""
    if len(inputs) < 2:
        return {}

    pair_votes = _collect_offset_votes(inputs, config)
    ep_candidates: dict[int, list[tuple[int, int]]] = defaultdict(list)
    for (ei, ej), votes in pair_votes.items():
        _, top_cnt = votes.most_common(1)[0]
        if top_cnt >= config.min_offset_votes:
            ep_candidates[ei].append((top_cnt, ej))
            ep_candidates[ej].append((top_cnt, ei))

    pairs_to_verify: set[tuple[int, int]] = set()
    for ei, cands in ep_candidates.items():
        cands.sort(reverse=True)
        for _, ej in cands[: config.max_peers_per_episode]:
            pairs_to_verify.add((min(ei, ej), max(ei, ej)))

    ep_matches: dict[int, list[tuple[float, float, float]]] = defaultdict(list)
    adj: dict[int, set[int]] = defaultdict(set)
    bin_w = max(1, config.delta_bin_frames)

    for ei, ej in pairs_to_verify:
        votes = pair_votes[(ei, ej)]
        fp_a, fp_b = inputs[ei].fingerprint, inputs[ej].fingerprint
        best_span = None
        for bin_delta, cnt in votes.most_common(3):
            if cnt < config.min_offset_votes:
                break
            center = bin_delta * bin_w
            for off in range(center - bin_w // 2, center + bin_w // 2 + 1):
                res = _find_best_diagonal_span(fp_a, fp_b, off, config)
                if res is not None and (
                    best_span is None or (res[1] - res[0]) > (best_span[1] - best_span[0])
                ):
                    best_span = res
        if best_span is not None:
            a_s, a_e, b_s, b_e, sim = best_span
            w_a, w_b = inputs[ei].window_start_s, inputs[ej].window_start_s
            t_a_s = w_a + (0.0 if a_s <= 2 else a_s * FRAME_S + WINDOW_MID_S)
            t_a_e = w_a + a_e * FRAME_S + WINDOW_MID_S
            t_b_s = w_b + (0.0 if b_s <= 2 else b_s * FRAME_S + WINDOW_MID_S)
            t_b_e = w_b + b_e * FRAME_S + WINDOW_MID_S
            ep_matches[ei].append((t_a_s, t_a_e, sim))
            ep_matches[ej].append((t_b_s, t_b_e, sim))
            adj[ei].add(ej)
            adj[ej].add(ei)

    visited: set[int] = set()
    clusters: list[list[int]] = []
    for ei in range(len(inputs)):
        if ei in adj and ei not in visited:
            comp: list[int] = []
            stack = [ei]
            visited.add(ei)
            while stack:
                cur = stack.pop()
                comp.append(cur)
                for nb in adj[cur]:
                    if nb not in visited:
                        visited.add(nb)
                        stack.append(nb)
            comp.sort(key=lambda idx: _episode_sort_key(inputs[idx].episode_label))
            clusters.append(comp)
    clusters.sort(key=lambda comp: _episode_sort_key(inputs[comp[0]].episode_label))

    results: dict[str, DetectedStructuralSegment] = {}
    trim = max(0.0, config.inward_trim_s)
    for c_idx, comp in enumerate(clusters, start=1):
        label = f"{kind.upper()}-{c_idx}"
        for ei in comp:
            ms = ep_matches[ei]
            med_s = float(np.median([m[0] for m in ms])) + trim
            med_e = float(np.median([m[1] for m in ms])) - trim
            if med_e <= med_s:
                continue
            eid = inputs[ei].episode_id
            results[eid] = DetectedStructuralSegment(
                episode_id=eid,
                kind=kind,
                cluster_label=label,
                start_s=round(med_s, 2),
                end_s=round(med_e, 2),
                duration_s=round(med_e - med_s, 2),
                mean_sim=round(float(np.mean([m[2] for m in ms])), 4),
                peer_count=len(ms),
            )
    return results
