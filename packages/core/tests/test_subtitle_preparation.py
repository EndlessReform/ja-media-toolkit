"""Unit tests for reusable subtitle cue preparation in ja_media_core."""

from __future__ import annotations

from ja_media_core.subtitle_cleaning import RULE_PARENTHETICAL, RULE_READING_GLOSS
from ja_media_core.subtitle_preparation import prepare_cues, prepare_subtitle_track
from ja_media_core.transcripts import SubtitleCue


def test_prepare_cues_preserves_display_text_and_respects_enabled_rules() -> None:
    cues = [
        SubtitleCue(
            source_path="ep01.srt",
            index=1,
            start_s=1.0,
            end_s=3.0,
            text="（笑い）漢字(かんじ)テスト",
            metadata={"timing_issue": "negative_duration"},
        ),
        SubtitleCue(
            source_path="ep01.srt",
            index=2,
            start_s=4.0,
            end_s=5.0,
            text="♪～",
        ),
    ]

    default_out = prepare_cues(cues)
    assert len(default_out) == 1
    assert default_out[0].cue_index == 1
    assert default_out[0].source_index == 1
    assert default_out[0].display_text == "（笑い）漢字(かんじ)テスト"
    assert default_out[0].alignment_text == "漢字テスト"
    assert "negative_duration" in default_out[0].flags

    gloss_only = prepare_cues(cues, enabled_rules=(RULE_READING_GLOSS,))
    assert gloss_only[0].alignment_text == "（笑い）漢字テスト"

    paren_only = prepare_cues(cues, enabled_rules=(RULE_PARENTHETICAL,))
    assert paren_only[0].alignment_text == "漢字(かんじ)テスト"


def test_prepare_subtitle_track_parses_and_cleans_srt() -> None:
    srt = (
        "1\n00:00:01,000 --> 00:00:03,000\n（足音）おはようございます、今日もよろしくお願いします。\n\n"
        "2\n00:00:04,000 --> 00:00:06,000\n今日はとてもいい天気ですね、散歩に行きましょう。\n\n"
        "3\n00:00:07,000 --> 00:00:09,000\nそろそろ学校へ向かわないと間に合わないですよ。\n\n"
        "4\n00:00:10,000 --> 00:00:12,000\nこのままでは遅刻してしまいます、急ぎましょう。\n\n"
        "5\n00:00:13,000 --> 00:00:15,000\n駅のホームまで全速力で走っていきましょう。\n"
    ).encode("utf-8")

    track, reason = prepare_subtitle_track(srt, filename="ep01.srt", audio_duration_s=16.0)
    assert reason == "ok"
    assert track is not None
    assert track.source_ext == "srt"
    assert len(track.cues) == 5
    assert track.cues[0].display_text == "（足音）おはようございます、今日もよろしくお願いします。"
    assert track.cues[0].alignment_text == "おはようございます、今日もよろしくお願いします。"
    assert track.span_ratio is not None


def test_prepare_subtitle_track_allows_short_local_clips() -> None:
    srt = "1\n00:00:01,000 --> 00:00:02,500\nおはよう\n".encode("utf-8")

    rejected_lid, reason_lid = prepare_subtitle_track(srt, filename="clip.srt")
    assert rejected_lid is None
    assert reason_lid == "lid_insufficient_text"

    rejected_count, reason_count = prepare_subtitle_track(
        srt, filename="clip.srt", require_japanese=False
    )
    assert rejected_count is None
    assert reason_count == "insufficient_cleaned_cues"

    accepted, reason = prepare_subtitle_track(
        srt, filename="clip.srt", require_japanese=False, min_cues=1
    )
    assert reason == "ok"
    assert accepted is not None
    assert len(accepted.cues) == 1
