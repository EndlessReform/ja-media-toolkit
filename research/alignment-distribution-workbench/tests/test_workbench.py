import json
from pathlib import Path
import stat

import httpx
import numpy as np
import pytest

from qwen3_distribution_review.agent_review import export_packets
from qwen3_distribution_review.clips import ClipCache
from qwen3_distribution_review.distributions import derive_rows
from qwen3_distribution_review.io import append_jsonl, read_jsonl, write_bytes_atomic, write_json_atomic
from qwen3_distribution_review.plots import render_campaign
from qwen3_distribution_review.resources import resource_defaults
from qwen3_distribution_review.web import create_workbench


@pytest.fixture
def anyio_backend() -> str:
    return "asyncio"


@pytest.mark.anyio
async def test_campaign_pages_and_human_first_reveal(tmp_path: Path) -> None:
    campaign = _campaign(tmp_path)
    export_packets(campaign, round_id="round-1")
    cue = read_jsonl(campaign / "review" / "codex-fanout" / "round-1" / "cues.jsonl")[0]
    packet = json.loads((campaign / "review" / "codex-fanout" / "round-1" / "packet.json").read_text())
    append_jsonl(campaign / "review" / "agent-reviews.jsonl", {
        "schema_version": "codex-review-response:v1",
        "response_id": "round-1:reviewer-01:fixture:v1",
        "review_round_id": "round-1",
        "reviewer_id": "reviewer-01",
        "cue_id": cue["cue_id"],
        "cue_fingerprint": cue["cue_fingerprint"],
        "rubric_sha256": packet["rubric_sha256"],
        "timing_stability": "one_clear_timing",
        "shape_labels": ["single_mode"],
        "failure_category": "none",
        "diagnostic": "All placements share one narrow episode-time peak.",
    })
    transport = httpx.ASGITransport(app=create_workbench(campaign))
    async with httpx.AsyncClient(
        transport=transport, base_url="http://test", follow_redirects=True
    ) as client:
        assert (await client.get("/")).status_code == 200
        assert "QWEN ALIGNMENT LAB" in (await client.get("/")).text
        queue = await client.get("/queue")
        assert queue.status_code == 200
        assert "Review status" in queue.text
        assert "Source subtitle interval" in queue.text
        assert "Sampling group" in queue.text
        assert "Queue position" in queue.text
        assert ">H<" not in queue.text
        assert ">A<" not in queue.text
        assert "0.000</td><td>1.000" not in queue.text
        before = await client.get(f"/cue/{cue['cue_id']}")
        assert "Codex review comparison" not in before.text
        assert "P means placement" in before.text
        assert "Source subtitle reference" in before.text
        assert "Click a colored" in before.text
        assert "Show distribution strength metrics" in before.text
        assert "Opacity shows normalized entropy" in before.text
        assert 'id="chart-audio"' in before.text
        assert 'id="source-window-play"' in before.text
        assert 'data-source-window-url=' in before.text
        request_id = f"{cue['cue_id']}-p1"
        endpoint = await client.get(f"/api/endpoint/{request_id}?row=1")
        assert endpoint.status_code == 200
        assert len(endpoint.json()["probabilities"]) == 5000
        comparison = await client.get(f"/api/cue/{cue['cue_id']}/comparison")
        assert comparison.status_code == 200
        assert len(comparison.json()["placements"]) == 5
        assert comparison.json()["diagnostics"]["widest_placement_disagreement_s"] < .1
        distribution = await client.get(
            f"/api/cue/{cue['cue_id']}/distribution",
            params={"token_id": f"{cue['cue_id']}:tok:0000", "endpoint": "start"},
        )
        assert distribution.status_code == 200
        assert len(distribution.json()["series"]) == 5
        assert "strength" in distribution.json()["series"][0]
        assert {len(row["probabilities"]) for row in distribution.json()["series"]} == {750}
        lazy_path = campaign / "plots" / cue["cue_id"] / "p1.full.png"
        lazy_path.unlink()
        full_plot = await client.get(f"/plot/{cue['cue_id']}/p1?full=true")
        assert full_plot.status_code == 200
        assert full_plot.headers["content-type"] == "image/png"
        assert lazy_path.is_file()

        saved = await client.post(f"/cue/{cue['cue_id']}/judgment", data={
            "timing_stability": "one_clear_timing",
            "crop_edge_attraction": "absent",
            "start_end_plausibility": "plausible",
            "full_rows_added_distinction": "yes",
            "preferred_placement": "p1",
            "diagnostic": "Full rows expose a narrow secondary mode.",
        })
        assert saved.status_code == 200
        assert "Codex review comparison (1)" in saved.text


