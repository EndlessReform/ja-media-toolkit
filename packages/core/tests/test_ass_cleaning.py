from __future__ import annotations

from pathlib import Path

from ja_media_core.ass_filter import filter_ass_dialogue_styles
from ja_media_core.subtitle_cleaning import (
    clean_subtitle_text,
    deduplicate_overlapping_cues,
)
from ja_media_core.transcripts import (
    SubtitleCue,
    decode_subtitle_bytes,
    parse_ass,
    parse_srt,
    read_ass,
)


def test_decode_subtitle_bytes_and_read_ass_handle_utf16(tmp_path: Path) -> None:
    ass_text = (
        "[Events]\n"
        "Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text\n"
        "Dialogue: 0,0:00:01.00,0:00:03.00,Default,,0,0,0,,こんにちは世界\n"
    )
    raw = ass_text.encode("utf-16")
    assert decode_subtitle_bytes(raw) == ass_text

    path = tmp_path / "episode.ass"
    path.write_bytes(raw)
    cues = read_ass(path)
    assert len(cues) == 1
    assert cues[0].text == "こんにちは世界"


def test_parse_ass_and_srt_record_timing_diagnostics_without_dropping_dialogue() -> None:
    ass_text = "\n".join(
        [
            "[Events]",
            "Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text",
            "Dialogue: 0,0:00:10.00,0:00:10.00,Default,,0,0,0,,実は今弾けないんだよ",
            "Dialogue: 0,0:00:20.00,0:00:05.00,Default,,0,0,0,,ほら清浄寺で",
        ]
    )
    cues = parse_ass(ass_text)
    assert len(cues) == 2
    assert cues[0].metadata["timing_issue"] == "zero_duration"
    assert cues[1].metadata["timing_issue"] == "inverted_duration"

    srt_text = "1\n00:00:05,000 --> 00:00:02,000\n大丈夫だ\n"
    srt_cues = parse_srt(srt_text, strict_timing=False)
    assert len(srt_cues) == 1
    assert srt_cues[0].metadata["timing_issue"] == "inverted_duration"


def test_filter_ass_styles_rescues_bilingual_and_drops_ruby_karaoke_and_burst() -> None:
    lines = [
        "[V4+ Styles]",
        "Format: Name, Fontname, Fontsize",
        "Style: Default,Arial,42",
        "Style: JP,MS Gothic,42",
        "Style: JP-furigana,MS Gothic,18",
        "Style: Float_jp,MS Gothic,20",
        "Style: OP-JP,MS Gothic,36",
        "Style: TCMS,MS Gothic,36",
        "[Events]",
        "Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text",
    ]
    # 6 English cues in Default (bilingual ASS where Default is EN!)
    for i in range(6):
        lines.append(
            f"Dialogue: 0,0:00:{i*3:02d}.00,0:00:{i*3+2:02d}.00,Default,,0,0,0,,Open fire on target {i}!"
        )
    # 6 real Japanese dialogue cues in JP WITH \pos(...) — must be preserved!
    for i in range(6):
        lines.append(
            f"Dialogue: 0,0:00:{i*3:02d}.00,0:00:{i*3+2:02d}.00,JP,,0,0,0,,{{\\pos(320,400)}}おい、大丈夫か？{i}"
        )
    # Named ruby style
    for i in range(3):
        lines.append(
            f"Dialogue: 0,0:00:{i*3:02d}.00,0:00:{i*3+2:02d}.00,JP-furigana,,0,0,0,,だいじょうぶ"
        )
    # Unnamed half-size pure-kana ruby style
    for i in range(5):
        lines.append(
            f"Dialogue: 0,0:00:{i*3:02d}.00,0:00:{i*3+2:02d}.00,Float_jp,,0,0,0,,{{\\pos(320,360)}}きさき"
        )
    # Karaoke style
    for i in range(5):
        lines.append(
            f"Dialogue: 0,0:01:{i*2:02d}.00,0:01:{i*2+2:02d}.00,OP-JP,,0,0,0,,{{\\k30}}歌うよ"
        )
    # Burst/char-by-char style (<0.45s median duration)
    for i in range(6):
        lines.append(
            f"Dialogue: 0,0:02:00.{i*10:02d},0:02:00.{i*10+8:02d},TCMS,,0,0,0,,こ"
        )

    cues = parse_ass("\n".join(lines))
    result = filter_ass_dialogue_styles(cues)

    assert not result.fallback_used
    assert len(result.cues) == 6
    assert all(c.metadata["style"] == "JP" for c in result.cues)

    by_style = {d.style: d for d in result.style_decisions}
    assert by_style["Default"].reason == "non_ja_style"
    assert by_style["JP-furigana"].reason == "ruby_style"
    assert by_style["Float_jp"].reason == "ruby_style"
    assert by_style["OP-JP"].reason == "karaoke_or_effect_style"
    assert by_style["TCMS"].reason == "burst_or_dup_style"
    assert by_style["JP"].reason == "dialogue"


