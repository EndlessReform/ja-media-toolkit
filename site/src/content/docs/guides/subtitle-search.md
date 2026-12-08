---
title: Subtitle Search Experiment
description: Find literal Japanese examples in your derived anime audio library and hear each line.
---

This standalone experiment searches embedded Japanese subtitles from the
derived anime audio library consumed by Audiobookshelf. It treats membership
in that library as your watched corpus; it does **not** read Audiobookshelf
playback progress or verify which episodes have been played.

## Run

From the repository root:

```sh
uv run --script scripts/exploration/subtitle-search.py
```

`uv` installs the script's declared dependencies automatically. Keep the script
and its sibling `subtitle_search/` directory together in this checkout. It uses
the existing core SDK and `[services].root_url` configuration; see
[service configuration](/setup/config/). `--base-url` overrides the anime-audio
service URL for this run.

Install `mpv` or provide `ffplay` for audio playback. The player seeks directly
into the service's audio stream; the index contains text and timestamps, not
downloaded episodes.

## Search and listen

1. Enter a word or grammar fragment, such as `わけではない`, and press Enter.
2. Click a result, or select it with the arrow keys and press Enter.
3. The modal shows the selected line with two neighboring cues on each side
   and automatically plays the whole selected cue, with a little padding.
4. Use **Replay line** or Space to replay, **Stop** to stop, and Escape to close.

`/` returns focus to search. Ctrl+R refreshes the corpus. Ctrl+Q exits.
The result list shows up to 200 matches; `200+` means narrow your query.

Search is a literal substring after Unicode compatibility normalization,
case folding, and removal of whitespace. There is no lemmatization,
conjugation expansion, grammar parsing, or kana/kanji equivalence. For example,
`食べる` will not find `食べた`. Whitespace removal lets a phrase match across
line breaks inside one cue, but separate cues are never joined.

## Refresh and coverage

Startup reads the audio service inventory and episode metadata, then chooses
one Japanese subtitle track per AniList ID and episode (first sorted stream
ID, deliberately arbitrary). Only that track's lines are indexed. English
tracks and episodes without Japanese subtitles are excluded and counted in
the refresh status. Unlabelled tracks are also excluded.

The experiment uses embedded subtitles because they share the source clock
with the derived audio. It does not fetch external subtitle repositories or
attempt alignment. Signs, songs, and other non-dialogue cues may appear; a
cue is a subtitle display unit, not necessarily a complete sentence.

Refresh downloads only changed subtitle files when checksums are available.
Successful refreshes remove vanished episodes and replace changed tracks;
a failed refresh preserves the previous complete index. Search stays
available during refresh, and Ctrl+R retries a failed update.

The disposable local index defaults to
`~/.cache/ja-media-toolkit/subtitle-search.sqlite3` (or the equivalent under
`XDG_CACHE_HOME`). Use `--cache PATH` to choose a different location and
`--offline` to skip startup refresh. Offline search works after the first
successful refresh; playback still needs the audio service.

SQLite FTS5's trigram tokenizer indexes Japanese substrings without a Japanese
tokenizer. Queries shorter than three characters use a plain substring scan.
This keeps the prototype free of database servers and extension downloads;
see the [SQLite trigram documentation](https://www.sqlite.org/fts5.html#the_trigram_tokenizer).
