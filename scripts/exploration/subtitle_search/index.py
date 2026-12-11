"""Disposable trigram index; remote reads stay behind the existing audio SDK.

Only embedded Japanese subtitles are eligible: their times share the audio's
source clock. An arbitrary external subtitle could be out of sync. Refreshes
commit atomically, including removal of vanished episodes. A failed refresh
keeps the last complete corpus available for offline search.
"""

from __future__ import annotations

import hashlib
import html
import json
import re
import sqlite3
import unicodedata
from contextlib import closing
from pathlib import Path
from typing import Callable
from urllib.parse import urlsplit

from ja_media_core.transcripts import parse_srt


def clean(text: str) -> str:
    """Remove display markup, retaining readable cue text and line breaks."""
    return html.unescape(re.sub(r"<[^>]+>|\{[^}]*\}", "", text)).strip()


def normalize(text: str) -> str:
    """Fold compatibility forms and case, ignoring whitespace across cue lines."""
    return "".join(unicodedata.normalize("NFKC", text).casefold().split())


def audio_url(base: str, path: str) -> str:
    """Accept only relative content routes from the configured audio service."""
    parsed = urlsplit(path)
    if parsed.scheme or parsed.netloc or not path.startswith("/series/"):
        raise ValueError("Unexpected audio content route")
    return base.rstrip("/") + path


