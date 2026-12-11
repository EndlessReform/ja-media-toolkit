# Design Proposal: Gold v1 Japanese ASR Benchmark (`research/asr-benchmark`)

**Status:** Proposed (awaiting sign-off before implementation)  
**Target Split:** `val` (`124` episodes, `5` series, `32,727` clean cues, `21.66 h` raw Gold speech / `~27 h` padded segments). The `test` split (`125` episodes, `6` series, `23.21 h`) remains strictly locked until normalization and preprocessing are frozen.

---

## 1. Problem Statement

Gold v1 (`canonical_aligned_subtitles`, recipe `gold-aligned-v1`) now provides `196.98` hours of series-disjoint, forced-aligned Japanese anime audio and cleaned subtitle references (`1,153` episodes across `80` series). Before building downstream ASR or transcript-healing workflows, we need a reproducible baseline comparing leading local and API Japanese ASR models on real anime audio—while separating **true acoustic errors** from **benign Japanese orthographic variance** (`分かる`/`わかる`, `3人`/`三人`), **anime proper nouns**, and **subtitle condensation** (dropped fillers/stutters).

---

## 2. Recommendation & Ownership Boundaries

**Recommendation:** Build a self-contained evaluation spike under `research/asr-benchmark/` with a single OpenAI-compatible HTTP transcription runner and a **Tier-1 Dual-Metric CER scorer** (`Surface CER` + `Reading CER` + S/I/D and error-triage slices).

- **Why `research/asr-benchmark/` instead of `packages/core` or `packages/data`:** The first `val` run will surface Japanese normalization edge cases, remaining Gold reference quirks, and anime entity/proper-noun failure modes. Keeping `jiwer`, `fugashi`+`unidic-lite`, `jaconv`, and model runners inside `research/` avoids churning core package contracts while the scoring policy settles. Once stable, only the minimal scorer/exporter promotes to `packages/core` / `packages/data`.
- **Single transport abstraction:** All four target models speak OpenAI-compatible `POST /v1/audio/transcriptions` (or OpenRouter `POST /api/v1/audio/transcriptions`), so one thin async HTTP client (`httpx`) with retry + per-segment resume cache covers every model in the bakeoff.

---

## 3. End-to-End Data Flow & Execution Topology

```text
DEV DuckLake (canonical_aligned_subtitles, split='val')
  + Garage S3 Gold manifests (<canonical_id>.json)
        │  [local workstation: read-only query + S3 GET]
        ▼
Segment Materializer (dataset.py)
  • Calls packages/data build_asr_segments(cues, max_segment_s=..., pad_s=0.15)
  • Downloads each Bronze episode audio once, slices with ffmpeg to 16 kHz mono FLAC/WAV
  • Writes durable local val-manifest.jsonl + clip cache (reused across all models)
        │
        ├──► Local <gpu-host> (RTX 5090): CohereLabs/cohere-transcribe-2.0-vllm
        │      POST /v1/audio/transcriptions (language=ja, verbatim mode)
        │
        └──► OpenRouter API (POST /api/v1/audio/transcriptions):
               • Microsoft MAI-Transcribe-2.5
               • Qwen3-ASR-1.7B (qwen/qwen3-asr-1.7b)
               • Qwen-Audio-3.1-ASR Flash (verify exact slug at run time)
        │
        ▼
Per-Model Predictions (predictions/<model_slug>.jsonl, append/resume-safe)
        │  [local workstation: deterministic CPU scoring]
        ▼
Tier-1 Dual-Metric Scorer (metrics.py) + Triage Report (report.py)
  • Surface CER (NFKC + lower + strip M/S/P + strip whitespace, micro S/I/D)
  • Reading CER (fugashi + unidic-lite pron → katakana, OOV fallback jaconv.hira2kata)
  • Slices: per-series macro CER, proper nouns (名詞-固有名詞), numerals, Latin/code-switch
  • Top-50 worst segments dump for human inspection
```

### Where Each Unit Executes
- **Local Mac / dev workstation:** DuckLake read-only query, S3 manifest + Bronze audio fetch, `ffmpeg` segment slicing, OpenRouter HTTP fan-out, and `jiwer`/`fugashi` scoring.
- **Local GPU workstation (`<gpu-host>`, RTX 5090):** Hosts `vllm/vllm-openai:cohere-asr-v2` (`CohereLabs/cohere-transcribe-2.0-vllm`) for `$0` API cost. *(Optional: `Qwen/Qwen3-ASR-1.7B` can also run locally via vLLM if desired, though OpenRouter costs `< $0.80` for the full `val` set.)*
- **OpenRouter cloud API:** Hosts MAI-Transcribe-2.5, Qwen3-ASR-1.7B, and Qwen-Audio-3.1-ASR Flash.

