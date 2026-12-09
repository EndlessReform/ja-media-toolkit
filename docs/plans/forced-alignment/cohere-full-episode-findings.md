# Cohere Transcribe 2.0 Forced-Alignment Findings

This note records measured results from evaluating `CohereLabs/cohere-transcribe-2.0`
in encoder-only forced-alignment mode (`deploy/cohere-transcribe-2-adapter`) against
the earlier `Qwen3-ForcedAligner-0.6B` baseline on canonical DEV anime episodes.

## Model Architecture & Long-Audio Behavior

From the `cohere-transcribe-2.0` technical report (Sections 2.2–2.3, 3.2, Appendices A–B)
and inspection of `transformers.models.cohere_asr_v2`:

- **Stage 1 (ASR):** 2B FastConformer encoder-decoder trained on large-scale multilingual
  speech across 14 languages (Japanese FLEURS CER `2.28%` vs Whisper-large-v3 `4.61%`
  and Qwen3-ASR-1.7B `5.28%`; HushBench silence/music hallucination rate `0.00%`).
- **Stage 2 (Timestamps, frozen encoder):** Two lightweight heads trained on 15k hours
  across all 14 languages:
  - **Layer 8 CTC head (`80 ms` grid):** 14,964 tokens + blank, trained with Bayes-risk
    CTC (`beta = 1`) to reduce peakiness.
  - **Layer 24 boundary head (`10 ms` grid):** 2M-parameter dilated convolution head
    (4 residual blocks, `650 ms` receptive field) fusing Layer 24 encoder states with
    10 ms log-Mel features, followed by a dynamic program (`±480 ms` search window around
    each CTC anchor, `0.05` per-frame penalty, `60 ms` minimum word length).
- **Noise robustness:** At `−5 dB` SNR white noise, the boundary head retains `55.4%`
  `F1@20ms` on TIMIT and `46.8%` on Buckeye (where Qwen3-ForcedAligner, WhisperX, and
  MFA fall below `31%`), explaining why raw anime audio with BGM and SFX aligns cleanly
  without Demucs vocal separation.
- **Long-audio chunking (Appendix B):** The processor splits long recordings into
  `<= 35 s` chunks at the lowest-energy point in each chunk's last `5 s`, encodes all
  chunks in parallel within the native `<= 35 s` RoPE window, concatenates the CTC and
  boundary frames into one continuous timeline, and runs one global Viterbi + boundary
  DP pass across the full recording.

Because chunking happens inside the processor before global forced alignment, the
`60 s` window cap inherited from Qwen3 is unnecessary for Cohere.

## Measured Results

All Cohere runs below executed on a single RTX 5090 (`melchior-1:8010`) on raw
unseparated audio from DEV Bronze S3.

### 1. Crop-Edge Benchmark (`corpus-slice-2026-08-22`, 216 requests)

| Metric | Qwen3-ForcedAligner-0.6B (`c=32`) | Cohere Transcribe 2.0 (`c=4`) |
|---|---:|---:|
| Median / max request latency | `0.861 s / 2.371 s` | `0.329 s / 0.881 s` |
| Broken token order | `111 / 216` | `0 / 216` |
| Timestamps outside crop | `7 / 216` | `0 / 216` |
| Clamped to crop edge (`<= 0.2 s`) | `47 / 144` | `2 / 144` |
| Middle-ordered max border shift (med / p95 / max) | `0.137 s / 56.226 s / 188.111 s` | `0.062 s / 5.869 s / 47.489 s` |

### 2. Window-Size Sweep (`anilist-2904-e23`, 1,447 s, 419 cues)

Centered on cue `00395` (`1319.776 s -> 1323.405 s`; human listening reference `Δstart ≈ -0.38 s`):

| Window | Cues | Wall time | `00395 Δstart` | `00395 Δend` | Median `Δstart` | Broken |
|---|---:|---:|---:|---:|---:|---:|
| `30 s` | 8 | `0.15 s` | `-0.386 s` | `-0.814 s` | `-0.402 s` | `0` |
| `60 s` | 17 | `0.15 s` | `-0.426 s` | `-0.774 s` | `-0.395 s` | `0` |
| `120 s` | 32 | `0.21 s` | `-0.426 s` | `-0.774 s` | `-0.393 s` | `0` |
| `300 s` | 80 | `0.51 s` | `-0.380 s` | `-0.809 s` | `-0.386 s` | `0` |
| `600 s` | 173 | `1.02 s` | `-0.420 s` | `-0.769 s` | `-0.379 s` | `0` |
| `FULL (1,447 s)` | 419 | `1.98 s` | `-0.376 s` | `-0.805 s` | `-0.373 s` | `0` |

