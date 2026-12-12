"""Recheck frozen held-out judgments locally. See docs/plans/asr-benchmark-lexical-experiment.md."""

from collections import Counter
from hashlib import sha256
import json
from pathlib import Path

import jiwer

from asr_benchmark import _lexical, metrics
from replay_lexical import BASELINES, MANIFEST, ROOT, SPLIT, predictions, replay, rows

FIXTURE = Path(__file__).with_name("lexical_judgments.jsonl")
FROZEN = "c8c77a9f24e12b1fcfea05eabc0e4abb5027d332249f35c5f03ad1e5677c9948"


def remaining(path, spans, start, end):
    """Intersect cumulative edit ranges to isolate the flagged word in a longer line."""
    low, high = path[start], path[end]
    assert high > low
    cost = high - low
    for span in spans:
        if span["reason"] != "equivalent":
            continue
        i, j = span["start"]
        stop = path[i + len(span["ref"]), j + len(span["hyp"])]
        cost -= max(0, min(high, stop) - max(low, path[i, j]))
    assert cost >= 0
    return cost


def main():
    dev = set(SPLIT.read_text().splitlines())
    held = [r for r in rows(MANIFEST) if r["canonical_id"] not in dev]
    refs = {r["segment_id"]: r["ref_text"] for r in held}
    assert len(refs) == 4483 and len({r["canonical_id"] for r in held}) == 59
    paths = {run: ROOT / "runs/val-full" / f"{run}.jsonl" for run in BASELINES}
    files = [
        *paths.values(),
        MANIFEST,
        SPLIT,
        FIXTURE,
        Path(__file__),
        Path(metrics.__file__),
        Path(_lexical.__file__),
        Path("uv.lock"),
        Path(__file__).with_name("replay_lexical.py"),
    ]
    hashes = {p.name: sha256(p.read_bytes()).hexdigest() for p in files}
    assert hashes["_lexical.py"] == FROZEN
    out = (
        ROOT
        / "reports/audit/lexical"
        / sha256(json.dumps(hashes).encode()).hexdigest()[:16]
    )
    out.mkdir(parents=True, exist_ok=True)
    runs = {run: predictions(p) for run, p in paths.items()}
    summary = replay("unidic", held, runs, out)
    results = {(r["run"], r["segment_id"]): r for r in rows(out / "unidic.jsonl")}
    tally = Counter()
    for group, index, run, sid, label, words in rows(FIXTURE):
        if label == "prior":
            continue
        ref, hyp = refs[sid], runs[run][sid]
        if group == "tie":
            assert (
                metrics.normalize_reading_ja(ref)[0]
                == metrics.normalize_reading_ja(hyp)[0]
            )
            tally["ties"] += 1
        a, b = map(metrics.normalize_surface_ja, (ref, hyp))
        assert a != b
        path = _lexical._path(jiwer.process_characters(a, b).alignments[0])
        for i, j, u, v in words:
            assert a.startswith(u, i) and b.startswith(v, j)
            cost = remaining(
                path, results[run, sid]["spans"], (i, j), (i + len(u), j + len(v))
            )
            if group == "span":
                tally["control" if cost else f"credited_{label}"] += 1
            else:
                tally["retained" if cost else "missed"] += 1
                if not cost:
                    print(index, u, v)
    summary.update(hashes=hashes, review=tally)
    (out / "summary.json").write_text(json.dumps(summary, indent=2) + "\n")
    print(out, tally)


if __name__ == "__main__":
    main()
