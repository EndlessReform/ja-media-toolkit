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
  - **4 / 25 initially failed full-episode alignment (`MAD = 259 s – 530 s`,
    300× separation from valid episodes), splitting into 1 cleaning/parser failure and
    3 genuine source mismatches:**
    - `anilist-4725-e1` (**rescued by cleaning**): `parse_ass()` leaked unsorted ASS
      vector drawings (`m 0 0 l 0 16...`), `※` glossary footnotes, and duplicated
      `0.1 s`-offset English OP karaoke shadow layers at `391.5 s`. Because CTC
      forced alignment is strictly monotonic, forcing those unmatchable lyrics pushed
      the Viterbi cursor `+768 s` into the future with no recovery. After stripping
      drawings, `※` notes, non-Japanese cues, and `<1 s` duplicates, the exact same
      full-episode call dropped from **`MAD = 322.97 s` to `MAD = 0.04 s`**
      (`92.7%` within `±1 s`, `Q1..Q4 = +1.12 / +1.12 / +1.11 / +1.11`), bringing the
      effective cohort success rate to **22 / 25**.
    - `anilist-12445-e9` (**source mismatch**): bilingual Chinese + Japanese fansub
      (`诸神字幕组`) that bypassed `subtitle_lid`.
    - `anilist-10793-e11` (**source mismatch**): bilingual English + Japanese subtitle
      that bypassed `subtitle_lid`.
    - `anilist-10447-e11` (**source mismatch**): 52-minute double-episode SRT
      (`3,118 s`) paired with 24-minute audio (`1,467 s`).

## Implications for Production Design

1. **Full-episode alignment is Pass 1, not an unguarded single pass:** Passing the
   entire episode in one request eliminates crop-edge clamping, removes Silero VAD
   window orchestration, and absorbs arbitrary constant or piecewise shifts without
   `ffsubsync` or `alass-cli`. However, because global CTC is strictly monotonic,
   one burst of unmatchable/duplicated text mid-episode can cause a cursor runaway
   (`anilist-4725-e1`). Any episode that fails Pass-1 `local_mad_s` needs either
   stricter pre-cleaning or a segmented fallback (e.g., 3–5 minute overlapping chunks).
2. **Demucs vocal separation is not needed by default:** Raw anime audio yields
   `0.03–0.15 s` MAD across diverse series; vocal separation can remain an optional
   diagnostic fallback rather than a batch prerequisite.
3. **Pre-flight subtitle hygiene is a prerequisite gate:** Parsing ASS metadata
   correctly, sorting cues, stripping non-spoken drawings/notes/duplicates, and
   fixing upstream LID + duration checks eliminates avoidable failures before any
   GPU work runs.
4. **Local residual gating handles both episode and cue quality:** Measuring piecewise
   offset continuity (rolling-window median offset and local residual
   `|Δ_i - local_median_Δ|`) cleanly accepts piecewise commercial-break episodes,
   rejects mismatched pairs, and flags isolated drifted cues (such as `00028` on
   `anilist-2904-e23`) for optional tight-window re-alignment.

## Prioritized Prerequisite Gates & Implementation Order

Before implementing the Silver `forced_alignments` asset, resolve the upstream
gates below in order. Each gate is small, independently testable, and prevents
known corpus failures from leaking into GPU backfill.

### Gate 0 — Subtitle Parsing & Cleaning Hygiene (`packages/core`, **do first**)
Fixes `anilist-4725-e1`-class failures and establishes a clean cue contract.
- **Upgrade `parse_ass()`** (`packages/core/src/ja_media_core/transcripts.py`):
  - Preserve ASS `Style` and `Effect` fields in `SubtitleCue.metadata`.
  - Strip vector drawing commands (`{\p1}`..`{\p0}` / raw `m 0 0 l ...` paths).
  - Fix codec/extension fallback in `lid_item.py` and `subtitle_lid/compiler.py`
    so `.ass`/`.ssa` files never fall through to `parse_srt()` when `codec` is missing.
- **Promote deterministic cleaning** from `research/srt-cleaning-survey` into
  `packages/core`: sort by `(start_s, end_s)`, strip `※` glossary notes, deduplicate
  near-identical overlapping ASS shadow/outline cues (`<1 s`), and emit an
  alignment-only view that excludes non-Japanese karaoke/sign lines while keeping
  display text intact.
