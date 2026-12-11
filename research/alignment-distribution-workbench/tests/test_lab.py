import json
import asyncio
from pathlib import Path

import httpx
import pytest

from qwen3_distribution_review.lab import LabController, create_lab


@pytest.fixture
def anyio_backend() -> str:
    return "asyncio"


@pytest.mark.anyio
async def test_lab_discovers_readable_source_and_starts_without_campaign_id_input(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    output = _prepared_slice(tmp_path)
    campaign_root = tmp_path / "campaigns"
    monkeypatch.setattr(LabController, "_process", lambda *args: None)
    app = create_lab(
        source_roots=[output], campaign_root=campaign_root,
        adapter_url="http://adapter.invalid", concurrency=32,
        audio_sources=[],
    )
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        index = await client.get("/lab")
        assert index.status_code == 200
        assert "Beck 01 · Netflix" in index.text
        assert "1 reviewed crop target" in index.text
        assert "Demucs vocals first" in index.text
        controller = app.state.controller
        selected = next(
            item for item in controller.sources() if item.source_kind == "prepared"
        )
        started = await client.post("/lab/start", data={
            "source": f"{selected.source_key}|{selected.case_name}",
            "sample_count": "20",
        })
        assert started.status_code == 303
        assert started.headers["location"].startswith("/lab/run/")
        for _ in range(100):
            if controller.active is not None and list(campaign_root.glob("*/manifest.json")):
                break
            await asyncio.sleep(.01)
        assert len(list(campaign_root.glob("*/manifest.json"))) == 1
        review = await client.get("/review/")
        assert review.status_code == 200
        assert "Review cues awaiting judgment" in review.text


@pytest.mark.anyio
async def test_lab_offers_cached_real_cohort_without_a_prepared_slice(
    tmp_path: Path,
) -> None:
    cases = tmp_path / "cases.toml"
    cases.write_text(
        'schema_version = 1\n[[case]]\nname = "beck-01-netflix-cleaned"\n'
        'namespace = "anilist"\nseries_id = "57"\nepisode = "1"\n'
        'subtitle_id = "subtitle-1"\nsubtitle_source_sha256 = "abc"\n',
        encoding="utf-8",
    )
    audio_cache = tmp_path / "audio-cache"
    audio_cache.mkdir()
    (audio_cache / (
        "9a9714572ed777f8ea7993f43fecd63ff0e0654e53f492d859a4d53ffdd37a5d.ac3"
    )).write_bytes(b"cached")
    app = create_lab(
        source_roots=[tmp_path / "absent"],
        campaign_root=tmp_path / "campaigns",
        adapter_url="http://adapter.invalid",
        repo_root=tmp_path,
        cases_path=cases,
        data_config=tmp_path / "data.toml",
        audio_cache_root=audio_cache,
    )
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        index = await client.get("/lab")

    assert index.status_code == 200
    assert "BECK · episode 1 · pinned forced-aligner cache" in index.text
    assert "canonical audio already cached" in index.text
    assert "Fresh canonical mix" in index.text
    assert "one episode per usable series" in index.text
    assert "Demucs vocals first" in index.text
    assert "No prepared slices" not in index.text


def _prepared_slice(root: Path) -> Path:
    project = root / "forced-alignment-retiming"
    output = project / "output" / "slice-1"
    case_name = "anilist-57-e01-f9769b7926c8"
    case_root = output / case_name
    case_root.mkdir(parents=True)
    (project / "cases.toml").write_text(
        '[[case]]\nname = "beck-01-netflix-cleaned"\nseries_id = "57"\nepisode = "1"\n',
        encoding="utf-8",
    )
    (project / "edge-dialogue-targets.json").write_text(json.dumps({
        "targets": [{"case": case_name, "source_index": 3}],
    }), encoding="utf-8")
    audio = case_root / "episode.ac3"
    audio.write_bytes(b"fixture")
    cues = [
        {
            "cue_id": f"cue-{index}", "source_index": index,
            "source_start_s": 100 + index * 10, "source_end_s": 102 + index * 10,
            "alignment_text": f"これは実際形式の台詞です{index}",
            "cleaning_decision": "as_is", "flags": [], "cleaning_reasons": [],
        }
        for index in range(20)
    ]
    (case_root / "cues.jsonl").write_text(
        "".join(json.dumps(row, ensure_ascii=False) + "\n" for row in cues), encoding="utf-8"
    )
    (case_root / "case.json").write_text(json.dumps({
        "schema_name": "ja-media.forced-alignment.case",
        "case": case_name,
        "cleaned_subtitle": {"input_cues": "cues.jsonl"},
        "audio": {
            "duration_s": 400, "relative_path": "episode.ac3",
            "object_bucket": "bronze", "object_key": "episode.ac3",
            "sha256": "a" * 64, "codec": "ac3",
        },
    }), encoding="utf-8")
    slice_path = output / "slice.json"
    slice_path.write_text(json.dumps({
        "schema_name": "ja-media.forced-alignment.prepared-slice",
        "schema_version": "1.0.0", "episode": 1,
        "cases": [{"case": case_name, "case_manifest": str(case_root / "case.json")}],
    }), encoding="utf-8")
    return project / "output"
