from __future__ import annotations

import pytest

from ja_media_core.transcripts import (
    clean_ass_text,
    format_srt,
    format_srt_timestamp,
    parse_ass,
    parse_srt,
    parse_srt_timestamp,
    parse_subtitle,
    shift_srt_cues,
)


def test_parse_srt_cues_with_multiline_text_and_settings() -> None:
    cues = parse_srt(
        "\ufeff1\r\n"
        "00:00:01,250 --> 00:00:03,500 position:50%\r\n"
        "始めましょう\r\n"
        "Ready?\r\n"
        "\r\n"
        "2\r\n"
        "00:00:05.000 --> 00:00:06.125\r\n"
        "次です\r\n"
    )

    assert len(cues) == 2
    assert cues[0].index == 1
    assert cues[0].start_s == pytest.approx(1.25)
    assert cues[0].end_s == pytest.approx(3.5)
    assert cues[0].text == "始めましょう\nReady?"
    assert cues[0].timing_settings == " position:50%"
    assert cues[1].start_s == pytest.approx(5.0)
    assert cues[1].end_s == pytest.approx(6.125)


def test_parse_srt_uses_document_order_when_index_is_missing() -> None:
    cues = parse_srt(
        "00:00:01,000 --> 00:00:02,000\n"
        "first\n\n"
        "7\n"
        "00:00:03,000 --> 00:00:04,000 position:50%\n"
        "second\n"
    )

    assert [cue.index for cue in cues] == [1, 7]
    assert cues[1].timing_settings == " position:50%"


def test_parse_srt_rejects_malformed_cues() -> None:
    with pytest.raises(ValueError, match="Malformed SRT"):
        parse_srt("1\nnot a timing line\ntext\n")


def test_format_srt_renumbers_cues_and_preserves_text() -> None:
    cues = parse_srt(
        "4\n"
        "00:00:01,000 --> 00:00:02,000\n"
        "first\n\n"
        "9\n"
        "00:00:04,500 --> 00:00:05,000\n"
        "second\n"
    )

    assert format_srt(cues) == (
        "1\n"
        "00:00:01,000 --> 00:00:02,000\n"
        "first\n\n"
        "2\n"
        "00:00:04,500 --> 00:00:05,000\n"
        "second\n"
    )


def test_shift_rejects_or_clamps_negative_timestamps() -> None:
    cues = parse_srt(
        "1\n"
        "00:00:01,000 --> 00:00:03,000\n"
        "hello\n"
    )

    with pytest.raises(ValueError, match="makes cue 1 negative"):
        shift_srt_cues(cues, -2.0)

    shifted = shift_srt_cues(cues, -2.0, negative="clamp")
    assert shifted[0].start_s == 0.0
    assert shifted[0].end_s == 1.0


def test_timestamp_round_trip_uses_milliseconds() -> None:
    assert parse_srt_timestamp("01:02:03,045") == pytest.approx(3723.045)
    assert format_srt_timestamp(3723.0454) == "01:02:03,045"


def test_clean_ass_text_strips_vector_drawings_without_affecting_pos_tags() -> None:
    assert clean_ass_text(r"{\p1}m 0 0 l 0 16 100 16 100 0{\p0}") == ""
    assert clean_ass_text(r"{\an8\p1}m 0 0 l 10 10") == ""
    assert clean_ass_text(r"{\p2}m 0 0 b 1 2 3 4 5 6{\p0}こんにちは") == "こんにちは"
    assert clean_ass_text(r"{\pos(100,200)\pbo-4}こんにちは\N世界\h！") == "こんにちは\n世界 ！"


def test_parse_ass_preserves_metadata_skips_drawings_and_sorts() -> None:
    ass_text = "\n".join(
        [
            "[Events]",
            "Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text",
            r"Dialogue: 2,0:00:05.00,0:00:07.00,OP,Singer,0,0,0,karaoke,{\k20}歌う",
            r"Dialogue: 0,0:00:01.00,0:00:02.00,Sign,,0,0,0,,{\p1}m 0 0 l 10 10{\p0}",
            r"Dialogue: 0,0:00:02.00,0:00:03.50,Default,Hero,0,0,0,,{\an8}始めましょう\N次へ",
        ]
    )

    cues = parse_ass(ass_text)

    assert [cue.index for cue in cues] == [1, 2]
    assert [cue.text for cue in cues] == ["始めましょう\n次へ", "歌う"]
    assert cues[0].metadata == {
        "event_index": 3,
        "style": "Default",
        "effect": "",
        "name": "Hero",
        "layer": 0,
        "has_pos_move": False,
        "has_karaoke": False,
        "has_an8": True,
    }
    assert cues[1].metadata == {
        "event_index": 1,
        "style": "OP",
        "effect": "karaoke",
        "name": "Singer",
        "layer": 2,
        "has_pos_move": False,
        "has_karaoke": True,
        "has_an8": False,
    }

    unsorted = parse_ass(ass_text, sort=False)
    assert [cue.text for cue in unsorted] == ["歌う", "始めましょう\n次へ"]


def test_parse_subtitle_dispatches_ass_by_extension_when_codec_missing() -> None:
    ass_text = (
        "[Events]\n"
        "Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text\n"
        "Dialogue: 0,0:00:01.00,0:00:02.00,Default,,0,0,0,,こんにちは\n"
    )

    cues = parse_subtitle(ass_text, codec=None, source_path="subs/episode.ass")
    assert len(cues) == 1
    assert cues[0].text == "こんにちは"
    assert cues[0].metadata["style"] == "Default"

    ssa_cues = parse_subtitle(ass_text, codec="", source_path="subs/episode.SSA")
    assert len(ssa_cues) == 1
    assert ssa_cues[0].text == "こんにちは"
