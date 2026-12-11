from __future__ import annotations

from pathlib import Path

import pytest
from pydantic import ValidationError

from ja_media_core.config import load_config
from ja_media_core.subtitle_cleaning import check_subtitle_span
from ja_media_core.subtitle_lid import (
    SubtitleLanguage,
    SubtitleLanguageIdConfig,
    analyze_subtitle_language,
    evenly_spaced_sample,
)
from ja_media_core.transcripts import SubtitleCue


def cues(*lines: str) -> list[SubtitleCue]:
    return [
        SubtitleCue(
            source_path=None,
            index=index,
            start_s=float(index),
            end_s=float(index + 1),
            text=line,
        )
        for index, line in enumerate(lines, start=1)
    ]


def permissive_config(**overrides: object) -> SubtitleLanguageIdConfig:
    return SubtitleLanguageIdConfig.model_validate(
        {
            "minimum_lines": 1,
            "minimum_characters": 1,
            **overrides,
        }
    )


def test_obvious_japanese_uses_script_profile_without_model() -> None:
    def fail_detector(_: str) -> str:
        pytest.fail("obvious Japanese subtitles should not invoke model LID")

    analysis = analyze_subtitle_language(
        cues(
            "今日はいい天気ですね。",
            "一緒に学校へ行きましょう。",
            "この字幕は日本語です。",
        ),
        config=permissive_config(),
        detector=fail_detector,
    )

    assert analysis.language is SubtitleLanguage.JAPANESE
    assert analysis.sampled is None
    assert analysis.sort_key[0] == 0


def test_strong_latin_profile_is_non_japanese_without_model() -> None:
    def fail_detector(_: str) -> str:
        pytest.fail("obvious foreign subtitles should not invoke model LID")

    analysis = analyze_subtitle_language(
        cues(
            "This is an English subtitle line.",
            "Another sentence appears over here.",
        ),
        config=permissive_config(),
        detector=fail_detector,
    )

    assert analysis.language is SubtitleLanguage.NON_JAPANESE
    assert analysis.sampled is None


def test_sampled_lid_identifies_bilingual_subtitles() -> None:
    lines = (
        "今日は学校へ行きます。",
        "I am going to school today.",
        "明日は家で勉強します。",
        "Tomorrow I will study at home.",
    )

    analysis = analyze_subtitle_language(
        cues(*lines),
        config=permissive_config(obvious_japanese_script_ratio=0.95),
        detector=lambda line: "ja" if "。" in line else "en",
    )

    assert analysis.language is SubtitleLanguage.BILINGUAL
    assert analysis.sampled is not None
    assert analysis.sampled.japanese_ratio == pytest.approx(0.5)
    assert dict(analysis.sampled.top_languages) == {
        "ja": pytest.approx(0.5),
        "en": pytest.approx(0.5),
    }
    assert analysis.sort_key[0] > SubtitleLanguage.UNKNOWN.rank


def test_too_little_text_is_kept_separate_from_foreign_text() -> None:
    analysis = analyze_subtitle_language(
        cues("はい"),
        detector=lambda _: "ja",
    )

    assert analysis.language is SubtitleLanguage.INSUFFICIENT_TEXT
    assert analysis.sampled is None


def test_even_sample_spans_the_complete_subtitle() -> None:
    assert evenly_spaced_sample([str(index) for index in range(9)], 3) == [
        "0",
        "4",
        "8",
    ]


def test_global_config_loads_subtitle_language_id_settings(
    tmp_path: Path,
) -> None:
    config_path = tmp_path / "config.toml"
    config_path.write_text(
        "[subtitles.language_id]\n"
        "sample_lines = 24\n"
        "japanese_lid_ratio = 0.55\n",
        encoding="utf-8",
    )

    config = load_config(config_path)

    assert config.subtitles.language_id.sample_lines == 24
    assert config.subtitles.language_id.japanese_lid_ratio == pytest.approx(
        0.55
    )


def test_config_rejects_inverted_lid_thresholds() -> None:
    with pytest.raises(
        ValidationError,
        match="bilingual_lid_ratio cannot exceed japanese_lid_ratio",
    ):
        SubtitleLanguageIdConfig(
            bilingual_lid_ratio=0.8,
            japanese_lid_ratio=0.6,
        )


def test_zh_ja_bilingual_does_not_bypass_fast_path_and_lands_in_bilingual() -> None:
    lines = (
        "今日は学校へ行きます。",
        "今天我去学校上课。",
        "明日は家で勉強します。",
        "明天我在家里学习。",
        "本当にありがとうございました。",
        "非常感谢你的帮助。",
    )
    analysis = analyze_subtitle_language(
        cues(*lines),
        config=permissive_config(),
        detector=lambda line: "ja" if any("\u3040" <= ch <= "\u30ff" for ch in line) else "zh",
    )

    assert analysis.language is SubtitleLanguage.BILINGUAL
    assert analysis.sampled is not None
    assert analysis.sampled.japanese_ratio == pytest.approx(0.5)


def test_en_ja_65_35_track_is_bilingual_under_tighter_threshold() -> None:
    lines = (
        "今日は学校へ行きます。",
        "明日は家で勉強します。",
        "本当にありがとうございました。",
        "一緒に映画を見に行こう。",
        "それはとても面白いですね。",
        "お疲れ様でした。",
        "また明日会いましょう。",
        "I am going to school today.",
        "Tomorrow I will study at home.",
        "Thank you very much indeed.",
        "Let us go see a movie together.",
    )
    analysis = analyze_subtitle_language(
        cues(*lines),
        config=permissive_config(),
        detector=lambda line: "ja" if any("\u3040" <= ch <= "\u30ff" for ch in line) else "en",
    )

    assert analysis.language is SubtitleLanguage.BILINGUAL
    assert analysis.sampled is not None
    assert analysis.sampled.japanese_ratio == pytest.approx(7 / 11)


def test_check_subtitle_span_flags_double_episode_and_accepts_normal() -> None:
    normal = [SubtitleCue(None, i, i * 10.0, i * 10.0 + 3.0, "テスト") for i in range(1, 140)]
    ok = check_subtitle_span(normal, audio_duration_s=1440.0)
    assert ok.ok is True
    assert ok.reason == "ok"

    double_ep = [SubtitleCue(None, i, i * 20.0, i * 20.0 + 3.0, "テスト") for i in range(1, 155)]
    bad = check_subtitle_span(double_ep, audio_duration_s=1467.0)
    assert bad.ok is False
    assert bad.reason == "span_exceeds_audio"