---

## 4. Durable Artifacts & Layout

All run outputs live under gitignored `research/asr-benchmark/output/` (never written back to DuckLake):

- `output/slices/<slice_id>/manifest.jsonl` — frozen segment list (`segment_id`, `canonical_id`, `series_id`, `source_ext`, `start_s`, `end_s`, `duration_s`, `ref_text`, `cue_indices`, `clip_relpath`).
- `output/slices/<slice_id>/clips/<canonical_id>/<segment_id>.flac` — 16 kHz mono FLAC clips (compact, lossless, shared across all models so Bronze audio is sliced once).
- `output/runs/<slice_id>/<model_slug>.jsonl` — append-only per-segment predictions (`segment_id`, `hyp_text`, `latency_s`, `usage`, `error`), enabling crash-safe resume and `$0` re-scoring when normalization rules change.
- `output/reports/<slice_id>-summary.json` & `.md` — scorecard table + top-50 worst segments per model.

---

## 5. Bakeoff Lineup & Cost Estimate (`val` Split)

Gold v1 `val` contains `124` episodes (`5` series, `32,727` clean cues, **`21.66 h`** of raw Gold cue speech). After `build_asr_segments` merges short gaps (`max_gap_s=2.0 s`, `pad_s=0.15 s`, `max_segment_s=28–30 s`), total audio sent to transcription endpoints is estimated at **`~26–28 h`** (`~97,200 s`, ~`1.25×` raw speech).

### Stage A (15-Episode Smoke Slice, ~3.2 Padded Hours) vs. Stage B (Full `val`, ~27 Padded Hours)

| Model | Host / Endpoint | Published Rate (Dec 2026) | 15-Ep Smoke (~3.2 h) | Full `val` (~27 h) | Notes |
|---|---|---|---:|---:|---|
| **Cohere Transcribe 2.0** (`2B`) | Local RTX 5090 (`vllm-openai:cohere-asr-v2`) | `$0` (self-hosted) | **`$0.00`** | **`$0.00`** | Use `verbatim` mode; note alignment-selection disclosure (§7) |
| **Microsoft MAI-Transcribe-2.5** | OpenRouter (`POST /api/v1/audio/transcriptions`) | `$0.10 / audio hr` (`$0.00167/min`, promo) | **`~$0.32`** | **`~$2.70`** | Supports up to 10k custom keyword biases (Round 2 anime entity test!) |
| **Qwen3-ASR-1.7B** | OpenRouter (`qwen/qwen3-asr-1.7b`) | `$0.000008 / sec` (`$0.0288/hr`) | **`~$0.09`** | **`~$0.78`** | Also open-weight on HF/vLLM (`$0` local option) |
| **Qwen-Audio-3.1-ASR Flash** | OpenRouter (token-billed) | `~$0.15/M` in + `~$0.47/M` out | **`~$0.07`** | **`~$0.60`** | Assumes `~25` audio tok/s (`2.43M` in) + `~0.5M` out; verify exact OpenRouter slug/rates via `/api/v1/models` before full run |
| **Total (all 4 models)** | — | — | **`~$0.48`** | **`~$4.08`** | Well under `$5` for the entire `val` bakeoff |

*(Optional low-cost add-on if desired: `qwen/qwen3-asr-0.6b` at `$0.000003/s` adds `~$0.29` for full `val`.)*

---

## 6. Tier-1 Scoring Contract (MVP)

To avoid over-engineering while preventing misleading CER numbers, Phase 1 implements only the **Tier-1 Dual-Metric Contract** (~60 lines of scoring code + ~12 golden unit tests):

1. **`Surface CER` (Primary, leaderboard-comparable):**
   - `unicodedata.normalize("NFKC", text)` → `.lower()` → strip Unicode `M`/`S`/`P` categories (preserves `ー`, `々`, digits, and small kana `っ`/`ゃ`) → strip all whitespace.
   - Global micro-average `sum(S + D + I) / sum(N)` via `jiwer.process_characters`, reporting `S`, `I`, and `D` separately.
   - **Explicitly avoids** Whisper `BasicTextNormalizer`'s blanket `(...)`/`[...]` deletion because Gold v1 already stripped non-speech tags at compile time.
