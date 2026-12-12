"""AniList series title and character-name context loader for triage and hotword biasing."""

from __future__ import annotations

from dataclasses import dataclass
from functools import lru_cache
import json
from pathlib import Path
import re
from typing import Any

from fugashi import Tagger
from ja_media_core.anilist_search import HttpAniListSearchClient

_NAME_SPLIT_RE = re.compile(r"[\s　・･]+")
_SCRIPT_SPLIT_RE = re.compile(r"([一-龯々]+|[ぁ-んー]+|[ァ-ヶー]+|[A-Za-z0-9]+)")


@lru_cache(maxsize=1)
def _name_tagger() -> Tagger:
    return Tagger()


def _expand_jp_term(raw: str) -> list[str]:
    """Expand a Japanese title or character name into full form + surname/given-name parts."""

    cleaned = raw.strip()
    if not cleaned:
        return []
    out = [cleaned]
    sep_parts = [p for p in _NAME_SPLIT_RE.split(cleaned) if len(p) >= 2]
    if len(sep_parts) > 1:
        out.extend(sep_parts)
        return out
    script_parts = [p for p in _SCRIPT_SPLIT_RE.findall(cleaned) if len(p) >= 2]
    if len(script_parts) > 1:
        out.extend(script_parts)
        return out
    toks = [w.surface for w in _name_tagger()(cleaned) if len(w.surface) >= 2]
    if len(toks) >= 2:
        out.extend(toks)
        return out
    if len(cleaned) == 4 and all("\u4e00" <= ch <= "\u9fff" for ch in cleaned):
        out.extend([cleaned[:2], cleaned[2:]])
    return out


@dataclass(frozen=True)
class SeriesContext:
    """Compact AniList metadata for one anime series."""

    anilist_id: int
    title_english: str
    title_japanese: str
    characters: tuple[str, ...]

    def hotword_terms(self, *, max_terms: int = 120) -> list[str]:
        """Expand Japanese title + character names into deduplicated full + surname/given-name terms."""

        seen: set[str] = set()
        terms: list[str] = []
        raw_sources = ([self.title_japanese] if self.title_japanese else []) + list(self.characters)
        for raw in raw_sources:
            for item in _expand_jp_term(raw):
                if len(item) >= 2 and item not in seen:
                    seen.add(item)
                    terms.append(item)
                    if len(terms) >= max_terms:
                        return terms
        return terms


def _extract_character_names(raw_characters: Any, *, max_characters: int = 25) -> tuple[str, ...]:
    if not isinstance(raw_characters, list):
        return ()
    names: list[str] = []
    seen: set[str] = set()
    for item in raw_characters:
        if not isinstance(item, dict):
            continue
        node = item.get("node") if isinstance(item.get("node"), dict) else item
        name_obj = node.get("name") if isinstance(node.get("name"), dict) else {}
        native = str(name_obj.get("native") or "").strip()
        full = str(name_obj.get("full") or "").strip()
        chosen = native or full
        if chosen and chosen not in seen:
            seen.add(chosen)
            names.append(chosen)
            if len(names) >= max_characters:
                break
    return tuple(names)


def _load_from_local_export(
    anilist_ids: set[int],
    export_path: Path,
    *,
    max_characters: int = 25,
) -> dict[int, SeriesContext]:
    if not export_path.is_file() or not anilist_ids:
        return {}
    found: dict[int, SeriesContext] = {}
    with export_path.open("r", encoding="utf-8") as fh:
        for line in fh:
            if not line.strip():
                continue
            row = json.loads(line)
            aid = int(row["anilist_id"])
            if aid not in anilist_ids:
                continue
            found[aid] = SeriesContext(
                anilist_id=aid,
                title_english=str(row.get("title_english") or row.get("title_romaji") or aid),
                title_japanese=str(row.get("title_native") or ""),
                characters=_extract_character_names(row.get("characters"), max_characters=max_characters),
            )
            if len(found) == len(anilist_ids):
                break
    return found


def load_series_contexts(
    series_ids: set[str],
    *,
    repo_root: Path,
    max_characters: int = 25,
) -> dict[str, SeriesContext]:
    """Load AniList titles + character names via local export first, then live service fallback."""

    numeric_ids = {int(sid) for sid in series_ids if sid.isdigit()}
    export_path = repo_root / "output" / "anilist-export.jsonl"
    by_int = _load_from_local_export(numeric_ids, export_path, max_characters=max_characters)

    missing = numeric_ids - set(by_int.keys())
    if missing:
        try:
            client = HttpAniListSearchClient()
            for aid in sorted(missing):
                meta = client.anime(
                    aid,
                    fields=("title_english", "title_romaji", "title_native", "characters"),
                )
                f = meta.fields
                by_int[aid] = SeriesContext(
                    anilist_id=aid,
                    title_english=str(f.get("title_english") or f.get("title_romaji") or aid),
                    title_japanese=str(f.get("title_native") or ""),
                    characters=_extract_character_names(f.get("characters"), max_characters=max_characters),
                )
        except Exception:
            pass

    return {str(aid): ctx for aid, ctx in by_int.items()}
