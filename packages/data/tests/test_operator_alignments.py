"""HTTP route tests for the corpus-grain forced-alignment review workbench."""

from __future__ import annotations

from contextlib import contextmanager
from datetime import UTC, datetime
from pathlib import Path

import duckdb
from fastapi.testclient import TestClient

from ja_media_data.operator.http.app import create_operator_app


class _FakeRepo:
    def __init__(self, connection: duckdb.DuckDBPyConnection) -> None:
        self.connection = connection


class _FakeApp:
    def __init__(self, connection: duckdb.DuckDBPyConnection) -> None:
        self.repository = _FakeRepo(connection)


class _FakeRuntime:
    def __init__(self, connection: duckdb.DuckDBPyConnection) -> None:
        self._conn = connection

    @contextmanager
    def application(self):
        yield _FakeApp(self._conn)

    def close(self) -> None:
        self._conn.close()


def _seed_db() -> duckdb.DuckDBPyConnection:
    con = duckdb.connect(":memory:")
    ddl = Path("packages/data/migrations/ducklake/010_forced_alignments.sql").read_text()
    con.execute(ddl)
    con.execute(
        """CREATE TABLE canonical_episode_inputs (
               canonical_id VARCHAR,
               audio_object_bucket VARCHAR,
               audio_object_key VARCHAR,
               audio_codec VARCHAR
           )"""
    )
    now = datetime.now(UTC)
    con.execute(
        "INSERT INTO canonical_episode_inputs VALUES ('canon-1', 'bronze', 'a/1.ac3', 'ac3')"
    )
    con.execute(
        """INSERT INTO forced_alignment_episodes VALUES (
               'canon-1', 'anilist', '57', '1', 'cap-1', 'a', 1440.0, 'sub-1', 'b',
               'srt', 1, 'needs_fallback', 'high_local_residual(mad=2.50s)', 2.5,
               0.65, 12.0, 0.98, 2, 0, 4.2, 'm/1.json', 'fp-1', 'v1', ?, 'run-1'
           )""",
        [now],
    )
    con.execute(
        """INSERT INTO forced_alignment_cues VALUES
           ('canon-1', 'v1', 1, 1, 10.0, 12.0, 12.1, 14.1, 2.1, 0.1, 'こんにちは', 'こんにちは', '', ?, 'run-1'),
           ('canon-1', 'v1', 2, 2, 20.0, 22.0, 25.0, 27.0, 5.0, 2.9, '大丈夫か？', '大丈夫か？', 'very_short_kana', ?, 'run-1')
        """,
        [now, now],
    )
    return con


def test_operator_alignments_index_detail_outliers_and_srt() -> None:
    con = _seed_db()
    app = create_operator_app(runtime_factory=lambda: _FakeRuntime(con))
    with TestClient(app) as client:
        idx = client.get("/operator/alignments?status=needs_fallback")
        assert idx.status_code == 200
        assert "anilist-57-e1" in idx.text
        assert "needs_fallback" in idx.text

        detail = client.get("/operator/alignments/canon-1")
        assert detail.status_code == 200
        assert "こんにちは" in detail.text
        assert "大丈夫か？" in detail.text

        outliers = client.get("/operator/alignments/canon-1?outliers_only=true")
        assert outliers.status_code == 200
        assert "大丈夫か？" in outliers.text
        assert "こんにちは" not in outliers.text

        srt = client.get("/operator/alignments/canon-1/srt")
        assert srt.status_code == 200
        assert "00:00:12,100 --> 00:00:14,100" in srt.text
        assert "こんにちは" in srt.text
