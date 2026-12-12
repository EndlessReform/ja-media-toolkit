"""Replay the frozen development episodes offline from research/asr-benchmark."""

from collections import Counter
from hashlib import sha256
from importlib.metadata import version
import json
from pathlib import Path
from time import perf_counter

import jiwer

from asr_benchmark import _lexical, metrics

ROOT = Path("output")
MANIFEST = ROOT / "slices/val-full/manifest.jsonl"
SPLIT = Path(__file__).with_name("lexical_development.txt")
BASELINES = {
    "cohere__transcribe-2": 59488,
    "microsoft__mai-transcribe-2.5": 48833,
    "qwen__qwen-audio-3.1-asr-flash": 55506,
}


def rows(path):
    return [json.loads(line) for line in path.read_text().splitlines() if line.strip()]


def predictions(path):
    """Latest successful transcript wins over retries and provider no-words."""
    result = {}
    for row in rows(path):
        sid = row["segment_id"]
        if not row["error"]:
            result[sid] = row["hyp_text"]
        elif "ASR_RESPONSE_HAVE_NO_WORDS" in row["error"]:
            result.setdefault(sid, "")
    return result


def replay(name, dev, runs, out):
    start = perf_counter()
    analyzer = _lexical.Analyzer(name)
    totals = {}
    with (out / f"{name}.jsonl").open("w") as f:
        for run, pred in runs.items():
            counts = Counter()
            for x in dev:
                sid = x["segment_id"]
                row = _lexical.score(analyzer, x["ref_text"], pred[sid])
                counts.update(
                    {k: int(row[k]) for k in ("chars", "edits", "adjusted", "unmapped")}
                )
                counts["changed"] += row["adjusted"] < row["edits"]
                counts["new_ties"] += row["adjusted"] == 0 < row["edits"]
                counts["forgiven_spans"] += sum(
                    s["reason"] == "equivalent" for s in row["spans"]
                )
                row.update(run=run, segment_id=sid, series=x["series_id"])
                print(json.dumps(row, ensure_ascii=False), file=f)
            totals[run] = counts
    return dict(seconds=round(perf_counter() - start, 2), runs=totals)


def main():
    manifest = rows(MANIFEST)
    ids = {r["segment_id"] for r in manifest}
    selected = set(SPLIT.read_text().splitlines())
    dev = [r for r in manifest if r["canonical_id"] in selected]
    assert len(ids) == len(manifest) == 9555 and len(dev) == 5072
    assert {r["canonical_id"] for r in dev} == selected and len(selected) == 65
    paths = {run: ROOT / "runs/val-full" / f"{run}.jsonl" for run in BASELINES}
    runs = {run: predictions(path) for run, path in paths.items()}
    # Only reproduce the already published raw totals on the full manifest.
    refs = {
        r["segment_id"]: metrics.normalize_surface_ja(r["ref_text"]) for r in manifest
    }
    assert sum(map(len, refs.values())) == 444882
    for run, pred in runs.items():
        assert pred.keys() == ids
        assert (
            jiwer.process_characters(
                list(refs.values()),
                [metrics.normalize_surface_ja(pred[k]) for k in refs],
            ).cer
            == BASELINES[run] / 444882
        )

    files = [
        MANIFEST,
        SPLIT,
        *paths.values(),
        Path(__file__),
        Path(metrics.__file__),
        Path(_lexical.__file__),
        Path("uv.lock"),
    ]
    hashes = {p.name: sha256(p.read_bytes()).hexdigest() for p in files}
    packages = {
        k: version(k)
        for k in (
            "fugashi",
            "unidic-lite",
            "sudachipy",
            "sudachidict-core",
            "jiwer",
            "rapidfuzz",
        )
    }
    metadata = dict(hashes=hashes, versions=packages)
    key = sha256(json.dumps(metadata, sort_keys=True).encode()).hexdigest()[:16]
    out = ROOT / "reports/audit/lexical" / key
    out.mkdir(parents=True, exist_ok=True)
    print(out, flush=True)
    for name in ("unidic", "sudachi_a"):
        metadata[name] = replay(name, dev, runs, out)
        print(name, metadata[name], flush=True)
    (out / "summary.json").write_text(json.dumps(metadata, indent=2) + "\n")


if __name__ == "__main__":
    main()
