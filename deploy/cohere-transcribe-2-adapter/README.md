# Cohere Transcribe 2.0 Forced-Alignment Adapter

Hermetic `uv` environment for running `CohereLabs/cohere-transcribe-2.0` in
encoder-only forced-alignment mode (10 ms resolution) behind the same HTTP
contract (`/healthz`, `/audio/cache`, `/align`) as the Qwen3 forced-alignment
adapter.

## Quick smoke test (1 clip)

```sh
cd deploy/cohere-transcribe-2-adapter
uv run python smoke.py
```

## Run the HTTP adapter (RTX 5090, LAN/tailnet-accessible)

Bind to `0.0.0.0` so a remote workstation can call it over REST via `--base-url`:

```sh
cd deploy/cohere-transcribe-2-adapter
set -a && source ../../.env && set +a
uv run uvicorn adapter:create_configured_app --factory --host 0.0.0.0 --port 8010
```

Then point the existing research runner on any machine at
`http://<gpu-host>:8010` via `--base-url`:

```sh
cd envs/inference
uv run qwen3-retime-case edge \
  ../../research/forced-alignment-retiming/output/corpus-slice-2026-08-22/slice.json \
  --reviewed-targets ../../research/forced-alignment-retiming/edge-dialogue-targets.json \
  --edge-stage run \
  --concurrency 4 \
  --base-url http://<gpu-host>:8010
```
