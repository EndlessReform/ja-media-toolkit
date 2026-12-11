import json
from pathlib import Path

import httpx

from qwen3_distribution_review.demucs_vocals import materialize_vocal_slice
from qwen3_distribution_review.multi_slice import plan_multi_slice


def test_demucs_vocals_materializes_resumable_slice_and_plans(tmp_path: Path) -> None:
    source_slice = _source_slice(tmp_path)
    calls: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(request.url.path)
        if request.url.path == "/jobs/upload":
            assert request.url.params["residual"] == "false"
            assert request.url.params["shift_seed"] == "0"
            assert request.read() == b"mix"
            return httpx.Response(202, json={"status_url": "/jobs/job-1"})
        if request.url.path == "/jobs/job-1":
            return httpx.Response(200, json={
                "id": "job-1",
                "status": "succeeded",
                "vocals_url": "/jobs/job-1/vocals",
                "shift_seed": 0,
                "elapsed_seconds": 1.25,
                "peak_vram_mb": 1234.0,
            })
        if request.url.path == "/jobs/job-1/vocals":
            return httpx.Response(200, content=b"vocals")
        raise AssertionError(request.url)

    with httpx.Client(
        base_url="http://demucs.test", transport=httpx.MockTransport(handler)
    ) as client:
        derived = materialize_vocal_slice(
            source_slice,
            tmp_path / "derived",
            base_url="http://demucs.test",
            client=client,
            poll_seconds=0,
        )
        repeated = materialize_vocal_slice(
            source_slice,
            tmp_path / "derived",
            base_url="http://demucs.test",
            client=client,
            poll_seconds=0,
        )

    assert repeated == derived
    assert calls == ["/jobs/upload", "/jobs/job-1", "/jobs/job-1/vocals"]
    payload = json.loads(derived.read_text(encoding="utf-8"))
    case = json.loads(Path(payload["cases"][0]["case_manifest"]).read_text())
    assert payload["cohort_kind"] == "demucs-vocals"
    assert case["audio"]["codec"] == "wav"
    assert case["audio"]["separation"]["job_id"] == "job-1"
    assert "object_key" not in case["audio"]
    result = plan_multi_slice(
        derived,
        tmp_path / "campaigns",
        sample_count=1,
        placements=1,
        window_s=60,
    )
    assert result["selection"]["source"] == "demucs-vocals"
    sample = json.loads(
        (Path(result["campaign_dir"]) / "sample.jsonl")
        .read_text(encoding="utf-8")
        .splitlines()[0]
    )
    assert "audio_source" not in sample


def _source_slice(root: Path) -> Path:
    case_name = "anilist-57-e1-diverse-cleaned"
    case_root = root / "source" / case_name
    (case_root / "audio").mkdir(parents=True)
    (case_root / "audio" / "episode.ac3").write_bytes(b"mix")
    cues = [{
        "cue_id": "cue-1",
        "source_index": 1,
        "source_start_s": 100,
        "source_end_s": 102,
        "alignment_text": "これは実際の台詞です",
        "cleaning_decision": "as_is",
        "flags": [],
        "cleaning_reasons": [],
    }]
    (case_root / "cues.jsonl").write_text(
        json.dumps(cues[0], ensure_ascii=False) + "\n", encoding="utf-8"
    )
    manifest = case_root / "case.json"
    manifest.write_text(json.dumps({
        "schema_name": "ja-media.forced-alignment.case",
        "case": case_name,
        "cleaned_subtitle": {"input_cues": "cues.jsonl"},
        "audio": {
            "duration_s": 300,
            "relative_path": "audio/episode.ac3",
            "sha256": "a" * 64,
            "codec": "ac3",
            "object_bucket": "bronze",
            "object_key": "episode.ac3",
        },
    }), encoding="utf-8")
    slice_path = root / "source" / "slice.json"
    slice_path.write_text(json.dumps({
        "schema_name": "ja-media.forced-alignment.prepared-slice",
        "schema_version": "1.0.0",
        "cohort_kind": "canonical-diverse-series",
        "cases": [{"case": case_name, "case_manifest": str(manifest)}],
    }), encoding="utf-8")
    return slice_path