2. **`Reading CER` (Secondary, orthography-invariant):**
   - Tokenize with `fugashi` + `unidic-lite`, emit UniDic `pron` (unifies particles `は→ワ`, `へ→エ` and long vowels `おう/おお→オー`), falling back to `jaconv.hira2kata(surface)` for OOV anime tokens while logging `oov_char_ratio`.
   - Preserves `ッ`, small kana, and `ー` (`ビル` ≠ `ビール`, `きて` ≠ `きって`).
3. **Zero-effort diagnostic slices:**
   - Per-series macro CER (catches one outlier series skewing global micro CER).
   - Proper-noun slice (`名詞-固有名詞` from `fugashi`), Numeral slice (`[\d一二三四五六七八九十百千万億]`), and Latin/code-switch slice (`[a-zA-Z]`).
   - Empty-reference hallucination counter + Top-50 worst segments dump (`ref`, `hyp`, `surface_cer`, `reading_cer`, `canonical_id`).

### Explicitly Deferred (Tier 2 / Non-MVP)
- `kanjize` Arabic→Kanji pre-normalization (add only if the Numeral slice dominates `Reading CER`).
- Compatibility adapters (`kotoba_whisper`, `reazon_parakeet` with `num2words`).
- Anime character/entity keyword-biasing Round 2 (e.g., feeding AniList character names into MAI-Transcribe-2.5's 10k-term biasing API and Qwen-3.1's hotword interface).
- Reference-lattice evaluation (Karita et al.), LLM-as-a-Judge, `pyopenjtalk`, and `SudachiPy 0.7`.

---

## 7. Methodological Caveats & Alternatives

- **Subtitle reference fidelity:** Gold v1 references come from broadcast/streaming subtitles, which routinely omit fillers (`えーと`, `あの`) and condense stutters. High Insertion (`I`) with low Substitution (`S`) signals verbosity mismatch rather than acoustic failure; reporting `S / I / D` separately makes this visible.
- **Cohere alignment-selection disclosure:** Because Cohere Transcribe 2.0 produced Gold v1's forced-alignment boundaries, its score on Gold v1 may reflect mild alignment-selection dependence. Pairing Cohere against three independent families (MAI-2.5, Qwen3-ASR, Qwen-3.1-ASR) immediately exposes whether Cohere's lead is genuine or border-induced.
- **Why segment-level (`<=30 s`) first instead of full-episode long-form:** Segment-level clips isolate transcription accuracy from OP/ED music and long silences (which Gold v1 deliberately deferred), work identically across every short-form and long-form API, and let `build_asr_segments(max_segment_s=...)` vary cleanly per model if needed.

---

## 8. Measured Facts vs. Assumptions

- **Measured corpus facts:** Gold v1 `val` has `124` episodes, `5` series, `32,727` clean cues, and `21.66 h` of raw Gold speech; `test` has `125` episodes, `6` series, and `23.21 h`.
- **Assumptions to verify in Stage A (15-episode smoke, `~$0.48`):**
  1. Exact padded segment ratio (`~1.25×` of raw Gold speech) once `build_asr_segments` runs on `val`.
  2. Exact OpenRouter model slugs, multipart audio format limits (`flac` vs `wav`/`mp3`), and live billed rates (checked via OpenRouter `/api/v1/models` and actual `usage` fields returned on the 15-episode smoke run before launching the full 124-episode `val` pass).
  3. Whether `max_segment_s=28 s` works cleanly across all four models without truncation.

---

## 9. Stage A Smoke Results (`val-smoke-15`, Measured)

Executed on `15` stratified `val` episodes (`3` per series, `1,143` segments, `3.33` padded WAV hours, `$0.7725` total billed spend):

| Model | Surface CER | Reading CER | Sub | Del | Ins | Exact Smoke Spend | Est. Full `val` |
|---|---:|---:|---:|---:|---:|---:|---:|
| `microsoft/mai-transcribe-2.5` | `10.00%` | `4.54%` | `5.45%` | `2.92%` | `1.63%` | `$0.3452` | `~$2.80` |
| `qwen/qwen-audio-3.1-asr-flash` | `11.27%` | `5.46%` | `6.24%` | `3.28%` | `1.75%` | `$0.0396` | `~$0.32` |
| `cohere/transcribe-2` | `11.03%` | `5.67%` | `5.57%` | `4.01%` | `1.45%` | `$0.2979` | `~$2.40` |
| `qwen/qwen3-asr-1.7b` | `16.02%` | `8.86%` | `9.59%` | `4.25%` | `2.18%` | `$0.0898` | `~$0.73` |

