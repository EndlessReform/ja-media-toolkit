"""Unit tests for within-series Chromaprint OP/ED detection."""

from __future__ import annotations

import numpy as np
import pytest

from ja_media_media.oped import (
    FRAME_S,
    WINDOW_MID_S,
    EpisodeFingerprintInput,
    OpedConfig,
    detect_recurring_segments,
)


def _make_noisy_copy(song: np.ndarray, rng: np.random.Generator, flip_bits: int = 3) -> np.ndarray:
    """Flip ``flip_bits`` random bit positions per 32-bit frame."""
    out = song.copy()
    for _ in range(flip_bits):
        bit_pos = rng.integers(0, 32, size=len(out), dtype=np.uint32)
        out ^= np.uint32(1) << bit_pos
    return out


def _embed_song(
    rng: np.random.Generator,
    total_frames: int,
    song: np.ndarray,
    start_frame: int,
    *,
    flip_bits: int = 3,
    trailing_bgm: np.ndarray | None = None,
    trailing_bgm_flip_bits: int = 11,
) -> np.ndarray:
    fp = rng.integers(0, 1 << 32, size=total_frames, dtype=np.uint32)
    noisy = _make_noisy_copy(song, rng, flip_bits=flip_bits)
    fp[start_frame : start_frame + len(song)] = noisy
    if trailing_bgm is not None:
        gap = 12  # ~1.5 s silence/transition before next-episode preview
        t0 = start_frame + len(song) + gap
        if t0 + len(trailing_bgm) <= total_frames:
            fp[t0 : t0 + len(trailing_bgm)] = _make_noisy_copy(
                trailing_bgm, rng, flip_bits=trailing_bgm_flip_bits
            )
    return fp


def test_detects_cour_switch_and_missing_op_and_rejects_preview_bgm() -> None:
    rng = np.random.default_rng(12345)
    song_frames = int(round(90.0 / FRAME_S))  # ~727 frames
    preview_frames = int(round(18.0 / FRAME_S))
    total_frames = int(round(300.0 / FRAME_S))

    op1 = rng.integers(0, 1 << 32, size=song_frames, dtype=np.uint32)
    op2 = rng.integers(0, 1 << 32, size=song_frames, dtype=np.uint32)
    preview_bgm = rng.integers(0, 1 << 32, size=preview_frames, dtype=np.uint32)

    # Cour 1: eps 2, 3, 4 with variable cold opens + noisy preview BGM after song
    # Ep 13: no OP at all (cour-transition episode)
    # Cour 2: eps 14, 15, 16 with OP-2
    specs = [
        ("ep2", "2", op1, 100),
        ("ep3", "3", op1, 250),
        ("ep4", "4", op1, 0),
        ("ep13", "13", None, 0),
        ("ep14", "14", op2, 180),
        ("ep15", "15", op2, 320),
        ("ep16", "16", op2, 60),
    ]
    inputs: list[EpisodeFingerprintInput] = []
    for eid, label, song, s_frame in specs:
        if song is None:
            fp = rng.integers(0, 1 << 32, size=total_frames, dtype=np.uint32)
        else:
            fp = _embed_song(
                rng,
                total_frames,
                song,
                s_frame,
                flip_bits=3,
                trailing_bgm=preview_bgm,
                trailing_bgm_flip_bits=12,
            )
        inputs.append(
            EpisodeFingerprintInput(
                episode_id=eid,
                episode_label=label,
                window_start_s=0.0,
                fingerprint=fp,
            )
        )

    res = detect_recurring_segments(inputs, kind="op")

    assert "ep13" not in res
    assert set(res.keys()) == {"ep2", "ep3", "ep4", "ep14", "ep15", "ep16"}

    for eid in ("ep2", "ep3", "ep4"):
        assert res[eid].cluster_label == "OP-1"
    for eid in ("ep14", "ep15", "ep16"):
        assert res[eid].cluster_label == "OP-2"

    # Verify boundaries stay tight (~90 s, preview BGM was NOT swallowed)
    for eid, _, song, s_frame in specs:
        if song is None:
            continue
        seg = res[eid]
        expected_start = 0.0 if s_frame <= 2 else s_frame * FRAME_S + WINDOW_MID_S
        assert seg.start_s == pytest.approx(expected_start, abs=1.0)
        assert seg.duration_s == pytest.approx(90.0, abs=2.0)
        assert seg.mean_sim >= 0.80
        assert seg.peer_count == 2


def test_inward_trim_shrinks_interval_conservatively() -> None:
    rng = np.random.default_rng(7)
    song_frames = int(round(90.0 / FRAME_S))
    total_frames = int(round(200.0 / FRAME_S))
    ed = rng.integers(0, 1 << 32, size=song_frames, dtype=np.uint32)

    inputs = [
        EpisodeFingerprintInput(
            episode_id=f"ep{i}",
            episode_label=str(i),
            window_start_s=1200.0,
            fingerprint=_embed_song(rng, total_frames, ed, 200 + i * 20, flip_bits=2),
        )
        for i in (1, 2, 3)
    ]

    raw = detect_recurring_segments(inputs, kind="ed", config=OpedConfig(inward_trim_s=0.0))
    trimmed = detect_recurring_segments(inputs, kind="ed", config=OpedConfig(inward_trim_s=1.5))

    assert set(raw.keys()) == {"ep1", "ep2", "ep3"}
    for eid in ("ep1", "ep2", "ep3"):
        assert trimmed[eid].start_s == pytest.approx(raw[eid].start_s + 1.5, abs=0.02)
        assert trimmed[eid].end_s == pytest.approx(raw[eid].end_s - 1.5, abs=0.02)
        assert trimmed[eid].duration_s == pytest.approx(raw[eid].duration_s - 3.0, abs=0.03)
