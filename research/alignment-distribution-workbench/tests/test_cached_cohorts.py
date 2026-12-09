from __future__ import annotations

import hashlib
import json
from pathlib import Path

from qwen3_distribution_review import cached_cohorts
from qwen3_distribution_review.cached_cohorts import (
    discover_cached_cohorts,
    is_current_cached_materialization,
    materialize_cached_cohort,
)


class FakeSubtitleClient:
    def __init__(self, body: bytes) -> None:
        self.body = body

    def file_content(self, subtitle_id: str) -> bytes:
        assert subtitle_id == "subtitle-1"
        return self.body


def test_cached_cohort_accepts_transport_bom_without_weakening_source_hash(
    tmp_path: Path, monkeypatch,
) -> None:
    audio = b"canonical audio"
    audio_hash = hashlib.sha256(audio).hexdigest()
    subtitle = (
        "1\r\n00:00:31,000 --> 00:00:33,000\r\n（話者）日本語です\r\n\r\n"
        "2\r\n00:00:34,000 --> 00:00:35,000\r\n次回「予告」\r\n\r\n"
        "3\r\n00:00:36,000 --> 00:00:37,000\r\nあ\r\n\r\n"
    ).encode()
    source_hash = hashlib.sha256(subtitle).hexdigest()
    cases = tmp_path / "cases.toml"
    cases.write_text(
        '[[case]]\nname = "beck-01-netflix-cleaned"\n'
        'subtitle_id = "subtitle-1"\n'
        f'subtitle_source_sha256 = "{source_hash}"\n',
        encoding="utf-8",
    )
    audio_cache = tmp_path / "audio-cache"
    audio_cache.mkdir()
    (audio_cache / f"{audio_hash}.ac3").write_bytes(audio)
    monkeypatch.setattr(
        cached_cohorts,
        "_PINNED_AUDIO",
        {"beck-01-netflix-cleaned": (audio_hash, "ac3", 120.0)},
    )

    source = discover_cached_cohorts(cases, audio_cache)[0]
    slice_path = materialize_cached_cohort(
        source,
        cases_path=cases,
        output_root=tmp_path / "source-cache",
        audio_cache=audio_cache,
        client=FakeSubtitleClient(b"\xef\xbb\xbf" + subtitle),
    )

    assert slice_path.is_file()
    rows = [
        json.loads(line)
        for line in (slice_path.parent / "cues.jsonl").read_text().splitlines()
    ]
    assert rows[0]["original_text"] == "（話者）日本語です"
    assert rows[0]["alignment_text"] == "日本語です"
    assert rows[0]["cleaning_decision"] == "deterministic"
    assert "strip_parenthesized_span" in rows[0]["mechanical_rules"]
    assert rows[1]["alignment_text"] == ""
    assert rows[1]["cleaning_decision"] == "deterministic_exclude"
    assert rows[2]["alignment_text"] == "あ"
    assert rows[2]["flags"] == ["very_short_kana"]

    case = json.loads((slice_path.parent / "case.json").read_text())
    assert case["cleaned_subtitle"]["source_cue_count"] == 3
    assert case["cleaned_subtitle"]["alignment_cue_count"] == 2
    assert case["cleaned_subtitle"]["excluded_cue_count"] == 1
    assert case["cleaned_subtitle"]["flagged_cue_count"] == 1
    assert is_current_cached_materialization(slice_path)


def test_old_cached_materialization_is_not_current(tmp_path: Path) -> None:
    slice_path = tmp_path / "slice.json"
    slice_path.write_text("{}", encoding="utf-8")
    (tmp_path / "case.json").write_text(
        json.dumps({"cleaned_subtitle": {"input_cues": "cues.jsonl"}}),
        encoding="utf-8",
    )

    assert not is_current_cached_materialization(slice_path)
