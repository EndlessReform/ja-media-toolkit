"""End-to-end tests for stateless ``/align/distributions`` capture into the workbench."""

from __future__ import annotations

import base64
import json
from pathlib import Path
import zlib

import httpx
import numpy as np
import pytest

from qwen3_distribution_review import campaign as campaign_module
from qwen3_distribution_review.campaign import plan_campaign, run_campaign
from qwen3_distribution_review.store import CampaignStore
from qwen3_distribution_review.web import create_workbench


def _encode_rows(rows: np.ndarray) -> str:
    raw = np.asarray(rows, dtype="<f2").tobytes(order="C")
    return base64.b64encode(zlib.compress(raw, level=1)).decode("ascii")


def _gaussian_row(center_bin: int, sigma: float = 1.5, classes: int = 5000) -> np.ndarray:
    bins = np.arange(classes, dtype=np.float64)
    probs = np.exp(-0.5 * ((bins - center_bin) / sigma) ** 2)
    probs /= probs.sum()
    return probs.astype("<f2")


@pytest.mark.anyio
async def test_stateless_cohere_capture_roundtrips_into_workbench(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    source_path = tmp_path / "source.json"
    source_path.write_text(
        json.dumps(
            {
                "cues": [
                    {
                        "cue_id": "cohere-cue-1",
                        "series": "full-metal-panic",
                        "audio_id": "a" * 64,
                        "audio_duration_s": 600.0,
                        "start_s": 120.0,
                        "end_s": 122.0,
                        "text": "朝だ 起きて",
                        "tokens": [
                            {"id": "t0", "text": "朝だ", "group_id": "cohere-cue-1", "group_index": 0},
                            {"id": "t1", "text": "起きて", "group_id": "cohere-cue-1", "group_index": 1},
                        ],
                    }
                ]
            }
        ),
        encoding="utf-8",
    )

    plan = plan_campaign(source_path, tmp_path / "campaigns", sample_count=1, placements=3)
    campaign_dir = Path(plan["campaign_dir"])

    seen_paths: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen_paths.append(request.url.path)
        if request.url.path == "/openapi.json":
            return httpx.Response(200, json={"paths": {"/align/distributions": {}}})
        if request.url.path == "/align/distributions":
            body = json.loads(request.content.decode("utf-8"))
            crop_start = float(body["crop_start_s"])
            local_start_bin = max(1, int(round((120.0 - crop_start) / 0.08)))
            rows = np.stack(
                [
                    _gaussian_row(local_start_bin),
                    _gaussian_row(local_start_bin + 10),
                    _gaussian_row(local_start_bin + 12),
                    _gaussian_row(local_start_bin + 25),
                ]
            )
            return httpx.Response(
                200,
                json={
                    "audio_id": body["audio_id"],
                    "crop_start_s": crop_start,
                    "crop_end_s": float(body["crop_end_s"]),
                    "alignments": [
                        {"token_id": "t0", "start_s": local_start_bin * 0.08, "end_s": (local_start_bin + 10) * 0.08, "metadata": {}},
                        {"token_id": "t1", "start_s": (local_start_bin + 12) * 0.08, "end_s": (local_start_bin + 25) * 0.08, "metadata": {}},
                    ],
                    "profile": {"cohere_encoder_s": 0.12},
                    "model": "CohereLabs/cohere-transcribe-2.0",
                    "prompt_layout": "cohere-ctc-posteriors-v1",
                    "step_ms": 80.0,
                    "num_classes": 5000,
                    "shape": list(rows.shape),
                    "rows_fp16_zlib_b64": _encode_rows(rows),
                },
            )
        raise AssertionError(f"unexpected request: {request.url}")

    real_client = httpx.Client

    def patched_client(*args, **kwargs):  # type: ignore[no-untyped-def]
        kwargs["transport"] = httpx.MockTransport(handler)
        return real_client(*args, **kwargs)

    monkeypatch.setattr(campaign_module.httpx, "Client", patched_client)

    summary = run_campaign(campaign_dir, adapter_url="http://cohere.test", concurrency=2)
    assert summary["planned"] == 3
    assert summary["completed_now"] == 3
    assert summary["failed_now"] == 0
    assert "/openapi.json" in seen_paths
    assert seen_paths.count("/align/distributions") == 3

    store = CampaignStore(campaign_dir)
    comparison = store.cue_comparison("cohere-cue-1")
    assert len(comparison["placements"]) == 3
    for placement in comparison["placements"]:
        assert placement["predicted_episode_start_s"] == pytest.approx(120.0, abs=0.1)
        assert placement["predicted_episode_end_s"] == pytest.approx(122.0, abs=0.1)

    app = create_workbench(campaign_dir)
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://test"
    ) as web_client:
        assert (await web_client.get("/")).status_code == 200
        cue_page = await web_client.get("/cue/cohere-cue-1")
        assert cue_page.status_code == 200
        assert "朝だ 起きて" in cue_page.text
        comp_api = await web_client.get("/api/cue/cohere-cue-1/comparison")
        assert comp_api.status_code == 200
        dist_api = await web_client.get(
            "/api/cue/cohere-cue-1/distribution",
            params={"token_id": "t0", "endpoint": "start"},
        )
        assert dist_api.status_code == 200
        dist_json = dist_api.json()
        assert len(dist_json["series"]) == 3
        for series in dist_json["series"]:
            assert series["strength"]["peak_probability"] > 0.1
            assert series["strength"]["normalized_entropy"] > 0.0
            assert len(series["probabilities"]) == 750