class Store:
    """Open short-lived connections so UI and worker threads never share one."""

    def __init__(self, path: Path):
        self.path = path

    def connect(self) -> sqlite3.Connection:
        db = sqlite3.connect(self.path, timeout=30)
        db.row_factory = sqlite3.Row
        return db

    def initialize(self) -> None:
        with closing(self.connect()) as db, db:
            db.executescript("""
                PRAGMA journal_mode=WAL;
                CREATE TABLE IF NOT EXISTS episode (
                    key TEXT PRIMARY KEY, fingerprint TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS cue (
                    id INTEGER PRIMARY KEY, episode TEXT NOT NULL,
                    ordinal INTEGER NOT NULL, anilist INTEGER NOT NULL,
                    episode_key TEXT NOT NULL, title TEXT NOT NULL,
                    start REAL NOT NULL, end REAL NOT NULL, text TEXT NOT NULL,
                    normalized TEXT NOT NULL, audio TEXT NOT NULL
                );
                CREATE INDEX IF NOT EXISTS cue_episode ON cue(episode, ordinal);
                CREATE VIRTUAL TABLE IF NOT EXISTS cue_fts USING fts5(
                    normalized, content='cue', content_rowid='id', tokenize='trigram'
                );
                CREATE TRIGGER IF NOT EXISTS cue_insert AFTER INSERT ON cue BEGIN
                    INSERT INTO cue_fts(rowid, normalized) VALUES(new.id, new.normalized);
                END;
                CREATE TRIGGER IF NOT EXISTS cue_delete AFTER DELETE ON cue BEGIN
                    INSERT INTO cue_fts(cue_fts, rowid, normalized)
                    VALUES('delete', old.id, old.normalized);
                END;
            """)

    def summary(self) -> str:
        with closing(self.connect()) as db:
            row = db.execute(
                "SELECT count(*), count(DISTINCT episode), count(DISTINCT anilist) FROM cue"
            ).fetchone()
        return f"{row[0]:,} lines · {row[1]} episodes · {row[2]} series"

    def refresh(self, client, progress: Callable[[str], None] = lambda _: None) -> str:
        """Choose the first Japanese stream per episode; reuse unchanged payloads.

        Inventory membership is the shared derived library, not ABS playback
        progress. No external subtitles, corpus expansion, or remote writes.
        """
        inventory = client.inventory()
        selected = []
        missing = 0
        for series in inventory.series:
            progress(f"Checking {series.title}…")
            for episode in client.episodes(series.anilist_id):
                tracks = sorted(
                    (s for s in episode.subtitles if (s.language or "").lower()
                     in {"ja", "jpn", "jp", "japanese"}),
                    key=lambda s: s.subtitle_id,
                )
                if not tracks or not episode.artifacts:
                    missing += 1
                    continue
                track = tracks[0]
                artifact = sorted(episode.artifacts, key=lambda a: a.profile)[0]
                key = f"{series.anilist_id}:{episode.episode_key}"
                url = audio_url(client.base_url, artifact.content_url)
                fingerprint = hashlib.sha256(json.dumps([
                    track.subtitle_id, track.sha256, track.size_bytes, url,
                    series.title, artifact.sha256, artifact.created_at,
                ]).encode()).hexdigest()
                selected.append((key, fingerprint, series, episode, track, url))
        # Network failures during payload downloads roll back the entire refresh.
        with closing(self.connect()) as db, db:
            db.execute("BEGIN IMMEDIATE")
            keep = set()
            for key, fingerprint, series, episode, track, url in selected:
                keep.add(key)
                previous = db.execute(
                    "SELECT fingerprint FROM episode WHERE key=?", (key,)
                ).fetchone()
                if previous and previous[0] == fingerprint and track.sha256:
                    continue
                progress(f"Indexing {series.title} · episode {episode.episode_key}…")
                payload = client.subtitle_content(
                    series.anilist_id, episode.episode_key, track.subtitle_id
                )
                if track.sha256 and hashlib.sha256(payload).hexdigest() != track.sha256:
                    raise ValueError(f"Subtitle checksum changed for {key}; retry refresh")
                cues = parse_srt(payload.decode("utf-8-sig"))
                rows = []
                for ordinal, cue in enumerate(cues):
                    text = clean(cue.text)
                    if text and cue.end_s > cue.start_s >= 0:
                        rows.append((key, ordinal, series.anilist_id, episode.episode_key,
                                     series.title, cue.start_s, cue.end_s, text,
                                     normalize(text), url))
                if not rows:
                    raise ValueError(f"No usable subtitle lines for {key}")
                db.execute("DELETE FROM cue WHERE episode=?", (key,))
                db.executemany(
                    "INSERT INTO cue(episode,ordinal,anilist,episode_key,title,start,end,"
                    "text,normalized,audio) VALUES(?,?,?,?,?,?,?,?,?,?)", rows,
                )
                db.execute("INSERT OR REPLACE INTO episode VALUES(?,?)", (key, fingerprint))
            for row in db.execute("SELECT key FROM episode").fetchall():
                if row[0] not in keep:
                    db.execute("DELETE FROM cue WHERE episode=?", (row[0],))
                    db.execute("DELETE FROM episode WHERE key=?", (row[0],))
        return f"Updated · {self.summary()} · {missing} episodes without Japanese subtitles/audio"

    def search(self, query: str, limit: int = 200) -> list[dict]:
        """Literal substring search: FTS for 3+ characters, scan for short queries."""
        term = normalize(query)
        if not term:
            return []
        with closing(self.connect()) as db:
            if len(term) >= 3:
                phrase = '"' + term.replace('"', '""') + '"'
                rows = db.execute(
                    "SELECT cue.* FROM cue JOIN cue_fts ON cue.id=cue_fts.rowid "
                    "WHERE cue_fts MATCH ? AND instr(cue.normalized,?)>0 "
                    "ORDER BY anilist,episode_key,ordinal LIMIT ?",
                    (phrase, term, limit),
                ).fetchall()
            else:
                rows = db.execute(
                    "SELECT * FROM cue WHERE instr(normalized,?)>0 "
                    "ORDER BY anilist,episode_key,ordinal LIMIT ?", (term, limit),
                ).fetchall()
        return [dict(row) for row in rows]

    def context(self, hit: dict) -> list[dict]:
        with closing(self.connect()) as db:
            rows = db.execute(
                "SELECT * FROM cue WHERE episode=? AND ordinal BETWEEN ? AND ? "
                "ORDER BY ordinal", (hit["episode"], hit["ordinal"] - 2, hit["ordinal"] + 2),
            ).fetchall()
        return [dict(row) for row in rows]