- **180-segment error taxonomy (`3 × 60` stratified batches):** Rollout-affecting border/reference issues account for only `~1.7%` severe + `~2.7%` minor edge words; anime proper nouns are the #1 moderate error source (`37%` of Batch 2, `40%` of Batch 3 Surface→Reading gap), confirming both full-`val` readiness and Round 2 AniList character-name hotword biasing as the next high-value experiment.

---

## 10. Stage B Context-Window Ablation & Self-Hosted `cohere-transcribe-2.0-vllm` Design

### 10.1 Motivation: Short-Clip OOD Hypothesis
In `val-full` (`9,555` segments at `max_segment_s=28 s, max_gap_s=2.0 s`), **`921 / 2,339` (`39.4%`)** of all error segments and **`415 / 723` (`57.4%`)** of all-3-model failures are **`< 3.0 s`** clips (isolated single cues separated by `> 2.0 s` silence or next to an ineligible cue). Feeding naked `1–3 s` clips strips acoustic speaker calibration and linguistic context, triggering `ASR_RESPONSE_HAVE_NO_WORDS` drops on Qwen-3.1 and entity/word confusions across all models.

### 10.2 Context-Window Ablation Matrix (on `val-smoke-15`, `15` Episodes)
Compare four windowing regimes on the **exact same 15 episodes** before running hotwords or touching `test`:

| Arm | Strategy | `max_segment_s` | `max_gap_s` | Trade-off |
|---|---|---:|---:|---|
| **W0 (baseline)** | Contiguous eligible spans (current) | `28 s` | `2.0 s` | Many isolated `<3 s` clips; zero cross-gap audio |
| **W1 (natural 60 s)** | Contiguous eligible spans, relaxed gap | `60 s` | `6.0 s` | Absorbs normal dramatic pauses; still splits on ineligible cues (OP/EDs) |
| **W2 (natural 120 s)** | Contiguous eligible spans, long context | `120 s` | `10.0 s` | Tests whether long-context models (MAI-2.5, Qwen-3.1, Cohere-2) improve on multi-minute turns |
| **W3 (stitched 60 s)** | Concatenate eligible cues across skipped gaps with `0.4 s` silence splice | `60 s` | ∞ (splice) | Eliminates `<3 s` clips and dead space/OP-EDs completely; introduces synthetic scene-cut splices |

- **Audio limit check per model:** Verify each provider's max clip duration (`cohere-transcribe-2.0-vllm` supports up to `4,000 s` via `VLLM_MAX_AUDIO_DECODE_DURATION_S`; MAI-2.5 and Qwen-3.1 Flash support multi-minute audio; `W1`/`W3` at `60 s` are universally safe).
- **Cost:** Self-hosted Cohere-2 = **`$0`** across all 4 arms; MAI-2.5 + Qwen-3.1 Flash across `W1` + `W2` + `W3` on `val-smoke-15` = **`~$1.15` total** (`~$0.38/arm`).

### 10.3 Self-Hosted `cohere-transcribe-2.0-vllm` System Design (`deploy/cohere-transcribe-2-vllm/`)

Running `CohereLabs/cohere-transcribe-2.0-vllm` locally on the RTX 5090 (`<gpu-host>`) eliminates OpenRouter spend for Cohere ablations (`$0`, `~1–3 min` for full `27 h` `val`), unlocks `verbatim` vs. `clean` mode, and allows decoding-parameter tests (e.g., `repetition_penalty` to suppress `series 9513` loops).

```text
research/asr-benchmark (local laptop or <gpu-host>)
   │  POST http://<gpu-host>:8012/v1/audio/transcriptions (multipart WAV/FLAC)
   │  asr-bench run --transport openai --endpoint-url http://<gpu-host>:8012/v1/audio/transcriptions
   ▼
Docker Container: cohere-transcribe-2-vllm (image: vllm/vllm-openai:cohere-asr-v2)
   • Port: 0.0.0.0:8012 -> 8000 (avoids :8010 forced-alignment adapter & :8080 gateway)
   • Volume: ~/.cache/huggingface -> /root/.cache/huggingface (reuses downloaded weights)
   • VRAM policy: on-demand profile (stop :8010 aligner during heavy ASR runs, OR
     --gpu-memory-utilization 0.65 to coexist with the ~4.1 GiB :8010 aligner on 32 GiB 5090)
   • Flags: --served-model-name cohere-transcribe-2 --trust-remote-code
     --max-num-seqs 256 --max-num-batched-tokens 16384
     -e VLLM_USE_V2_MODEL_RUNNER=1 -e VLLM_MAX_AUDIO_PREPROCESS_WORKERS=3
```

