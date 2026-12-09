from contextlib import contextmanager
from pathlib import Path
from types import SimpleNamespace

import pytest

from qwen3_distribution_review import diverse_source
from qwen3_distribution_review.diverse_source import EpisodeInput
from qwen3_distribution_review.multi_slice import plan_multi_slice


class _Store:
    bucket = "bronze"

    def download_file(self, _key: str, target: Path) -> str:
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(b"audio")
        return "etag"


class _Subtitles:
    def anilist_files(self, series: int) -> SimpleNamespace:
        return SimpleNamespace(files=({
            "subtitle_id": f"sub-{series}-1", "extension": "srt",
            "episode_local": 1,
        },))

    def file_content(self, _subtitle_id: str) -> bytes:
        blocks = [
            f"{index}\n00:{index // 60:02d}:{index % 60:02d},000 --> "
            f"00:{index // 60:02d}:{index % 60:02d},900\nこれは日本語の台詞です\n"
            for index in range(1, 81)
        ]
        return "\n".join(blocks).encode()


def test_diverse_source_pins_distinct_series_and_plans_balanced_cues(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    episodes = [
        EpisodeInput(series, episode, f"canonical-{series}-{episode}", "bronze", f"audio/{series}/{episode}", "ac3", f"fp-{series}-{episode}")
        for series in (10, 20, 30) for episode in (1, 2)
    ]
    head = SimpleNamespace(
        fingerprint="f" * 64, materialization_id="materialization-1", snapshot_id=7,
    )

    @contextmanager
    def opened(_path: Path):
        yield object(), _Store()

    monkeypatch.setattr(diverse_source, "_open_inputs", opened)
    monkeypatch.setattr(diverse_source, "_canonical_episodes", lambda _: (head, episodes))
    monkeypatch.setattr(diverse_source, "_audio_duration", lambda _: 900.0)
    slice_path = diverse_source.materialize_diverse_cohort(
        output_root=tmp_path / "sources", data_config=tmp_path / "data.toml",
        target_series=3, client=_Subtitles(),
    )

    result = plan_multi_slice(
        slice_path, tmp_path / "campaigns", sample_count=6,
        placements=5, window_s=60,
    )
    assert result["cue_count"] == 6
    assert result["request_count"] == 30
    assert result["selection"]["series_count"] == 3
    assert len(result["audio_sources"]) == 3


def test_diverse_source_removes_download_that_crosses_audio_ceiling(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    episodes = [
        EpisodeInput(10, episode, f"canonical-{episode}", "bronze", f"audio/10/{episode}", "ac3", f"fp-{episode}")
        for episode in (1, 2)
    ]
    head = SimpleNamespace(
        fingerprint="f" * 64, materialization_id="materialization-1", snapshot_id=7,
    )

    @contextmanager
    def opened(_path: Path):
        yield object(), _Store()

    monkeypatch.setattr(diverse_source, "_open_inputs", opened)
    monkeypatch.setattr(diverse_source, "_canonical_episodes", lambda _: (head, episodes))
    with pytest.raises(RuntimeError, match="cohort ceiling"):
        diverse_source.materialize_diverse_cohort(
            output_root=tmp_path, data_config=tmp_path / "data.toml",
            target_series=1, client=_Subtitles(), max_audio_bytes=4,
        )
    assert not list(tmp_path.rglob("*.ac3"))