def test_filter_ass_styles_falls_back_when_no_dialogue_style_remains() -> None:
    lines = [
        "[Events]",
        "Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text",
        *[
            f"Dialogue: 0,0:00:{i*2:02d}.00,0:00:{i*2+1:02d}.00,Default,,0,0,0,,English only line {i}"
            for i in range(6)
        ],
    ]
    cues = parse_ass("\n".join(lines))
    result = filter_ass_dialogue_styles(cues)
    assert result.fallback_used is True
    assert len(result.cues) == 6


def test_filter_ass_styles_never_drops_main_ja_dialogue_style_as_burst() -> None:
    lines = [
        "[Events]",
        "Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text",
        # Main JA dialogue style with repeated/scene-split lines (like ef - a Tale of Memories)
        "Dialogue: 0,0:00:10.00,0:00:12.00,Dial-JPN,,0,0,0,,やっぱり思った通りだった",
        "Dialogue: 0,0:00:12.00,0:00:14.00,Dial-JPN,,0,0,0,,やっぱり思った通りだった",
        "Dialogue: 0,0:00:15.00,0:00:17.00,Dial-JPN,,0,0,0,,広野くんはあたしを大事にしてくれる人だね",
        "Dialogue: 0,0:00:17.00,0:00:19.00,Dial-JPN,,0,0,0,,広野くんはあたしを大事にしてくれる人だね",
        "Dialogue: 0,0:00:20.00,0:00:22.00,Dial-JPN,,0,0,0,,なんだよそれ",
        "Dialogue: 0,0:00:22.00,0:00:24.00,Dial-JPN,,0,0,0,,なんだよそれ",
    ]
    cues = parse_ass("\n".join(lines))
    result = filter_ass_dialogue_styles(cues)
    assert not result.fallback_used
    assert len(result.cues) == 6
    assert result.style_decisions[0].reason == "dialogue"


def test_clean_subtitle_text_and_deduplicate_overlapping_cues() -> None:
    cleaned = clean_subtitle_text("（ミコ）げっ…石上（いしがみ）だけ？\nＴＧ部")
    assert cleaned.text == "げっ…石上だけ？TG部"
    assert "join_physical_lines" in cleaned.rules
    assert "strip_reading_gloss" in cleaned.rules
    assert "halfwidth_alphanumeric" in cleaned.rules

    # Pure music/symbol-only cues are stripped
    assert clean_subtitle_text("♪～").text == ""
    assert clean_subtitle_text("～♪").text == ""

    cues = [
        SubtitleCue(None, 1, 10.0, 12.0, "待って！"),
        SubtitleCue(None, 2, 10.1, 12.1, "待って！"),  # shadow duplicate
        SubtitleCue(None, 3, 12.8, 13.5, "待って！"),  # legitimate repeated line
    ]
    deduped = deduplicate_overlapping_cues(cues)
    assert [c.index for c in deduped] == [1, 3]

    # Interleaved 3-way WebVTT simultaneous-speaker split + 0.13s gap (Fumoffu ep 12)
    webvtt_split = [
        SubtitleCue(None, 60, 219.22, 219.55, "ああ…"),
        SubtitleCue(None, 61, 219.55, 221.30, "ああ…"),
        SubtitleCue(None, 62, 219.55, 221.30, "だってそういう触れ込み"),
        SubtitleCue(None, 63, 221.30, 221.43, "ああ…"),
        SubtitleCue(None, 64, 221.43, 221.64, "辛いに決まってるじゃない"),
        SubtitleCue(None, 65, 221.76, 222.76, "辛いに決まってるじゃない"),
    ]
    merged = deduplicate_overlapping_cues(webvtt_split)
    assert [c.index for c in merged] == [60, 62, 64]
    assert merged[0].start_s == 219.22 and merged[0].end_s == 221.43
    assert merged[2].start_s == 221.43 and merged[2].end_s == 222.76


def test_clean_subtitle_text_strips_labels_on_flagged_cues_and_preserves_mimetics() -> None:
    # Speaker & SFX parentheticals are stripped even when repetitive_kana triggers.
    panting = clean_subtitle_text("（笹部）ハァ ハァ…")
    assert panting.text == "ハァ ハァ…"
    assert "repetitive_kana" in panting.flags

    sfx_only = clean_subtitle_text("（ピピピピ…）")
    assert sfx_only.text == ""

    reading_gloss = clean_subtitle_text("精霊流しは20:00（フタマルマルマル）を予定")
    assert reading_gloss.text == "精霊流しは20:00を予定"
    assert "repetitive_kana" not in reading_gloss.flags

    # 3+ spaced repeats and pure 2x spaced repeats are flagged.
    assert "repetitive_kana" in clean_subtitle_text("シャン シャン シャン…").flags
    assert "repetitive_kana" in clean_subtitle_text("はうっ はうっ はうっ はうっ…").flags
    assert "repetitive_kana" in clean_subtitle_text("はぁ… はぁ").flags

    # Real mimetic words and normal dialogue stutters are never flagged or altered.
    for safe_line in (
        "あそこでウロウロするな",
        "ドキドキしてきた",
        "ワクワクするね",
        "いろいろあったんだよ",
        "そろそろ行こうか",
        "あいつ いつまで怒ってんだよ",
        "でも でも私は見てらんないよ",
    ):
        res = clean_subtitle_text(safe_line)
        assert res.text == safe_line
        assert "repetitive_kana" not in res.flags