def test_packet_assigns_four_reviews_per_cue(tmp_path: Path) -> None:
    campaign = _campaign(tmp_path)
    result = export_packets(campaign, round_id="round-2")
    root = Path(result["packet_dir"])
    counts: dict[str, int] = {}
    for assignment in (root / "assignments").glob("*.jsonl"):
        for row in read_jsonl(assignment):
            counts[row["cue_id"]] = counts.get(row["cue_id"], 0) + 1
    assert set(counts.values()) == {4}


def test_atomic_capture_files_are_readable_across_container_uids(tmp_path: Path) -> None:
    binary = tmp_path / "rows" / "request.fp16"
    metadata = tmp_path / "rows" / "request.index.json"
    write_bytes_atomic(binary, b"capture")
    write_json_atomic(metadata, {"status": "captured"})

    assert stat.S_IMODE(binary.stat().st_mode) == 0o666
    assert stat.S_IMODE(metadata.stat().st_mode) == 0o666


def test_chart_audio_uses_exact_registered_token_prediction(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    campaign = _campaign(tmp_path)
    cue_id = "cue-1"
    requests = read_jsonl(campaign / "requests.jsonl")
    relevant = [row for row in requests if row["cue_id"] == cue_id]
    cache = ClipCache(campaign)

    start_s, end_s = cache._registered_token_interval(
        relevant, "p1", f"{cue_id}:tok:0000"
    )

    assert start_s == pytest.approx(101, abs=.08)
    assert end_s == pytest.approx(103, abs=.08)
    called = {}

    def fake_transcode(*args, **kwargs):
        called.update(kwargs)
        return tmp_path / "token.mp3"

    monkeypatch.setattr(cache, "_registered_source", lambda sample: tmp_path / "source.wav")
    monkeypatch.setattr(cache, "_transcode", fake_transcode)
    cache.materialize_token(
        sample={"audio_id": "0" * 64},
        requests=relevant,
        candidate_id="p1",
        token_id=f"{cue_id}:tok:0000",
    )
    assert called == {"padding_s": 0, "minimum_duration_s": .08}


def test_source_window_keeps_source_duration_and_enforces_episode_bounds(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    cache = ClipCache(tmp_path)
    sample = {
        "audio_id": "0" * 64,
        "audio_duration_s": 600,
        "start_s": 101,
        "end_s": 103,
    }
    called = {}

    def fake_transcode(*args, **kwargs):
        called["args"] = args
        called["kwargs"] = kwargs
        return tmp_path / "source-window.mp3"

    monkeypatch.setattr(cache, "_registered_source", lambda row: tmp_path / "source.wav")
    monkeypatch.setattr(cache, "_transcode", fake_transcode)

    cache.materialize_source_window(sample=sample, start_s=110.25)
    assert called["args"][2:] == (110.25, 112.25)
    assert called["kwargs"] == {"padding_s": 0}

    with pytest.raises(ValueError, match="outside the episode"):
        cache.materialize_source_window(sample=sample, start_s=599)


@pytest.mark.anyio
async def test_comparison_marks_isolated_extreme_without_hiding_it(tmp_path: Path) -> None:
    campaign = _campaign(tmp_path)
    compact_path = campaign / "compact" / "cue-1-p5.json"
    compact = json.loads(compact_path.read_text(encoding="utf-8"))
    compact["endpoints"][0]["episode_argmax_s"] += 20
    write_json_atomic(compact_path, compact)
    transport = httpx.ASGITransport(app=create_workbench(campaign))

    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        response = (await client.get("/api/cue/cue-1/comparison")).json()
        marked = [
            row for placement in response["placements"] for row in placement["endpoints"]
            if row["consensus_extreme"]
        ]
        assert len(marked) == 1
        assert marked[0]["placement_id"] == "p5"
        assert marked[0]["excluded_from_fit"] is True
        assert response["diagnostics"]["extreme_outlier_endpoints"] == 1
        assert response["diagnostics"]["excluded_endpoint_count"] == 1
        detail = (await client.get(
            "/api/cue/cue-1/distribution",
            params={"token_id": "cue-1:tok:0000", "endpoint": "start"},
        )).json()
        assert [row["placement_id"] for row in detail["series"] if row["consensus_extreme"]] == ["p5"]
        assert [row["placement_id"] for row in detail["series"] if row["excluded_from_fit"]] == ["p5"]


def _campaign(root: Path) -> Path:
    campaign = root / "test-campaign"
    samples = []
    requests = []
    for cue_number in range(1, 4):
        cue_id = f"cue-{cue_number}"
        sample = {
            "cue_id": cue_id,
            "text": f"実際の形式を模したテスト{cue_number}",
            "audio_id": "0" * 64,
            "audio_duration_s": 600,
            "start_s": 100 + cue_number,
            "end_s": 102 + cue_number,
            "series": "fixture",
            "stratum": "test",
        }
        samples.append(sample)
        midpoint = (sample["start_s"] + sample["end_s"]) / 2
        for placement_index in range(5):
            placement_id = f"p{placement_index + 1}"
            request_id = f"{cue_id}-{placement_id}"
            crop_start = midpoint - (54 - placement_index * 12)
            requests.append({
                "request_id": request_id,
                "cue_id": cue_id,
                "placement_id": placement_id,
                "audio_id": "0" * 64,
                "crop_start_s": crop_start,
                "crop_end_s": crop_start + 60,
                "tokens": [{
                    "id": f"{cue_id}:tok:0000", "text": "台詞",
                    "group_id": cue_id, "group_index": 0,
                }],
            })
            centers = [
                round((sample["start_s"] - crop_start) / .08),
                round((sample["end_s"] - crop_start) / .08),
            ]
            rows = [np.exp(-.5 * ((np.arange(5000) - center) / 12) ** 2) for center in centers]
            matrix = np.asarray([row / row.sum() for row in rows], dtype="<f2")
            summaries = derive_rows(matrix, step_ms=80)
            endpoints = [
                {
                    "row": index,
                    "token_id": f"{cue_id}:tok:0000",
                    "token_text": "台詞",
                    "token_group_id": cue_id,
                    "target_cue": True,
                    "cue_id": cue_id,
                    "endpoint": "start" if index == 0 else "end",
                    "placement_id": placement_id,
                    "crop_start_s": crop_start,
                    "episode_argmax_s": crop_start + summary["argmax_s"],
                    **summary,
                }
                for index, summary in enumerate(summaries)
            ]
            raw = matrix.tobytes()
            write_bytes_atomic(campaign / "rows" / f"{request_id}.fp16", raw)
            write_json_atomic(campaign / "rows" / f"{request_id}.index.json", {
                "shape": [2, 5000], "dtype": "float16", "byte_count": len(raw),
                "rows": endpoints,
            })
            write_json_atomic(campaign / "compact" / f"{request_id}.json", {
                "request_id": request_id, "endpoints": endpoints,
            })
    _jsonl(campaign / "sample.jsonl", samples)
    _jsonl(campaign / "requests.jsonl", requests)
    resources = resource_defaults(root, max_disk_bytes=None, max_working_bytes=None)
    write_json_atomic(campaign / "manifest.json", {
        "schema_version": 1, "status": "test-experimental", "experimental": True,
        "campaign_id": "test-campaign", "request_count": 15,
        "projected_fp16_bytes": 60_000, "capture_limits": resources["limits"],
        "selection": {"timestamp_step_ms": 80, "window_s": 60, "placements": 5},
    })
    (campaign / "review").mkdir(parents=True, exist_ok=True)
    render_campaign(campaign)
    return campaign


def _jsonl(path: Path, rows: list[dict]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("".join(json.dumps(row, ensure_ascii=False) + "\n" for row in rows), encoding="utf-8")