- **Ownership & deployment boundary:** Lives as a hermetic `deploy/cohere-transcribe-2-vllm/compose.yaml` + `README.md` (mirroring `deploy/qwen3-forced-aligner-vllm/`), keeping container startup/shutdown user-owned on `<gpu-host>`.
- **Zero harness rewrite:** `research/asr-benchmark/src/asr_benchmark/runner.py` already supports `--transport openai --endpoint-url ...` multipart uploads; the only small additions are:
  1. Optional `--splice-silence-s` mode in `dataset.py` for **Arm W3 (stitched super-segments)**.
  2. Optional `--extra-form` / decoding kwargs (`repetition_penalty`) in `runner.py` for local vLLM ablations.
- **Measured vs. assumed:** Short-clip error concentration (`39.4%` of all errors, `57.4%` of all-3-fails are `< 3 s`) is measured on `val-full`. Whether `60 s / 120 s` natural or stitched context lowers Reading CER—and whether `repetition_penalty` kills Cohere's `9513` loops—are hypotheses to measure in Stage B.

### 10.4 Stage B Measured Results & Backlog

- **Local `cohere-transcribe-2.0-vllm` (`<gpu-host>:8012`, RTX 5090):**
  - Throughput: `1,046×` RTF (`W0`, `conc=64`), `1,428×` RTF (`W1`, `conc=64`), `1,329×` RTF on full `val-full` (`26.87 h` in `72.8 s`, `$0`).
  - Decoding levers (`val-smoke-15` + `val-full`): `frequency_penalty=0.3` beats `repetition_penalty` cleanly (`rep_pen` hurts normal recurring particles on clean series). On `val-full` (`W0`), `freq=0.3` dropped Cohere-2 from `13.37%` Surf / `7.39%` Read → **`12.15%` Surf / `6.21%` Read** (`-1.22 pp` / `-1.18 pp`, Insertions cut in half `2.40% → 1.25%`).
- **Context-window + `htdemucs` vocal-separation ablation (`val-smoke-15`, `54,135` ref chars):**
  - `W2 (120 s, gap=10 s)` degraded (`Ins 1.34% → 1.90%`) by bridging over uncaptioned subtitle gaps.
  - `W3 (stitched 60 s, 0.4 s silence splice)` + `freq=0.3` is model-specific:
    - **`qwen-3.1-flash`:** `11.57% / 5.46%` (`W0 raw`) → **`10.63% / 4.79%`** (`W3 raw`, `-0.94 pp` Surf / `-0.67 pp` Read); Demucs was a no-op (`10.71% / 4.83%`).
    - **`mai-2.5`:** `10.07% / 4.44%` (`W0 raw`) → **`10.03% / 4.37%`** (`W3 demucs`, `-0.07 pp` Read combined).
    - **`cohere-2` vLLM (`freq=0.3`):** `11.19% / 5.64%` (`W0 raw`) → `11.09% / 5.50%` (`W3 raw`) → **`10.84% / 5.17%`** (`W3 demucs`, `-0.33 pp` Read from Demucs once `freq=0.3` caps repetition loops).
- **Stage B Backlog (deferred until after Stage C hotwords/context engineering):**
  1. **Demucs optimization (for `$0` local Cohere-2 path):** Profile `htdemucs` (`~152×` RTF at `batch_size=1`, FP32, CPU `scipy.signal.resample_poly`); test GPU resampling (`torchaudio`), batching, and FP16/BF16 if local Cohere-2 remains a target runtime.
  2. **Model-specific windowing:** Verify `MAI-2.5` `W3 raw` vs `W3 demucs` and `W1 (60 s)` vs `W3 (stitched 60 s)` once hotword biasing settles; confirm `qwen-3.1-flash` `W3 raw` on `val-full` (`$0.32`).
  3. **Deterministic Gold v1.1 hygiene (before unlocking `test`):** Recompute `chars_per_s` on punctuation-stripped text, strip `[TV]`/`[TEL]`/`))((` tags and bilingual `.ass` English pairs.

