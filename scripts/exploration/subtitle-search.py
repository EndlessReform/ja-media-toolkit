#!/usr/bin/env -S uv run --script
# /// script
# requires-python = ">=3.13"
# dependencies = ["ja-media-core", "textual>=8.2.7,<9"]
# [tool.uv.sources]
# ja-media-core = { path = "../../packages/core" }
# ///
"""Experimental local subtitle concordance over the derived anime audio library.

Run with uv run --script scripts/exploration/subtitle-search.py. The sibling
subtitle_search directory is implementation glue, not a public package/API.
"""

from __future__ import annotations

import argparse
import os
from pathlib import Path

from subtitle_search.index import Store
from subtitle_search.ui import SearchApp


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--offline", action="store_true", help="Skip startup refresh")
    parser.add_argument("--base-url", help="Override the configured anime-audio service")
    parser.add_argument(
        "--cache", type=Path,
        default=Path(os.environ.get("XDG_CACHE_HOME", Path.home() / ".cache"))
        / "ja-media-toolkit" / "subtitle-search.sqlite3",
        help="Local, disposable SQLite index",
    )
    args = parser.parse_args()
    args.cache.parent.mkdir(parents=True, exist_ok=True)
    Store(args.cache).initialize()
    SearchApp(args.cache, base_url=args.base_url, offline=args.offline).run()


if __name__ == "__main__":
    main()
