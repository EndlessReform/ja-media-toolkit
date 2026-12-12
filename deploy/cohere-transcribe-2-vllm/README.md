# Cohere Transcribe 2.0 vLLM Server

Self-hosted OpenAI-compatible ASR server (`/v1/audio/transcriptions`) for `CohereLabs/cohere-transcribe-2.0-vllm` using the official `vllm/vllm-openai:cohere-asr-v2` image.

## Start on GPU Host

```sh
cd deploy/cohere-transcribe-2-vllm
docker compose up -d
docker compose logs -f
```

Listens on `http://<gpu-host>:8012` (mapped to container `:8000`, avoiding `:8010` forced-alignment adapter and `:8080` gateway). Set `COHERE_VLLM_GPU_MEM_UTIL=0.60` if co-locating alongside the `:8010` alignment adapter on a 32 GiB GPU.

## Smoke Check

```sh
curl -s http://<gpu-host>:8012/health
curl -s http://<gpu-host>:8012/v1/audio/transcriptions \
  -F model=cohere-transcribe-2 \
  -F language=ja \
  -F file=@examples/input/jfk.wav \
  -F response_format=json
```

## Benchmark Usage (`research/asr-benchmark`)

```sh
cd research/asr-benchmark
uv run asr-bench run \
  --slice-name val-smoke-15 \
  --model cohere-transcribe-2 \
  --transport openai \
  --endpoint-url http://<gpu-host>:8012/v1/audio/transcriptions \
  --concurrency 32
```
