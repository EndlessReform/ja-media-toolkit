"""Unit tests for Phase 3 forced-alignment selection, runner, markers, and scoring."""

from __future__ import annotations

from collections.abc import Sequence

import pytest

from ja_media_core.kitsunekko import KitsunekkoFileListResponse
from ja_media_data.orchestration.dagster.definitions import build_definitions
from ja_media_data.products.forced_alignment.candidates import (
    PreparedCue,
    select_best_candidate,
)
from ja_media_data.products.forced_alignment.models import CanonicalEpisodeSource
from ja_media_data.products.forced_alignment.runner import (
    align_episodes_in_checkpoints,
    score_alignment_residuals,
)


def _ja_srt_bytes(count: int = 10, *, step_s: float = 100.0) -> bytes:
    lines = []
    for i in range(1, count + 1):
        st = (i - 1) * step_s + 1.0
        en = st + 2.5
        h1, rem1 = divmod(st, 3600)
        m1, s1 = divmod(rem1, 60)
        h2, rem2 = divmod(en, 3600)
        m2, s2 = divmod(rem2, 60)
        lines.append(
            f"{i}\n"
            f"{int(h1):02d}:{int(m1):02d}:{s1:06.3f}".replace(".", ",")
            + " --> "
            + f"{int(h2):02d}:{int(m2):02d}:{s2:06.3f}".replace(".", ",")
            + f"\nこれは日本語の会話です。番号{i}\n"
        )
    return "\n".join(lines).encode("utf-8")


def _bilingual_ass_bytes() -> bytes:
    lines = [
        "[Events]",
        "Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text",
    ]
    for i in range(1, 11):
        lines.append(
            f"Dialogue: 0,0:{i:02d}:00.00,0:{i:02d}:03.00,Default,,0,0,0,,English translation line {i}"
        )
        lines.append(
            f"Dialogue: 0,0:{i:02d}:00.00,0:{i:02d}:03.00,Default-ja,,0,0,0,,これは日本語の会話です。番号{i}"
        )
    return "\n".join(lines).encode("utf-8")


class _FakeKitsunekko:
    def __init__(self, files: list[dict[str, object]], blobs: dict[str, bytes]) -> None:
        self._files = tuple(files)
        self._blobs = blobs

    def anilist_episode_files(self, anilist_id: int, episode_number: int) -> KitsunekkoFileListResponse:
        return KitsunekkoFileListResponse(
            count=len(self._files),
            files=self._files,
            anilist_id=anilist_id,
            episode_number=episode_number,
        )

    def file_content(self, file_ref: str) -> bytes:
        return self._blobs[file_ref]


class _FakeAligner:
    def __init__(self, *, offset_s: float = 5.0, duration_s: float = 1000.0) -> None:
        self.offset_s = offset_s
        self.duration_s = duration_s
        self.align_calls = 0

    def cache_audio(
        self, *, bucket: str, key: str, codec: str, sha256: str | None = None
    ) -> tuple[str, float]:
        return ("a" * 64), self.duration_s

    def align_episode(
        self, *, audio_id: str, duration_s: float, cues: Sequence[PreparedCue]
    ) -> list[tuple[float, float]]:
        self.align_calls += 1
        return [(c.source_start_s + self.offset_s, c.source_end_s + self.offset_s) for c in cues]

    def align_crop(
        self, *, audio_id: str, crop_start_s: float, crop_end_s: float, cues: Sequence[PreparedCue]
    ) -> list[tuple[float, float]]:
        self.align_calls += 1
        return [(c.source_start_s + self.offset_s, c.source_end_s + self.offset_s) for c in cues]


class _FakeMarkers:
    bucket = "staging"
    prefix = "worker-staging/dev"

    def __init__(self) -> None:
        self.items: dict[str, str] = {}

    def list_keys(self, subprefix: str = "") -> set[str]:
        clean = subprefix.strip("/")
        pref = f"{self.prefix}/{clean}/" if clean else f"{self.prefix}/"
        return {k for k in self.items if k.startswith(pref)}

    def read_text(self, key: str) -> str | None:
        return self.items.get(key)

    def write_text(self, key: str, body: str) -> None:
        self.items[key] = body


