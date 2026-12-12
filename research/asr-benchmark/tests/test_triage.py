"""Unit tests for AniList series context and pseudo-XML Decisions state rendering."""

from __future__ import annotations

from asr_benchmark.series_context import SeriesContext
from asr_benchmark.triage import build_decision_state


def test_series_context_hotword_expansion() -> None:
    ctx = SeriesContext(
        anilist_id=14075,
        title_english="Blast of Tempest",
        title_japanese="絶園のテンペスト",
        characters=("鎖部 左門", "不破真広", "ルルーシュ・ランペルージ"),
    )
    terms = ctx.hotword_terms()
    assert "鎖部 左門" in terms
    assert "鎖部" in terms
    assert "左門" in terms
    assert "ルルーシュ" in terms
    assert "ランペルージ" in terms


def test_build_decision_state_renders_pseudo_xml_and_escapes() -> None:
    ctx = SeriesContext(
        anilist_id=14075,
        title_english="Blast of Tempest",
        title_japanese="絶園のテンペスト",
        characters=("不破真広", "鎖部左門"),
    )
    item = {
        "segment_id": "ep1:seg_0001",
        "series_id": "14075",
        "source_ext": "srt",
        "duration_s": 14.06,
        "cue_count": 1,
        "chars_per_s": 1.35,
        "ref": "本当に<亡霊>が見えたのか",
        "ref_reading": "ホントーニボーレーガミエタノカ",
        "prev_tail": "前のセリフ",
        "gap_before_s": 2.0,
        "next_head": "次のセリフ",
        "gap_after_s": 8.0,
        "models": [
            {
                "name": "MAI-2.5",
                "hyp": "本当に亡霊が見えたのか",
                "hyp_reading": "ホントーニボーレーガミエタノカ",
                "surf_cer": 0.0,
                "read_cer": 0.0,
                "nowords": False,
            }
        ],
    }
    xml = build_decision_state(item, ctx)
    assert "<anime_context>" in xml
    assert "<title_english>Blast of Tempest</title_english>" in xml
    assert "不破真広, 鎖部左門" in xml
    assert "&lt;亡霊&gt;" in xml
    assert 'gap_after_seconds="8.00"' in xml
