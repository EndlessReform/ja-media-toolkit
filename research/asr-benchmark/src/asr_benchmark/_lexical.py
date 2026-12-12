"""Offline experiment: discount only complete variants on the existing CER path."""

from collections import Counter
from dataclasses import dataclass
from functools import lru_cache
import re
import unicodedata

import fugashi
import jiwer
from sudachipy import dictionary, tokenizer

from asr_benchmark.metrics import _KANA_TILDE_RE, normalize_surface_ja

_KANJI = re.compile(r"[々〇㐀-䶿一-鿿\U00020000-\U000323af]")


@dataclass(frozen=True)
class Token:
    """Offsets refer to the surface string, including neither spaces nor punctuation."""

    start: int
    text: str
    key: tuple[str, str, str, str] | None

    @property
    def end(self):
        return self.start + len(self.text)


class Analyzer:
    """Keep punctuation for disambiguation, then verify the projection onto CER text."""

    def __init__(self, name):
        self.name = name
        if name == "unidic":
            self.parser = fugashi.Tagger()
        elif name == "sudachi_a":
            self.parser = dictionary.Dictionary().tokenizer(
                tokenizer.Tokenizer.SplitMode.A
            )
        else:
            raise ValueError(name)

    def _words(self, text):
        if self.name == "unidic":
            for word in self.parser(text):
                f = word.feature
                yield (
                    word.surface,
                    None if word.is_unk else (f.lemma, f.pos1, f.cForm, f.pron),
                )
        else:
            for word in self.parser.tokenize(text):
                pos = word.part_of_speech()
                yield (
                    word.surface(),
                    None
                    if word.is_oov()
                    else (word.normalized_form(), pos[0], pos[5], word.reading_form()),
                )

    @lru_cache(maxsize=8192)
    def parse(self, raw):
        tokens = []
        offset = 0
        for surface, key in self._words(
            unicodedata.normalize("NFKC", _KANA_TILDE_RE.sub("ー", raw))
        ):
            text = normalize_surface_ja(surface)
            if text:
                tokens.append(Token(offset, text, key))
                offset += len(text)
        if "".join(t.text for t in tokens) != normalize_surface_ja(raw):
            return None
        return tuple(tokens)


def _path(chunks):
    """Map every alignment vertex to cumulative edit cost, including length changes."""
    i = j = cost = 0
    path = {(0, 0): 0}
    for chunk in chunks:
        while i < chunk.ref_end_idx or j < chunk.hyp_end_idx:
            i += i < chunk.ref_end_idx
            j += j < chunk.hyp_end_idx
            cost += chunk.type != "equal"
            path[i, j] = cost
    return path


def _decision(left, right):
    if not left.key or not right.key or left.key[0] in ("", "*", None):
        return "unknown"
    a, b = _KANJI.findall(left.text), _KANJI.findall(right.text)
    if a and b and a != b:
        return "kanji_conflict"
    # Both dictionaries can group 使え and 使い under the same lemma and form.
    if left.key[3] in ("", "*", None) or left.key[3] != right.key[3]:
        return "reading_mismatch"
    if left.key != right.key:
        return "different_analysis"
    return "equivalent"


def score(analyzer, reference, hypothesis):
    """Return raw costs and auditable credits. Never move edits across token boundaries."""
    ref, hyp = map(normalize_surface_ja, (reference, hypothesis))
    if not ref:
        raise ValueError("Exclude empty surface references as in score_predictions")
    result = jiwer.process_characters(ref, hyp)
    raw = result.insertions + result.deletions + result.substitutions
    row = dict(chars=len(ref), edits=raw, adjusted=raw, spans=[], unmapped=False)
    if not raw or not hyp:
        return row
    left, right = analyzer.parse(reference), analyzer.parse(hypothesis)
    if left is None or right is None:
        row["unmapped"] = True
        return row

    path = _path(result.alignments[0])
    assert path[len(ref), len(hyp)] == raw
    refs = {t.start: t for t in left}
    hyps = {t.start: t for t in right}
    pairs = []
    for (i, j), start_cost in path.items():
        if i not in refs or j not in hyps:
            continue
        a, b = refs[i], hyps[j]
        end = path.get((a.end, b.end))
        if end is not None and end > start_cost and a.text != b.text:
            pairs.append((a, b, end - start_cost))

    # Repeated material can admit multiple pairings. Never spend an edit twice.
    counts = Counter(
        (side, t.start) for a, b, _ in pairs for side, t in enumerate((a, b))
    )
    for a, b, cost in pairs:
        reason = _decision(a, b)
        if counts[0, a.start] > 1 or counts[1, b.start] > 1:
            reason = "ambiguous"
        if reason == "equivalent":
            row["adjusted"] -= cost
        row["spans"].append(
            dict(
                ref=a.text,
                hyp=b.text,
                start=[a.start, b.start],
                keys=[a.key, b.key],
                cost=cost,
                reason=reason,
            )
        )
    assert 0 <= row["adjusted"] <= raw
    return row
