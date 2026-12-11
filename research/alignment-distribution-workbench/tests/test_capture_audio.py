import hashlib
import json
from pathlib import Path

import pytest

from qwen3_distribution_review.capture_audio import resolve_capture_audio


class _MissingCache:
    def resolve(self, audio_id: str) -> Path:
        raise FileNotFoundError(audio_id)


def test_resolves_only_pinned_checksum_under_source_root(tmp_path: Path) -> None:
    source_root = tmp_path / "sources"
    source_root.mkdir()
    audio = source_root / "vocals.wav"
    audio.write_bytes(b"vocals")
    digest = hashlib.sha256(b"vocals").hexdigest()
    campaign = tmp_path / "campaign"
    campaign.mkdir()
    (campaign / "sample.jsonl").write_text(json.dumps({
        "audio_id": digest,
        "source_path": str(audio),
    }) + "\n", encoding="utf-8")

    resolved = resolve_capture_audio(
        _MissingCache(), campaign, digest, local_source_root=source_root
    )

    assert resolved == audio


def test_rejects_path_outside_source_root(tmp_path: Path) -> None:
    source_root = tmp_path / "sources"
    source_root.mkdir()
    audio = tmp_path / "outside.wav"
    audio.write_bytes(b"vocals")
    digest = hashlib.sha256(b"vocals").hexdigest()
    campaign = tmp_path / "campaign"
    campaign.mkdir()
    (campaign / "sample.jsonl").write_text(json.dumps({
        "audio_id": digest,
        "source_path": str(audio),
    }) + "\n", encoding="utf-8")

    with pytest.raises(ValueError, match="leaves"):
        resolve_capture_audio(
            _MissingCache(), campaign, digest, local_source_root=source_root
        )