### 10.5 Stage C Hotwords, Demucs Profiling & Confidence-Routing Spike (Measured)

- **Fast `htdemucs` on RTX 5090 (coexisting beside `cohere-transcribe-2-vllm`):**
  - Profiling `25` clips (`20.5 min`) showed `91.1%` of wall time in `apply_model`'s serial `bs=1` FP32 loop (`7.3%` CPU resample); inside the model, `20.3%` was `native_group_norm` FP32 fallback and `16.2%` was `aten::copy_` dtype bouncing.
  - Batched chunk inference (`bs=16`) + GPU resampling + native FP16 weights (keeping only complex STFT/iSTFT in FP32 and `crosstransformer` under autocast) + vocals-only `iSTFT` jumped throughput **`3.4×` lossless (`153× → 523×` RTF, `38.57 dB` SNR, `4.24 GB` VRAM)** and **`4.0–4.3×` (`614–662×` RTF)** at `overlap=0.10/0.05`.
- **Per-series AniList hotwords (`val-smoke-15`, `W3 stitched 60 s`, `54,135` ref chars):**
  - Local `cohere-transcribe-2.0-vllm` `hotwords` is a confirmed no-op (byte-for-byte identical output).
  - `qwen-3.1-flash` rejects `keyterms` (`HTTP 400`) and `prompt` is a wash (`10.63% / 4.79%` → `10.60% / 4.86%`).
  - **`microsoft/mai-transcribe-2.5` `keyterms`** (with `fugashi` surname/given-name expansion in `series_context.py`) dropped Surface CER to **`9.27%` (`W3 raw + keyterms`)** and **`9.16%` Surf / `4.14%` Read (`3.54%` Excl-`9513`) on `W3 demucs + keyterms`** at `$0` extra API cost (`$0.3460` = `~$0.29–$0.50/cour`).
- **Cohere-2 Confidence-Routing Spike (`transformers` `output_scores=True` + `return_alignment_logits=True` + `FrequencyPenaltyLogitsProcessor(0.3)`):**
  - **Per-token localization (`tokens_freq03.jsonl`, `~4.8 MB` for `1,143` segments, `~41k` tokens):**
    - Token-level AUROC for flagging exact wrong tokens: **`0.788`** (`token_entropy`), `0.785` (`-token_logprob`), `0.783` (`1 - margin`).
  - **All three heads of `CohereAsrV2` carry genuine, orthogonal error signal (matched `freq=0.3`, `Read CER >= 10%`):**
    - Decoder LM head (`mean_ent`): **`0.802` AUROC** (`W0`, `0.799` Excl-`9513`), **`0.842`** (`W3`, `0.814` Excl-`9513`).
    - Layer-8 CTC head (`ctc_nll_per_word` via `F.ctc_loss`): **`0.742` AUROC** (`W0`, **`0.758` Excl-`9513`**).
    - Layer-24 Word-Boundary head (`unexplained_gap_s` — 100 ms bins where boundary head fires `> 0.12` with 0 aligned words): **`0.722` AUROC** (`W0`, `0.708` Excl-`9513`), **`0.807`** (`W3`, `0.746` Excl-`9513`).
    - **Combined 3-head LOSO router (`mean_ent + ctc_nll_per_word + unexplained_gap_s`)** on silence-bounded `W0` segments: **`0.851` AUROC** (`+0.049` over `mean_ent` alone!), capturing **`52%` / `62%` / `68%` / `77%`** of the Cohere→MAI Reading CER gap (`5.62% → 4.96% / 4.83% / 4.75% / 4.64%`) at **`10%` / `15%` / `20%` / `30%`** audio budget (`~$0.03–$0.08/cour`).
  - **Live end-to-end splice finding (`W3` mid-stream `0.35 s` cuts vs. `W0` natural silence boundaries):**
    - Slicing `4.88 s` sub-clips mid-stream inside `60 s` `W3` blocks (`367 / 2,424` spans, `15%` audio, `$0.0564` live spend) yielded only `-0.34 pp` Surf / `-0.14 pp` Read (`10.81% / 5.16% → 10.47% / 5.02%`) because cutting on tight `0.35 s` pauses introduces splice-boundary artifacts.
    - **Architectural takeaway:** Escalation units should be **natural silence-bounded VAD segments (`>= 1.5–2.0 s` pauses, `~5–15 s` spans)** — not mid-dialogue `0.35 s` slices — so `MAI-2.5` re-transcribes clean, self-contained turns with zero boundary duplication or clipping.





