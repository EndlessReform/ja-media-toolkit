"""Run using the frontend environment and scripts/exploration on PYTHONPATH."""

import asyncio
from types import SimpleNamespace as NS

import pytest
from textual.widgets import DataTable, Input, Static

from subtitle_search.index import Store
from subtitle_search.ui import LineModal, SearchApp


SRT = """1
00:00:01,000 --> 00:00:03,000
<i>仕方がない</i>

2
00:00:04,000 --> 00:00:06,000
猫が好き\n１００％ [literal]

3
00:00:07,000 --> 00:00:09,000
そういうわけではない
"""


class Client:
    """Small in-memory API double with changing inventory and payload failures."""

    base_url = "http://example.test/api/v1/audio"

    def __init__(self):
        self.series = [NS(anilist_id=1, title="A [series]")]
        self.fetches = []
        self.fail = False

    def inventory(self):
        return NS(series=self.series)

    def episodes(self, anilist):
        tracks = [NS(subtitle_id=id, language=language, sha256=None, size_bytes=1)
                  for id, language in [("stream-1", "eng"), ("stream-3", "jpn"),
                                       ("stream-2", "jpn")]]
        return [NS(episode_key="1", subtitles=tracks, artifacts=[NS(
            profile="portable", sha256=None, created_at="today",
            content_url=f"/series/{anilist}/episodes/1/artifacts/portable/content",
        )])]

    def subtitle_content(self, anilist, episode, track):
        self.fetches.append((anilist, episode, track))
        if self.fail:
            raise ConnectionError("offline")
        return SRT.encode()


@pytest.fixture
def corpus(tmp_path):
    store = Store(tmp_path / "search.db")
    store.initialize()
    client = Client()
    store.refresh(client)
    return store, client


def test_japanese_short_long_and_literal_queries(corpus):
    store, client = corpus
    assert client.fetches == [(1, "1", "stream-2")]
    assert store.search("仕方がない")[0]["text"] == "仕方がない"
    assert len(store.search("猫")) == 1
    assert len(store.search("猫が")) == 1
    assert len(store.search("好き１００")) == 1
    assert len(store.search("100%")) == 1
    assert len(store.search("[literal]")) == 1
    assert store.search("%") and not store.search("*")
    assert not store.search('" OR *')
    assert not store.search("  ")
    hit = store.search("わけではない")[0]
    assert len(store.context(hit)) == 3


def test_failed_refresh_retains_previous_complete_corpus(corpus):
    store, client = corpus
    client.series = [NS(anilist_id=2, title="Replacement")]
    client.fail = True
    with pytest.raises(ConnectionError):
        store.refresh(client)
    assert store.search("猫")[0]["anilist"] == 1
    client.fail = False
    store.refresh(client)
    assert store.search("猫")[0]["anilist"] == 2
    assert len(store.search("猫")) == 1
    client.series = []
    store.refresh(client)
    assert not store.search("猫")


def test_checksums_skip_unchanged_and_reject_changed_payload(corpus):
    import hashlib

    store, client = corpus
    episodes = client.episodes(1)
    chosen = episodes[0].subtitles[2]
    chosen.sha256 = hashlib.sha256(SRT.encode()).hexdigest()
    client.episodes = lambda _: episodes
    store.refresh(client)
    fetches = len(client.fetches)
    store.refresh(client)
    assert len(client.fetches) == fetches
    chosen.sha256 = "0" * 64
    with pytest.raises(ValueError, match="checksum"):
        store.refresh(client)
    assert len(store.search("猫")) == 1


def test_tui_search_modal_replay_stop_and_close(corpus, monkeypatch):
    store, _ = corpus
    commands = []

    class Player:
        def __init__(self, command, **kwargs):
            commands.append(command)
            self.stopped = False

        def poll(self):
            return 0 if self.stopped else None

        def terminate(self):
            self.stopped = True

        def wait(self, **kwargs):
            return 0

    monkeypatch.setattr("subtitle_search.ui.shutil.which", lambda _: "/bin/mpv")
    monkeypatch.setattr("subtitle_search.ui.subprocess.Popen", Player)

    async def scenario():
        app = SearchApp(store.path, offline=True)
        async with app.run_test(size=(120, 40)) as pilot:
            app.query_one(Input).value = "猫"
            await pilot.press("enter")
            await pilot.pause()
            assert app.query_one(DataTable).row_count == 1
            await pilot.press("enter")
            await pilot.pause()
            assert isinstance(app.screen, LineModal)
            assert "--start=3.85" in commands[0]
            assert "--length=2.4" in commands[0]
            await pilot.click("#play")
            assert len(commands) == 2
            await pilot.click("#stop")
            assert app.screen.player is None
            await pilot.press("escape")
            assert not isinstance(app.screen, LineModal)
            # Clicking an actual result row also opens and plays the modal.
            await pilot.click("#results", offset=(5, 1))
            await pilot.pause()
            assert isinstance(app.screen, LineModal)

    asyncio.run(scenario())


def test_startup_worker_refresh(corpus, monkeypatch):
    store, client = corpus
    monkeypatch.setattr("subtitle_search.ui.HttpAnimeAudioClient", lambda _: client)

    async def scenario():
        app = SearchApp(store.path)
        async with app.run_test() as pilot:
            await app.workers.wait_for_complete()
            await pilot.pause()
            assert not app.refreshing
            assert "Updated" in str(app.query_one("#status", Static).render())

    asyncio.run(scenario())