Agreement between `FULL` and `60 s` across the 17 overlapping cues: median `|Δstart| = 0.0495 s`.

### 3. Single-Shot Full-Episode Run Across 25 Diverse Series

Cohort: `canonical-diverse-fceb3c7aa02d` (25 series, `609.9 min` / `10.16 hr` audio,
`9,977` cleaned cues, `concurrency=1`).

- **Total wall time:** `49.9 s` (`734× real-time`, `~1.8–2.6 s` per full 24-minute episode).
- **Broken token order:** `0 / 9,977`.
- **Episode classification from per-cue `Δ_i = aligned_start_i - source_start_i`:**
  - **16 / 25 clean constant offset (`MAD = 0.03 s – 0.15 s`):** Includes large shifts
    solved in one pass without pre-shifting — e.g. `anilist-20534-e12` (`+93.06 s`,
    `MAD = 0.10 s`, `97.1%` within `±1 s`), `anilist-8630-e7` (`-9.16 s`, `MAD = 0.07 s`),
    and `anilist-10490-e2` (`-8.54 s`, `MAD = 0.15 s`).
  - **5 / 25 piecewise commercial-break / edit cuts (all tracked cleanly):**
    - `anilist-9513-e14`: `Q1/Q2 = -0.9 s` -> `Q3/Q4 = +9.1 s` (`+10.0 s` mid-episode cut).
    - `anilist-12293-e13`: `Q1/Q2 = +91.0 s` -> `Q3/Q4 = +92.2 s` (`+91 s` OP shift + `1.2 s` cut).
    - `anilist-9919-e16`: `Q1/Q2 = -39.8 s` -> `Q3/Q4 = -159.8 s` (`-120.0 s` TV break removed).
    - `anilist-18507-e12`: `Q1–Q3 = +0.1 s` -> `Q4 = +54.7 s` (`+54.6 s` late cut).
    - `anilist-20462-e3`: gentle `~0.4 s` drift (`85.2%` within `±1 s`).
  - **4 / 25 genuinely corrupt or mismatched source subtitles (`MAD = 259 s – 530 s`,
    300× separation from valid episodes):**
    - `anilist-12445-e9`: bilingual Chinese + Japanese fansub, unsorted cues.
    - `anilist-10793-e11`: bilingual English + Japanese subtitle.
    - `anilist-10447-e11`: 52-minute double-episode SRT (`3,118 s`) paired with 24-minute audio (`1,467 s`).
    - `anilist-4725-e1`: unsorted ASS vector drawing commands (`m 0 0 l 0 16...` at `1339.8 s` ahead of `5.1 s`).

## Implications for Production Design

1. **Full-episode alignment replaces VAD/60 s windowing:** Passing the entire episode
   in one request eliminates crop-edge clamping, removes Silero VAD window orchestration,
   and absorbs arbitrary constant or piecewise shifts without `ffsubsync` or `alass-cli`.
2. **Demucs vocal separation is not needed by default:** Raw anime audio yields
   `0.03–0.15 s` MAD across diverse series; vocal separation can remain an optional
   diagnostic fallback rather than a batch prerequisite.
3. **Pre-flight subtitle hygiene matters:** Sorting cues by `source_start_s`, stripping
   ASS vector drawing commands, and checking language/duration sanity before alignment
   prevents avoidable failures (`anilist-4725-e1`) and rejects mismatched tracks early.
4. **Local residual gating handles both episode and cue quality:** Measuring piecewise
   offset continuity (e.g., rolling-window median offset and local residual
   `|Δ_i - local_median_Δ|`) cleanly accepts piecewise commercial-break episodes,
   rejects mismatched pairs, and flags isolated drifted cues (such as `00028` on
   `anilist-2904-e23`) for optional tight-window re-alignment.
