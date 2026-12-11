from __future__ import annotations

import json

from ja_media_data.orchestration.dagster.definitions import build_definitions
from ja_media_data.products.canonical_aligned_subtitles.compiler import (
    build_gold_cue,
    clean_gold_reference_text,
    make_episode_manifest,
    publish_gold_manifests,
    render_gold_srt,
)
from ja_media_data.products.canonical_aligned_subtitles.segments import (
    build_asr_segments,
)
from ja_media_data.products.canonical_aligned_subtitles.splits import (
    SeriesSummary,
    assign_series_splits,
)


class _FakeS3Store:
    def __init__(self) -> None:
        self.bucket = "ja-media-test"
        self.prefix = "gold/test"
        self.objects: dict[str, tuple[str, str]] = {}

    def write_text(
        self,
        key: str,
        body: str,
        *,
        content_type: str = "application/json",
    ) -> None:
        self.objects[key] = (body, content_type)


def test_clean_gold_reference_text_and_eligibility_gates() -> None:
    assert clean_gold_reference_text("アッハハハ…≫≪ウッフフフ…≫") == "アッハハハ…ウッフフフ…"
    assert clean_gold_reference_text("((犯人は　重体だってさ。") == "犯人は　重体だってさ。"
    assert clean_gold_reference_text("((ちゃんと閉じてる))") == "((ちゃんと閉じてる))"

    good = build_gold_cue(
        cue_index=1,
        source_index=1,
        start_s=10.0,
        end_s=12.5,
        display_text="（ミコ）大丈夫だよ",
        alignment_text="大丈夫だよ",
        local_residual_s=0.05,
        flags_csv="",
        is_series_repeat=False,
    )
    assert good.benchmark_eligible is True
    assert good.chars_per_s == 2.0

    # Stretched 25s cue fails duration & chars/s even with low residual
    stretched = build_gold_cue(
        cue_index=2,
        source_index=2,
        start_s=20.0,
        end_s=45.0,
        display_text="待って",
        alignment_text="待って",
        local_residual_s=0.02,
        flags_csv="",
        is_series_repeat=False,
    )
    assert stretched.benchmark_eligible is False

    # Series repeat (captioned OP/ED) is marked ineligible
    repeat = build_gold_cue(
        cue_index=3,
        source_index=3,
        start_s=50.0,
        end_s=53.0,
        display_text="誰だって星となり",
        alignment_text="誰だって星となり",
        local_residual_s=0.04,
        flags_csv="",
        is_series_repeat=True,
    )
    assert repeat.benchmark_eligible is False


def test_assign_series_splits_is_deterministic_stratified_and_disjoint() -> None:
    summaries = [
        SeriesSummary(f"s{i}", episode_count=12 if i % 3 else 24, ass_episode_count=12 if i < 4 else 0)
        for i in range(20)
    ]
    splits_a = assign_series_splits(summaries)
    splits_b = assign_series_splits(summaries)
    assert splits_a == splits_b
    assert set(splits_a.values()) == {"train", "val", "test"}

    # Every series appears in exactly one split and val/test stay near 10%
    total_eps = sum(s.episode_count for s in summaries)
    val_eps = sum(s.episode_count for s in summaries if splits_a[s.series_id] == "val")
    test_eps = sum(s.episode_count for s in summaries if splits_a[s.series_id] == "test")
    assert 0.05 <= val_eps / total_eps <= 0.16
    assert 0.05 <= test_eps / total_eps <= 0.16


def test_build_asr_segments_respects_model_window_gaps_and_ineligible_barriers() -> None:
    cues = [
        build_gold_cue(
            cue_index=1, source_index=1, start_s=1.0, end_s=5.0,
            display_text="おはよう", alignment_text="おはよう元気？",
            local_residual_s=0.02, flags_csv="", is_series_repeat=False,
        ),
        build_gold_cue(
            cue_index=2, source_index=2, start_s=5.8, end_s=10.0,
            display_text="うん、すごく元気だよ", alignment_text="うん、すごく元気だよ",
            local_residual_s=0.03, flags_csv="", is_series_repeat=False,
        ),
        # Ineligible barrier cue (flagged)
        build_gold_cue(
            cue_index=3, source_index=3, start_s=10.5, end_s=12.0,
            display_text="ハァ ハァ", alignment_text="ハァ ハァ",
            local_residual_s=0.05, flags_csv="repetitive_kana", is_series_repeat=False,
        ),
        build_gold_cue(
            cue_index=4, source_index=4, start_s=12.5, end_s=16.0,
            display_text="行こうか", alignment_text="そろそろ行こうか",
            local_residual_s=0.01, flags_csv="", is_series_repeat=False,
        ),
    ]

    # 28s window merges cues 1+2, breaks at ineligible cue 3, then emits cue 4
    merged = build_asr_segments(cues, max_segment_s=28.0, max_gap_s=1.5, pad_s=0.1, audio_duration_s=20.0)
    assert len(merged) == 2
    assert merged[0].cue_indices == (1, 2)
    assert merged[0].start_s == 0.9
    assert merged[0].end_s == 10.1
    assert merged[0].text == "おはよう元気？うん、すごく元気だよ"
    assert merged[1].cue_indices == (4,)

    # Tight 6s window keeps cues 1 and 2 separate
    tight = build_asr_segments(cues, max_segment_s=6.0, max_gap_s=1.5)
    assert [s.cue_indices for s in tight] == [(1,), (2,), (4,)]

    # Single-cue mode (max_segment_s=None) emits 1:1 eligible cues
    single = build_asr_segments(cues, max_segment_s=None)
    assert [s.cue_indices for s in single] == [(1,), (2,), (4,)]


def test_publish_gold_manifests_and_dagster_registration() -> None:
    cue = build_gold_cue(
        cue_index=1, source_index=1, start_s=1.25, end_s=3.5,
        display_text="こんにちは", alignment_text="こんにちは世界",
        local_residual_s=0.01, flags_csv="", is_series_repeat=False,
    )
    srt = render_gold_srt([cue])
    assert "00:00:01,250 --> 00:00:03,500" in srt
    assert "こんにちは世界" in srt

    manifest = make_episode_manifest(
        meta={
            "canonical_id": "canonical-abc",
            "namespace": "anilist",
            "series_id": "100",
            "episode": "1",
            "source_ext": "srt",
            "subtitle_id": "sub-1",
            "subtitle_sha256": "deadbeef",
            "audio_capture_id": "cap-1",
            "audio_sha256": "cafebabe",
            "audio_object_bucket": "ja-media-prod",
            "audio_object_key": "audio/1.opus",
            "audio_codec": "opus",
            "audio_duration_s": 1440.0,
            "local_mad_s": 0.04,
            "local_inlier_ratio_1s": 0.96,
        },
        split="train",
        cues=(cue,),
        source_recipe_version="cohere-transcribe-2-pass2-v3",
    )
    store = _FakeS3Store()
    rows = publish_gold_manifests([manifest], store=store, max_workers=1)
    assert len(rows) == 1
    assert rows[0].srt_object_key.endswith("/canonical-abc.srt")
    assert rows[0].manifest_object_key.endswith("/canonical-abc.json")
    parsed = json.loads(store.objects[rows[0].manifest_object_key][0])
    assert parsed["split"] == "train"
    assert len(parsed["cues"]) == 1

    defs = build_definitions()
    keys = {key.to_user_string() for key in defs.resolve_all_asset_keys()}
    assert "canonical_aligned_subtitles" in keys
