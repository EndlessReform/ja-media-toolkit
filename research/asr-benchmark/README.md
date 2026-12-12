# Gold v1 Japanese ASR Benchmark (`research/asr-benchmark`)

Self-contained evaluation harness for benchmarking Japanese ASR models against Gold v1 (`canonical_aligned_subtitles`, `gold-aligned-v1`) using a Tier-1 Dual-Metric CER scorer (`Surface CER` + `Reading CER` via `fugashi`/`unidic-lite` + S/I/D and diagnostic slices).

## Prerequisites

1. Repo root `.env` populated with:
   - `OPENROUTER_API_KEY` (at least `~$7` free credit for a full `124`-episode `val` 3-model run)
   - DEV DuckLake & Bronze S3 credentials (same `.env` used by `packages/data`)
2. `ffmpeg` on `PATH` and `uv` installed.
3. Checkout and sync:

```sh
git fetch origin
git checkout asr-benchmark-baseline
cd research/asr-benchmark
uv sync
uv run pytest -q
```

## 1. Config & Connectivity Smoke Test (~20 s, `< $0.01`)

Verify DuckLake read, Gold S3 manifest fetch, Bronze S3 audio download, `ffmpeg` slicing, and OpenRouter auth/credits before launching the full rollout:

```sh
cd research/asr-benchmark
JA_MEDIA_DATA_CONFIG=../../packages/data/config.dev.toml \
  uv run asr-bench export \
    --slice-name val-preflight \
    --split val \
    --limit-episodes 1 \
    --max-segment-s 28.0 \
    --audio-format wav

uv run asr-bench run \
  --slice-name val-preflight \
  --model microsoft/mai-transcribe-2.5 \
  --model qwen/qwen-audio-3.1-asr-flash \
  --model cohere/transcribe-2 \
  --concurrency 3 \
  --limit-segments 3

uv run asr-bench score --slice-name val-preflight
```

Expected: `0` errors across all 3 models, a printed Surface/Reading CER table, and `output/reports/val-preflight-summary.json`.

## 2. Full `val` Overnight Rollout (`124` Episodes, `~27 h` Audio, `~$5.50`, `~45–60 min`)

Run inside `screen` or `tmux`. Both `export` (skips already-sliced clips) and `run` (append-only JSONL, skips already-succeeded segments and retries failed ones) are **100% resume-safe**:

```sh
screen -S asr-val-full
cd research/asr-benchmark

JA_MEDIA_DATA_CONFIG=../../packages/data/config.dev.toml \
  uv run asr-bench export \
    --slice-name val-full \
    --split val \
    --max-segment-s 28.0 \
    --audio-format wav && \
uv run asr-bench run \
  --slice-name val-full \
  --model microsoft/mai-transcribe-2.5 \
  --model qwen/qwen-audio-3.1-asr-flash \
  --model cohere/transcribe-2 \
  --concurrency 10 && \
uv run asr-bench run \
  --slice-name val-full \
  --model microsoft/mai-transcribe-2.5 \
  --model qwen/qwen-audio-3.1-asr-flash \
  --model cohere/transcribe-2 \
  --concurrency 5 && \
uv run asr-bench score --slice-name val-full
```

*(The second `asr-bench run` pass is a cheap retry sweep: it only re-sends any segments that hit a transient `429`/`402`/`5xx` error on pass 1.)*

## 3. Outputs

- `output/slices/val-full/manifest.jsonl` — materialized segments (`ref_text`, timestamps, clip paths)
- `output/runs/val-full/<model_slug>.jsonl` — raw per-segment predictions, latencies, and exact OpenRouter `usage.cost`
- `output/reports/val-full-summary.json` — full scorecard (`Surface CER`, `Reading CER`, S/I/D, per-series macro CER, proper-noun/numeral/Latin slices, and top-50 worst segments per model)

## 4. Checking Exact Spend After Completion

```sh
for f in research/asr-benchmark/output/runs/val-full/*.jsonl; do
  jq -s -r 'map(select(.error == null and .usage != null)) | "\(.[0].model)\tcalls=\(length)\tcost=$\((map(.usage.cost // 0) | add) | .*10000 | round / 10000)"' "$f"
done
```
