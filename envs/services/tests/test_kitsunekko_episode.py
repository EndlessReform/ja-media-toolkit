from __future__ import annotations

from ja_media_services.kitsunekko_subtitles.episode import matches_runtime_episode


def test_matches_runtime_episode_prefers_indexed_episode_local_over_crc32_hash() -> None:
    crc_collision_row = {
        "filename": "[Group] Show - 01 [E23AD666].srt",
        "episode_local": 1,
    }
    assert matches_runtime_episode(crc_collision_row, 1) is True
    assert matches_runtime_episode(crc_collision_row, 23) is False


def test_matches_runtime_episode_falls_back_to_ptn_when_episode_local_missing() -> None:
    unindexed_row = {
        "filename": "[Group] GANTZ.S01E16.ja[cc].srt",
        "episode_local": None,
    }
    assert matches_runtime_episode(unindexed_row, 16) is True
    assert matches_runtime_episode(unindexed_row, 17) is False
