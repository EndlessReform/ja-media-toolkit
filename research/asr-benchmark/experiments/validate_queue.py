"""Rebuild the three listening queues and tally the frozen blind judgments.

Run from research/asr-benchmark. Only local smoke transcripts are needed
to recheck the selection and counts. The WAVs are needed to listen again.
"""

from collections import Counter
from difflib import SequenceMatcher
from hashlib import sha256
import json
from pathlib import Path
import random
import re

from asr_benchmark import _lexical
from asr_benchmark.metrics import normalize_reading_ja, normalize_surface_ja
from asr_benchmark.triage import DEFAULT_MODELS, _cer
from replay_lexical import ROOT, predictions, rows
from validate_lexical import FROZEN

SLICE = "val-smoke-15"
EXCLUDED = Path(__file__).with_name("listening_exclusions.txt")
REVIEWS = Path(__file__).with_name("listening_judgments.jsonl")


def signal(a, b):
    """Coarse sampling cues. A hit does not establish a meaning change."""
    for tag, start, end, h, k in SequenceMatcher(None, a, b, autojunk=False).get_opcodes():
        u, v = a[start:end], b[h:k]
        if tag == "replace" and all(re.search("[一-龯]", t) for t in [u, v]):
            return "kanji"
        if tag == "delete" and any(
            q in u for q in ("はい", "うん", "いや", "いいえ", "そう", "ええ", "待て")
        ):
            return "reply"
    negative = re.compile("ない|ません|なかった|なくて|じゃねえ")
    return "polarity" if negative.findall(a) != negative.findall(b) else "other"


def candidates():
    """Compute all rankings before joining judgments, in manifest order."""
    excluded = set(EXCLUDED.read_text().splitlines())
    runs = [
        predictions(ROOT / "runs" / SLICE / f"{stem}.jsonl")
        for _, stem in DEFAULT_MODELS
    ]
    analyzer = _lexical.Analyzer("unidic")
    for row in rows(ROOT / "slices" / SLICE / "manifest.jsonl"):
        sid = row["segment_id"]
        if sid in excluded:
            continue
        ref = row["ref_text"]
        hyp = [run[sid] for run in runs]
        reading = normalize_reading_ja(ref)[0]
        errors = [_cer(reading, normalize_reading_ja(t)[0]) for t in hyp]
        scores = [_lexical.score(analyzer, ref, t) for t in hyp]
        yield dict(
            sid=sid,
            series=row["series_id"],
            seconds=row["duration_s"],
            high=max(errors) >= 0.15,
            signals={
                signal(normalize_surface_ja(ref), normalize_surface_ja(t)) for t in hyp
            },
            raw=max(s["edits"] / s["chars"] for s in scores),
            adjusted=max(s["adjusted"] / s["chars"] for s in scores),
        )


def select(pool):
    """Share half of the control slots. Replace the others within series and length band."""
    rng = random.Random(425)
    common = []
    groups = {"cutoff": [], "raw": [], "adjusted": []}
    for series in sorted({x["series"] for x in pool}):
        subset = [x for x in pool if x["series"] == series]
        high = [x for x in subset if x["high"]]
        rng.shuffle(high)
        for lo, hi, count in [(0, 5, 2), (5, 10, 1), (10, 30, 1)]:
            top = [x for x in high if lo <= x["seconds"] < hi]
            if len(top) < 2 * count:
                continue
            common.extend(top[:count])
            groups["cutoff"].extend(top[count : 2 * count])
            for key in ("raw", "adjusted"):
                options = [
                    x
                    for x in subset
                    if not x["high"] and x["raw"] and lo <= x["seconds"] < hi
                ]
                for slot in range(count):

                    def priority(item):
                        cues = item["signals"]
                        return (
                            bool(cues & {"polarity", "reply"}),
                            slot == 0 and "kanji" in cues,
                            item[key],
                        )

                    choice = max(options, key=priority)
                    options.remove(choice)
                    groups[key].append(choice)
    queues = {name: common + extra for name, extra in groups.items()}
    order = list(dict.fromkeys(x["sid"] for q in queues.values() for x in q))
    rng.shuffle(order)
    return queues, order


def main():
    assert sha256(Path(_lexical.__file__).read_bytes()).hexdigest() == FROZEN
    pool = list(candidates())
    queues, order = select(pool)
    assert len(pool) == 798 and len(order) == 59
    judgments = {}
    for row in rows(REVIEWS):
        i = row["id"]
        assert order[i] == row["segment_id"]
        models = [name for name, _ in DEFAULT_MODELS]
        random.Random(546 + i).shuffle(models)
        label = row["misleading"]
        judgments[order[i]] = (
            [models[int(j) - 1] for j in label] if label.isdigit() else label
        )
    for name, queue in queues.items():
        seconds = sum(x["seconds"] for x in queue)
        assert len({x["sid"] for x in queue}) == 36 and seconds <= 240
        labels = [judgments[x["sid"]] for x in queue]
        hits = [v for v in labels if isinstance(v, list)]
        print(
            name,
            json.dumps(
                dict(
                    seconds=round(seconds, 2),
                    confirmed=len(hits),
                    per_audio_minute=round(60 * len(hits) / seconds, 2),
                    uncertain=labels.count("?"),
                    models=Counter(m for v in hits for m in v),
                )
            ),
        )


if __name__ == "__main__":
    main()
