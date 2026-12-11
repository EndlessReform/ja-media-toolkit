import json
from pathlib import Path

from qwen3_distribution_review.campaign import _capture_concurrency, plan_campaign
from qwen3_distribution_review.catalog import discover_campaigns


def _source(path: Path) -> None:
    cues = []
    for index in range(12):
        cues.append({
            "cue_id": f"cue-{index}",
            "audio_id": f"{index:064x}",
            "audio_duration_s": 900,
            "start_s": 100 + index * 10,
            "end_s": 102 + index * 10,
            "text": f"cue {index}",
            "series": "a" if index % 2 else "b",
            "normalized_entropy": index / 12,
            "agreement": 1 - index / 12,
            "tokens": [{
                "id": f"token-{index}", "text": "台詞", "group_id": f"cue-{index}",
                "group_index": 0, "char_start": 0, "char_end": 2,
            }],
        })
    path.write_text(json.dumps({"cues": cues}), encoding="utf-8")


def test_plan_is_input_pinned_and_reports_exact_bytes(tmp_path: Path) -> None:
    source = tmp_path / "source.json"
    _source(source)
    first = plan_campaign(source, tmp_path / "runs", sample_count=8)
    second = plan_campaign(source, tmp_path / "runs", sample_count=8)

    assert first == second
    assert first["cue_count"] == 8
    assert first["request_count"] == 40
    assert first["projected_fp16_bytes"] == 40 * 2 * 5000 * 2
    assert first["largest_request_fp16_bytes"] == 2 * 5000 * 2
    manifest = json.loads((Path(first["campaign_dir"]) / "manifest.json").read_text())
    assert manifest["experimental"] is True
    assert manifest["status"] == "ready-experimental"
    assert manifest["capture_limits"]["max_campaign_bytes"] <= 100_000_000_000
    assert manifest["capture_limits"]["max_working_bytes"] <= 32_000_000_000
    review = Path(first["campaign_dir"]) / "review" / "human-judgments.jsonl"
    review.write_text('{"cue_id":"cue-1"}\n', encoding="utf-8")
    assert discover_campaigns(tmp_path / "runs")[0].reviewed_count == 1


def test_resource_limit_blocks_without_an_extra_approval_step(tmp_path: Path) -> None:
    source = tmp_path / "source.json"
    _source(source)
    result = plan_campaign(
        source,
        tmp_path / "blocked",
        sample_count=2,
        placements=7,
        max_disk_bytes=1,
    )
    assert result["request_count"] == 14
    assert result["status"] == "blocked-resource-limits"
    assert result["resource_diagnostics"] == [
        "projected campaign artifacts exceed the automatic disk ceiling"
    ]


def test_capture_concurrency_respects_aggregate_ram_without_fixed_throttle() -> None:
    manifest = {
        "capture_limits": {"max_working_bytes": 32_000_000_000},
        "largest_request_working_bytes": 2_000_000_000,
    }
    assert _capture_concurrency(manifest, 32, available_bytes=64_000_000_000) == 16
    manifest["largest_request_working_bytes"] = 100_000_000
    assert _capture_concurrency(manifest, 32, available_bytes=64_000_000_000) == 32
