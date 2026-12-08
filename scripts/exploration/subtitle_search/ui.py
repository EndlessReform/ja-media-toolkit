"""Textual search UI and bounded, local-player cue playback."""

from __future__ import annotations

import shutil
import subprocess
from pathlib import Path

from rich.text import Text
from textual import work
from textual.app import App, ComposeResult
from textual.containers import Horizontal, Vertical, VerticalScroll
from textual.screen import ModalScreen
from textual.widgets import Button, DataTable, Footer, Header, Input, Static

from ja_media_core.anime_audio import HttpAnimeAudioClient
from subtitle_search.index import Store


def timestamp(seconds: float) -> str:
    minutes, seconds = divmod(int(seconds), 60)
    return f"{minutes:02}:{seconds:02}"


class LineModal(ModalScreen):
    """Show five cues, auto-play the selected cue, and stop on dismissal."""

    BINDINGS = [("escape", "close", "Close"), ("space", "play", "Replay")]

    def __init__(self, hit: dict, context: list[dict]):
        super().__init__()
        self.hit = hit
        self.context = context
        self.player = None

    def compose(self) -> ComposeResult:
        with Vertical(id="dialog"):
            yield Static(Text(
                f"{self.hit['title']} · episode {self.hit['episode_key']} · "
                f"{timestamp(self.hit['start'])} · AniList {self.hit['anilist']}"
            ))
            with VerticalScroll(id="context"):
                for cue in self.context:
                    selected = cue["id"] == self.hit["id"]
                    yield Static(Text(
                        f"{'▶' if selected else ' '} {timestamp(cue['start'])}  {cue['text']}",
                        style="bold cyan" if selected else "dim",
                    ))
            yield Static("", id="play-status", markup=False)
            with Horizontal():
                yield Button("Replay line", id="play", variant="primary")
                yield Button("Stop", id="stop")
                yield Button("Close", id="close")

    def on_mount(self) -> None:
        self.action_play()

    def stop(self) -> None:
        if self.player is not None and self.player.poll() is None:
            self.player.terminate()
            try:
                self.player.wait(timeout=1)
            except subprocess.TimeoutExpired:
                self.player.kill()
                self.player.wait()
        self.player = None

    def action_play(self) -> None:
        self.stop()
        start = max(0, self.hit["start"] - 0.15)
        duration = self.hit["end"] - start + 0.25
        if player := shutil.which("mpv"):
            command = [player, "--no-video", "--no-terminal", "--no-config",
                       f"--start={start}", f"--length={duration}", self.hit["audio"]]
        elif player := shutil.which("ffplay"):
            command = [player, "-nodisp", "-autoexit", "-loglevel", "error",
                       "-ss", str(start), "-t", str(duration), self.hit["audio"]]
        else:
            self.query_one("#play-status", Static).update("Install mpv or ffplay to hear lines.")
            return
        try:
            self.player = subprocess.Popen(
                command, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
            )
            self.query_one("#play-status", Static).update("Playing selected line…")
            self.set_timer(1, self.check_player)
        except OSError as error:
            self.query_one("#play-status", Static).update(f"Cannot start player: {error}")

    def check_player(self) -> None:
        if self.player is None:
            return
        result = self.player.poll()
        if result is None:
            self.set_timer(0.5, self.check_player)
        else:
            self.query_one("#play-status", Static).update(
                "Playback finished · Space to replay" if result == 0
                else "Playback failed · check the audio service connection and player"
            )

    def action_close(self) -> None:
        self.stop()
        self.dismiss()

    def on_unmount(self) -> None:
        self.stop()

    def on_button_pressed(self, event: Button.Pressed) -> None:
        if event.button.id == "play":
            self.action_play()
        elif event.button.id == "stop":
            self.stop()
            self.query_one("#play-status", Static).update("Stopped")
        else:
            self.action_close()


class SearchApp(App):
    """Search a local snapshot while startup refresh runs in a worker thread."""

    TITLE = "Watched Japanese · subtitle search"
    CSS = """
    #query { margin: 1 2; }
    #status, #matches { height: auto; margin: 0 2 1 2; }
    #results { height: 1fr; margin: 0 2; }
    LineModal { align: center middle; background: $background 70%; }
    #dialog { width: 90%; max-width: 110; height: 80%; border: round cyan; padding: 1 2; }
    #dialog > Static { height: auto; margin-bottom: 1; }
    #context { height: 1fr; }
    #context Static { height: auto; margin-bottom: 1; }
    #dialog Horizontal { height: 3; }
    #dialog Button { margin-right: 1; }
    """
    BINDINGS = [("ctrl+q", "quit", "Quit"), ("ctrl+r", "refresh", "Refresh"),
                ("slash", "focus_search", "Search")]

    def __init__(self, cache: Path, *, base_url: str | None = None, offline=False):
        super().__init__()
        self.store = Store(cache)
        self.base_url = base_url
        self.offline = offline
        self.refreshing = False
        self.hits = []

    def compose(self) -> ComposeResult:
        yield Header()
        yield Input(placeholder="Grammar or vocab · literal substring · Enter to search", id="query")
        yield Static(self.store.summary(), id="status", markup=False)
        yield Static("Enter a word or phrase. ↑/↓ then Enter, or click a row, to hear it.", id="matches", markup=False)
        yield DataTable(id="results", cursor_type="row")
        yield Footer()

    def on_mount(self) -> None:
        table = self.query_one(DataTable)
        table.add_column("Series", width=28)
        table.add_column("Episode", width=8)
        table.add_column("Time", width=7)
        table.add_column("Line")
        self.query_one(Input).focus()
        if not self.offline:
            self.action_refresh()

    def action_focus_search(self) -> None:
        self.query_one(Input).focus()

    def action_refresh(self) -> None:
        if not self.refreshing:
            self.refreshing = True
            self.refresh_index()

    @work(thread=True)
    def refresh_index(self) -> None:
        try:
            client = HttpAnimeAudioClient(self.base_url)
            message = self.store.refresh(
                client, lambda text: self.call_from_thread(self.set_status, text)
            )
        except Exception as error:
            # Avoid rendering configured URLs or network diagnostics with host details.
            message = f"Refresh failed ({type(error).__name__}) · using cached index · Ctrl+R to retry"
        self.call_from_thread(self.finish_refresh, message)

    def set_status(self, message: str) -> None:
        self.query_one("#status", Static).update(message)

    def finish_refresh(self, message: str) -> None:
        self.refreshing = False
        self.set_status(message)
        self.run_search()

    def on_input_submitted(self) -> None:
        self.run_search()
        if self.hits:
            self.query_one(DataTable).focus()

    def run_search(self) -> None:
        query = self.query_one(Input).value
        self.hits = self.store.search(query, limit=201)
        truncated = len(self.hits) > 200
        self.hits = self.hits[:200]
        table = self.query_one(DataTable)
        table.clear()
        for index, hit in enumerate(self.hits):
            table.add_row(Text(hit["title"]), hit["episode_key"], timestamp(hit["start"]),
                          Text(hit["text"].replace("\n", " / ")), key=str(index))
        self.query_one("#matches", Static).update(
            f"{len(self.hits)}{'+' if truncated else ''} matches · "
            "literal text, no lemmatization · click/Enter for context + audio"
        )

    def on_data_table_row_selected(self, event: DataTable.RowSelected) -> None:
        hit = self.hits[int(event.row_key.value)]
        self.push_screen(LineModal(hit, self.store.context(hit)))
