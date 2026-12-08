"""Batch lookup keeps usable candidates when individual files fail."""

from unittest.mock import Mock, patch

import numpy as np
import pytest

from ja_media_frontend.audio import MaterializedAudio
from ja_media_frontend.subsync.models import RemoteLookupState
from ja_media_frontend.subsync.tui import SubsyncTuiApp


VALID_SRT = b"1\n00:00:01,000 --> 00:00:02,000\nhello\n"
MALFORMED_SRT = "640\nへ？\n".encode()


@pytest.mark.parametrize(
    "contents, expected_ids, skipped",
    [
        ([VALID_SRT, MALFORMED_SRT, VALID_SRT], ["0", "2"], 1),
        ([MALFORMED_SRT, VALID_SRT], ["1"], 1),
        ([MALFORMED_SRT, MALFORMED_SRT], [], 2),
        ([OSError("download failed"), VALID_SRT], ["1"], 1),
    ],
)
def test_startup_skips_failed_files(tmp_path, contents, expected_ids, skipped):
    app = SubsyncTuiApp(
        audio_source=MaterializedAudio(
            source_path=tmp_path / "episode.wav",
            sample_rate=16000,
            samples=np.zeros((16000, 1), dtype=np.int16),
        ),
        tracks=[],
        initial_window_s=10.0,
        remote_state=RemoteLookupState(
            source="anilist", external_id=186497, episode_number=13,
        ),
        download_dir=tmp_path,
        sort_by_language=True,
    )
    client = Mock()
    client.anilist_episode_files.return_value.files = tuple(
        {"subtitle_id": str(i), "filename": f"candidate-{i}.srt", "extension": "srt"}
        for i in range(len(contents))
    )
    client.file_content.side_effect = contents
    with (
        patch.object(app, "_new_subtitle_client", return_value=client),
        patch.object(app, "notify") as notify,
    ):
        app.fetch_remote_tracks_or_exit()

    assert [track.subtitle_id for track in app.tracks] == expected_ids
    assert len(app.cue_indices) == len(expected_ids)
    assert app.remote_state.status == (
        f"fetched {len(expected_ids)} track(s); skipped {skipped} failed file(s)"
    )
    assert notify.call_count == skipped
    assert "candidate-" in notify.call_args.args[0]
    assert app.track_index < max(1, len(app.tracks))


def test_inventory_failure_still_propagates():
    """Only file failures are isolated; an inventory outage remains a lookup error."""

    from ja_media_frontend.subsync.remote import SubsyncRemoteMixin

    app = SubsyncRemoteMixin()
    app.remote_state = RemoteLookupState(
        source="anilist", external_id=186497, episode_number=13,
    )
    app._new_subtitle_client = Mock()
    app._remote_file_list = Mock(side_effect=RuntimeError("inventory unavailable"))
    app._should_offer_manual_pick = Mock(return_value=False)
    with pytest.raises(SystemExit, match="inventory unavailable"):
        app.fetch_remote_tracks_or_exit()