def test_select_best_candidate_prefers_srt_and_rescues_bilingual_ass() -> None:
    srt_blob = _ja_srt_bytes(10, step_s=100.0)
    ass_blob = _bilingual_ass_bytes()
    client = _FakeKitsunekko(
        files=[
            {"subtitle_id": "ass-1", "filename": "ep01.ass"},
            {"subtitle_id": "srt-1", "filename": "ep01.srt"},
        ],
        blobs={"ass-1": ass_blob, "srt-1": srt_blob},
    )
    out = select_best_candidate(
        client=client, anilist_id=1, episode_number=1, audio_duration_s=1000.0
    )
    assert out.candidate is not None
    assert out.candidate.subtitle_id == "srt-1"
    assert out.candidate.source_ext == "srt"

    # ASS-only bilingual track is rescued by Gate 0 style filtering
    ass_only = _FakeKitsunekko(
        files=[{"subtitle_id": "ass-1", "filename": "ep01.ass"}],
        blobs={"ass-1": ass_blob},
    )
    out_ass = select_best_candidate(
        client=ass_only, anilist_id=1, episode_number=1, audio_duration_s=650.0
    )
    assert out_ass.candidate is not None
    assert out_ass.candidate.subtitle_id == "ass-1"
    assert out_ass.candidate.dropped_style_cues == 10
    assert len(out_ass.candidate.cues) == 10

    # Double-episode span is rejected by Gate 1 span sanity
    bad_span = select_best_candidate(
        client=client, anilist_id=1, episode_number=1, audio_duration_s=400.0
    )
    assert bad_span.candidate is None
    assert "span_exceeds_audio" in bad_span.reason


def test_score_alignment_residuals_handles_piecewise_cut_and_flags_runaway() -> None:
    src = [float(i * 10) for i in range(40)]
    # Clean +12s shift in first half, +72s after mid-episode commercial break
    piecewise = [s + (12.0 if i < 20 else 72.0) for i, s in enumerate(src)]
    res = score_alignment_residuals(src, piecewise)
    assert res.local_mad_s == pytest.approx(0.0)
    assert res.local_inlier_ratio_1s == pytest.approx(1.0)

    # Monotonic cursor runaway
    runaway = [s + (i * 15.0) for i, s in enumerate(src)]
    bad = score_alignment_residuals(src, runaway)
    assert bad.local_mad_s > 10.0
    assert bad.local_inlier_ratio_1s < 0.2


def test_runner_checkpoints_and_reuses_s3_markers() -> None:
    sources = [
        CanonicalEpisodeSource(
            canonical_id=f"canon-{i}",
            namespace="anilist",
            series_id="100",
            episode=str(i),
            audio_capture_id=f"cap-{i}",
            manifest_bucket="bronze",
            manifest_key=f"m/{i}.json",
            audio_object_bucket="bronze",
            audio_object_key=f"a/{i}.ac3",
            audio_codec="ac3",
            input_fingerprint=f"fp-{i:016d}",
        )
        for i in range(1, 6)
    ]
    client = _FakeKitsunekko(
        files=[{"subtitle_id": "srt-1", "filename": "ep.srt"}],
        blobs={"srt-1": _ja_srt_bytes(10, step_s=95.0)},
    )
    aligner = _FakeAligner(offset_s=3.5, duration_s=1000.0)
    markers = _FakeMarkers()

    batches = list(
        align_episodes_in_checkpoints(
            sources,
            aligner=aligner,
            kitsunekko=client,
            markers=markers,
            concurrency=2,
            checkpoint_size=2,
        )
    )
    assert [len(b.episodes) for b in batches] == [2, 2, 1]
    assert aligner.align_calls == 5
    assert all(ep.status == "accepted" for b in batches for ep in b.episodes)
    assert len(markers.items) == 5

    # Re-run reuses all 5 S3 markers with zero GPU align calls
    batches_2 = list(
        align_episodes_in_checkpoints(
            sources,
            aligner=aligner,
            kitsunekko=client,
            markers=markers,
            concurrency=2,
            checkpoint_size=5,
        )
    )
    assert len(batches_2) == 1
    assert len(batches_2[0].episodes) == 5
    assert aligner.align_calls == 5


def test_dagster_definitions_include_forced_alignments_assets() -> None:
    defs = build_definitions()
    keys = {key.to_user_string() for key in defs.resolve_all_asset_keys()}
    assert "forced_alignment_episodes" in keys
    assert "forced_alignment_cues" in keys


def test_rank_files_rejects_mismatched_episode_local_from_crc32_hash_collision() -> None:
    from ja_media_data.products.forced_alignment.candidates import _rank_files

    files = (
        {
            "subtitle_id": "sub-wrong",
            "filename": "[Group] Show - 01 [E23AD666].srt",
            "episode_local": 1,
        },
        {
            "subtitle_id": "sub-right",
            "filename": "[Group] Show - 23 [ABCD1234].ass",
            "episode_local": 23,
        },
        {
            "subtitle_id": "sub-unindexed",
            "filename": "[Group] Show - 23.srt",
            "episode_local": None,
        },
    )
    ranked = _rank_files(files, episode_number=23)
    assert [f["subtitle_id"] for f in ranked] == ["sub-unindexed", "sub-right"]
