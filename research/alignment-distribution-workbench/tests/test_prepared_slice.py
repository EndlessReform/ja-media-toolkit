import json
from pathlib import Path

from qwen3_distribution_review.io import read_jsonl
from qwen3_distribution_review.prepared_slice import plan_prepared_slice


def test_plans_real_prepared_case_and_window_members(tmp_path: Path) -> None:
    case_name = "anilist-57-e01-test"
    case_root = tmp_path / case_name
    inputs = case_root / "inputs"
    audio_dir = case_root / "audio"
    inputs.mkdir(parents=True)
    audio_dir.mkdir()
    (audio_dir / "episode.ac3").write_bytes(b"prepared-audio")
    records = [_record(index) for index in range(1, 7)]
    (inputs / "input-cues.jsonl").write_text(
        "".join(json.dumps(row, ensure_ascii=False) + "\n" for row in records),
        encoding="utf-8",
    )
    (case_root / "case.json").write_text(json.dumps({
        "case": case_name,
        "audio": {
            "object_bucket": "bronze",
            "object_key": "audio/episode.ac3",
            "sha256": "a" * 64,
            "codec": "ac3",
            "duration_s": 700,
            "relative_path": "audio/episode.ac3",
        },
        "cleaned_subtitle": {"input_cues": "inputs/input-cues.jsonl"},
    }), encoding="utf-8")
    slice_path = tmp_path / "slice.json"
    slice_path.write_text(json.dumps({
        "schema_name": "ja-media.forced-alignment.prepared-slice",
        "cases": [{"case": case_name, "case_manifest": str(case_root / "case.json")}],
    }), encoding="utf-8")

    result = plan_prepared_slice(
        slice_path,
        tmp_path / "campaigns",
        case_name=case_name,
        source_indexes=[3],
        sample_count=2,
        placements=3,
        window_s=60,
    )

    campaign = Path(result["campaign_dir"])
    requests = read_jsonl(campaign / "requests.jsonl")
    assert result["status"] == "ready-experimental"
    assert result["request_count"] == 6
    assert result["audio_sources"] == [{
        "object_bucket": "bronze",
        "object_key": "audio/episode.ac3",
        "sha256": "a" * 64,
        "codec": "ac3",
    }]
    assert all(request["tokens"] for request in requests)
    target_requests = [request for request in requests if request["cue_id"] == "cue:3"]
    assert len(target_requests) == 3
    assert {token["group_id"] for token in target_requests[1]["tokens"]} == {"cue:3"}


def _record(index: int) -> dict:
    start = index * 100.0
    return {
        "cue_id": f"cue:{index}",
        "source_index": index,
        "cleaned_index": index,
        "source_start_s": start,
        "source_end_s": start + 2,
        "alignment_text": f"これは実際の台詞です{index}",
        "cleaning_decision": "as_is",
        "cleaning_reasons": [],
        "flags": [],
    }
