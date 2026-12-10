from __future__ import annotations

import os
from pathlib import Path

from audio_cache import AudioCache


def test_audio_cache_lru_eviction_respects_protected_and_tmp_files(tmp_path: Path) -> None:
    cfg = tmp_path / "config.toml"
    cfg.write_text(
        '[bronze]\nendpoint_url = "http://localhost:3900"\nbucket = "b"\nprefix = "p"\n',
        encoding="utf-8",
    )
    cache_dir = tmp_path / "cache"
    cache = AudioCache(root=cache_dir, data_config_path=cfg, max_bytes=25)

    oldest = cache_dir / f"{'a' * 64}.ac3"
    middle = cache_dir / f"{'b' * 64}.ac3"
    newest = cache_dir / f"{'c' * 64}.ac3"
    inflight_tmp = cache_dir / ".inflight.tmp"

    for idx, path in enumerate((oldest, middle, newest), start=1):
        path.write_bytes(b"x" * 10)
        os.utime(path, (1000 + idx, 1000 + idx))
    inflight_tmp.write_bytes(b"x" * 50)

    evicted = cache.evict_if_needed(protected={newest})
    assert evicted == 1
    assert not oldest.exists()
    assert middle.exists()
    assert newest.exists()
    assert inflight_tmp.exists()