- **Tolerate minor SRT defects** (e.g., single inverted cue `end_s < start_s`) with
  a structured diagnostic instead of failing the entire episode.

### Gate 1 — Language ID & Span Sanity (`packages/core` + `packages/data`, **do second**)
Stops genuinely mismatched tracks (`anilist-12445-e9`, `anilist-10793-e11`,
`anilist-10447-e11`) before alignment runs.
- **Fix Chinese+Japanese blind spot in `subtitle_lid.py`**
  (`packages/core/src/ja_media_core/subtitle_lid.py`):
  - Gate the Japanese fast-path shortcut on `long_line_no_kana_ratio` (already
    computed by `calculate_script_metrics()`, currently unused) so 50/50 `zh+ja`
    tracks are sent to FastText instead of auto-passing as `JAPANESE`.
  - Tighten `japanese_lid_ratio` (currently `0.60`, which classifies tracks with
    up to 39% English lines as `JAPANESE`) so mixed `en+ja`/`zh+ja` tracks land
    in `BILINGUAL`.
- **Add duration sanity check:** Surface `audio_duration_s` on
  `canonical_episode_inputs` (or during `cleaned_subtitles` compilation) and flag
  tracks whose subtitle span grossly disagrees with audio length (e.g.,
  `max_cue_end_s / audio_duration_s > 1.15` or `< 0.50`).

### Gate 2 — Worker Handoff Scaling Fixes (`packages/data`, **do third**)
Prevents operational blowups when scaling Celery + DuckLake from 100 CPU LID items
to ~2,500 GPU alignment episodes (`packages/data/src/ja_media_data/workers/`).
- **Deterministic cross-run `request_id`:** Remove `campaign_run_id` from the
  `request_id` hash (`lid_handoff.py:139`) so retries/restarts reuse already-written
  S3 result markers instead of re-running completed work.
- **Eliminate per-item DuckLake DML loops:** Stop issuing per-row `DELETE`/`INSERT`/
  `UPDATE` commits on `worker_handoff_items` inside the dispatch loop (which causes
  thousands of tiny DuckLake Parquet commits); batch handoff state commits or keep
  in-flight state in PostgreSQL.
- **Bound S3 polling:** Replace `O(N)` per-tick `GET` loops with `list_objects_v2`
  prefix listing or bounded in-flight windows.
- **Dispatch by operation in `workers/app.py`:** Replace the hardcoded
  `execute_lid_item` call with a registry keyed by `envelope.payload.operation`.

### Phase 3 — Production `forced_alignments` Silver Asset (after Gates 0–2)
- Implement `cleaned_subtitles` and `forced_alignments` DuckLake Silver tables and
  Dagster assets backed by the remote `cohere-transcribe-2-adapter` HTTP service.
- Run Pass-1 full-episode alignment, score with rolling-window `local_mad_s` and
  `local_inlier_ratio_1s`, and trigger a segmented fallback (3–5 min chunks) if
  Pass-1 shows a mid-episode cursor runaway.
- Validate on a 100–200 episode canary before full ~2,474-episode backfill (~80 min
  on RTX 5090).

### Phase 4 — Adapter Hardening & Later Polish (deferred)
- Split `deploy/cohere-transcribe-2-adapter/adapter.py` (388 lines) and
  `ctc_posteriors.py` (312 lines) below the 300-line soft limit, and add an LRU
  cap on `/tmp/cohere-audio-cache`.
- Optimize `canonical_inputs` manifest re-reads (`selection.py:72`) if corpus grows
  well past ~2.5k episodes.

## Open Design Decisions to Confirm Later

These four choices only affect Phase 3 and can wait until Gates 0–2 are done:
1. **Token granularity:** cue-level only vs. cue + word/morpheme timings.
2. **Isolated drifted cues:** automatic `±15 s` tight-window re-alignment vs. flag-only.
3. **Asset boundary:** standalone `cleaned_subtitles` Silver asset vs. folded into alignment.
4. **Long recordings (>35–40 min movies/specials):** fixed overlapping chunk cap to
   bound adapter GPU VRAM.
