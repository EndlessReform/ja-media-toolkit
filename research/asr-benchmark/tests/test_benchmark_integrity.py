"""Offline checks for the benchmark comparisons used in anime model selection."""

import json
from pathlib import Path
from struct import pack
import wave

from asr_benchmark.dataset import _slice_clip
from asr_benchmark.metrics import score_predictions
from asr_benchmark.splicer import AsrSegment, StitchedSuperSegment, render_stitched_clip
from asr_benchmark.triage import DEFAULT_MODELS, collect_error_items


def test_retries_and_no_words_count_dialogue_once(tmp_path: Path) -> None:
    """No speech costs a deletion, whereas an unavailable API changes coverage."""

    def write(path, rows):
        path.write_text("".join(json.dumps(row) + "\n" for row in rows))

    manifest = [
        dict(
            segment_id=str(i),
            canonical_id="ep",
            series_id="1",
            source_ext="ass",
            start_s=i,
            end_s=i + 1,
            duration_s=1,
            cue_count=1,
            ref_text="あい",
        )
        for i in range(5)
    ]
    write(tmp_path / "manifest.jsonl", manifest)
    no_words = "ASR_RESPONSE_HAVE_NO_WORDS"
    attempts = [
        ("0", "", "HTTP 429"),
        ("0", "あい", None),
        ("0", "", no_words),
        ("1", "", no_words),
        ("1", "あ", None),
        ("2", "", no_words),
        ("2", "", no_words),
        ("3", "", "HTTP 402"),
        # Segment 4 has no prediction.
    ]
    for _, stem in DEFAULT_MODELS:
        path = tmp_path / f"{stem}.jsonl"
        write(path, [dict(segment_id=i, hyp_text=h, error=e) for i, h, e in attempts])

    result = score_predictions(tmp_path, path)
    assert result["missing_or_error_segments"] == 2
    assert result["scored_segments"] == 3
    for metric in ("surface", "reading"):
        assert result[metric]["ref_chars"] == 6
        assert result[metric]["del_rate"] == result[metric]["cer"] == 0.5
    items = collect_error_items(tmp_path, tmp_path, min_reading_cer=0)
    assert [item["segment_id"] for item in items] == ["0", "1", "2"]
    for item, expected in zip(items, ["あい", "あ", ""], strict=True):
        assert all(m["hyp"] == expected for m in item["models"])


def test_natural_and_stitched_clips_keep_exact_samples(tmp_path: Path) -> None:
    """Distinct levels expose wrong offsets, leaked gaps and repeated edges."""
    source = tmp_path / "source.wav"
    clip = tmp_path / "clip.wav"
    first, second = pack("<h", 1000) * 4000, pack("<h", -1000) * 4000
    excluded = pack("<h", 2000) * 4000
    with wave.open(str(source), "wb") as audio:
        audio.setparams((1, 2, 16000, 0, "NONE", ""))
        audio.writeframes(excluded + first + excluded + second + excluded)

    _slice_clip(source, clip, start_s=0.25, end_s=0.5, audio_format="wav")
    with wave.open(str(clip)) as audio:
        assert audio.readframes(audio.getnframes()) == first

    spans = (
        AsrSegment(1, 0.25, 0.5, 0.25, "あ", (1,)),
        AsrSegment(2, 0.75, 1.0, 0.25, "い", (3,)),
    )
    render_stitched_clip(
        source,
        clip,
        super_seg=StitchedSuperSegment(0, spans, 0.9, 2, "あ い"),
        splice_silence_s=0.4,
        audio_format="wav",
    )
    with wave.open(str(clip)) as audio:
        assert audio.readframes(audio.getnframes()) == first + bytes(6400 * 2) + second
