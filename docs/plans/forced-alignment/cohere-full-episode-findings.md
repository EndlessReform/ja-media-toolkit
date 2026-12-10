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

### 4. Full Kitsunekko `.ass`/`.ssa` Corpus Audit (`canonical_episode_inputs` snapshot `152`)

Audited all `144` canonical AniList series (`1,904` episodes, `1,491` with Kitsunekko
matches; `4,034` Kitsunekko files = `2,295` `.srt`, `1,698` `.ass`, `41` `.ssa`) and
cached `1,726 / 1,739` raw `.ass`/`.ssa` files locally (`871,443` cues across `6,459`
`(file, style)` buckets):

- **Coverage:** `80.0%` (`1,193 / 1,491`) of Kitsunekko-matched episodes have an `.srt`
  (`679` both `.srt` + `.ass`, `514` `.srt`-only); **`20.0%` (`298` episodes across `22`
  ASS-only series)** are `.ass`/`.ssa`-only. In a 15-episode random side-by-side sample
  where both exist, `15 / 15` `.srt` files were clean monolingual Japanese (`0` leftover
  tags), whereas `5 / 15` `.ass` counterparts were noisy bilingual tracks → **always
  prefer `.srt` over `.ass` when both exist**, and use Gate 0 style filtering to unlock
  the `20%` `.ass`-only slice.
- **Embedded Bronze tracks:** `100%` (`3,085 / 3,085`) of `canonical_subtitle_inputs`
  tracks are already stored as `.srt` (ffmpeg-converted at ingest); a 30-track sample of
  `declared_language = 'jpn'` tracks was `30 / 30` `non_japanese` (English anchors).
- **Measured ASS hazards (`1,726` files):**
  - Unsorted `[Events]`: `894` files (`51.8%`)
  - Style-separable bilingual (JA + non-JA `Style`s, often with `Default` = EN/ZH):
    `589` files (`34.1%`); `224,326` cues (`25.7%`) in `non_ja_style` buckets
  - Zero-duration events: `8,939` total (`7,961` empty after `clean_ass_text()`, `978`
    non-empty); inverted-duration (`end_s < start_s`): `33` files (70% of sampled
    inverted cues are real spoken Japanese dialogue with corrupted `end_s` — must be
    retained with a diagnostic, not dropped)
  - UTF-16 encoding: `242` files (`14.0%`)
  - Vector drawings (`{\pN}`): `142` files (`8.2%`, `107,514` drawing events)
  - Separate ASS furigana/ruby layers: `15,460` cues (`96%`) in named ruby styles
    (`JP-furigana`, `Rubi`, `Ruby`) + `637` cues (`4%`) in half-size unnamed ruby styles
    (`OP_JAPkana`, `ED_JAPkana`, `Float_jp`); `4,380` inline `漢字（かな）` cues across
    `345` files
  - `※` glossary notes: only `5` files (`0.29%`) — not a general ASS rule
  - `\pos(...)` trap: `58` files put `\pos(...)` on real Japanese dialogue styles (`JP`,
    `Default`), so `\pos` cannot be dropped blindly.
- **Gate 0 + Gate 1 LID transition matrix (`1,725` valid `.ass`/`.ssa` files):**
  - `japanese → japanese`: `1,381`
  - `bilingual → japanese` (**rescued**): `334`
  - `non_japanese → japanese` (**rescued**): `6` (all `6/6` verified valid rescues)
  - `japanese → bilingual` (**demoted**): `4` (`3` mixed-style `zh+ja`, `1` `ja+en`
    episode set in Australia; **`0` false rejections** of monolingual Japanese subs)
  - External validity (`flash_lite` audits): `18 / 18` dropped cues from rescued series
    correctly dropped (`0` false positives); `0 / 18` bilingual leaks in kept cues.

### 5. Cohere `/align/batch` Throughput Sweep (`melchior-1:8010`, RTX 5090)

Tested `8` full ~24-minute episodes (`191.0 min` audio, `359` Cohere chunks, `8/8`
cache hits) and `16 × 60 s` short crops:

| Workload | `bsz` | `max_chunks` | Wall | Speed | `decode_s` | `encoder_s` | `align_s` |
|---|---:|---:|---:|---:|---:|---:|---:|
| Full episodes (`8 × 24m`) | `1` | — | `15.31 s` | `748×` | `4.09 s` | `5.09 s` | `3.17 s` |
| Full episodes (`8 × 24m`) | `2` | `128` | `13.75 s` | `834×` | `2.21 s` | `5.38 s` | `3.36 s` |
| Full episodes (`8 × 24m`) | `4` | `128` | `12.54 s` | `914×` | `1.20 s` | `5.16 s` | `3.35 s` |
| Full episodes (`8 × 24m`) | `8` | `128`/`256` | `502` | — | — | OOM | — |
| Short crops (`16 × 60s`) | `1` | — | `1.96 s` | `490×` | `0.90 s` | `0.63 s` | `0.15 s` |
| Short crops (`16 × 60s`) | `4` | `128` | `1.08 s` | `885×` | `0.25 s` | `0.46 s` | `0.15 s` |
| Short crops (`16 × 60s`) | `16` | `128` | `1.03 s` | `930×` | `0.25 s` | `0.45 s` | `0.13 s` |

- **Key finding:** One 24-minute episode (~45 Cohere `<=35 s` chunks) **already
  saturates the RTX 5090 encoder** (`encoder_s` is flat at `5.09–5.38 s` across
  `bsz=1..4`). All full-episode batching gains came from parallel `ffmpeg` decode.
- **Optimal production shape:** **`bsz = 1` `/align` with client `concurrency = 3`**
  pipelines CPU `ffmpeg` decode (`0.51 s`) + CPU Viterbi (`0.40 s`) over the locked GPU
  encoder pass (`0.64 s`), giving `~1,800–2,000×` real-time (`~20–25 min` for `1,491`
  episodes, `~35–40 min` for `2,474` episodes) with zero cross-episode padding drift and
  zero OOM risk. `/align/batch` remains useful for batched short-crop re-alignments.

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

### Gate 0 — Subtitle Parsing & Cleaning Hygiene (`packages/core`, **DONE — `a60e723`**)
- Upgraded `parse_ass()` / `clean_ass_text()` / `parse_subtitle()` / `decode_subtitle_bytes()`
  in `packages/core/src/ja_media_core/transcripts.py` (UTF-16 BOM + CJK fallback, `{\pN}`
  vector drawing stripping, `[V4+ Styles]` font sizes, per-cue ASS signals, stable
  `(start_s, end_s)` sorting, `timing_issue` diagnostics without dropping real dialogue,
  and tolerant `strict_timing=False` on `parse_srt()`).
- Fixed missing-codec `.ass`/`.ssa` dispatch in `lid_item.py` and `subtitle_lid/compiler.py`.
- Implemented corpus-measured style-level ASS alignment-view filter in
  `packages/core/src/ja_media_core/ass_filter.py` (`non_ja_style`, `ruby_style`,
  `karaoke_or_effect_style`, `burst_or_dup_style` guarded by `style != main_style`).
- Promoted vetted deterministic cleaning (`clean_subtitle_text()`,
  `deduplicate_overlapping_cues()`) into `packages/core/src/ja_media_core/subtitle_cleaning.py`.

### Gate 1 — Language ID & Span Sanity (`packages/core`, **DONE — `a60e723`**)
- Fixed both `zh+ja` blind spots in `packages/core/src/ja_media_core/subtitle_lid.py`:
  gated the `JAPANESE` fast-path on `long_line_no_kana_ratio <= 0.20`, allowed Han-based
  bilingualism (`long_line_no_kana_ratio >= 0.15`) in the `BILINGUAL` branch, and
  tightened `japanese_lid_ratio` from `0.60` to `0.80`.
- Added pure `check_subtitle_span(cues, audio_duration_s)` using `p98` cue end time in
  `packages/core/src/ja_media_core/subtitle_cleaning.py`.

### Adapter Hardening (`deploy/cohere-transcribe-2-adapter`, **DONE — `dde5f3c`, `3f6cf16`**)
- Extracted `contracts.py`, `batching.py`, and `audio_cache.py` (reducing `adapter.py`
  from 388 to 355 lines), added `POST /align/batch`, and added LRU disk-cap eviction
  (`ALIGNER_AUDIO_CACHE_MAX_GB`, default `10.0 GB`) to `/tmp/cohere-audio-cache`.

### Gate 2 — Worker Handoff Scaling Fixes (`packages/data`, **deferred / decoupled from Phase 3**)
Only required if scaling Celery-backed `subtitle_lid` or routing alignment through
Celery. Because `cohere-transcribe-2-adapter` is already an HTTP service and `bsz = 1`
with `concurrency = 3` saturates the 5090, Phase 3 `forced_alignments` can call the
HTTP adapter directly with S3 result markers + 500-episode DuckLake checkpoints,
bypassing Celery/RabbitMQ entirely.

### Phase 3 — Production `forced_alignments` Silver Asset (**NEXT**)
- Implement Silver `forced_alignments` (and confirm whether `cleaned_subtitles` is a
  standalone Silver asset) backed by direct HTTP calls (`bsz = 1`, `c = 3`) to
  `cohere-transcribe-2-adapter`.
- Candidate selection order: prefer `.srt` over `.ass`/`.ssa` when both exist (`80%`
  of covered episodes); apply Gate 0 ASS style filter on `.ass`-only episodes (`20%`);
  require Gate 1 `JAPANESE` + span sanity.
- Durability & snapshot hygiene: write per-episode content-addressed JSON result
  markers to Garage S3 (zero lost work on crash) and commit DuckLake Silver snapshots
  in **500-episode checkpoints** (~3–5 clean snapshots for full backfill).
- Validate on a 100-episode canary before full backfill (`~20–25 min` for `1,491`
  episodes, `~35–40 min` for `2,474` episodes on RTX 5090).

### Phase 3.1 — Canary-Driven Fixes (Backlog before Full Backfill)
1. **Merge contiguous identical-text splits (`deduplicate_overlapping_cues`):**
   Netflix/WebVTT→SRT simultaneous-speaker splits slice one spoken line into
   back-to-back contiguous cues (`[t0, t1]` + `[t1, t2]` where `end_1 == start_2`).
   Found `140` such split duplicates across the `18` `needs_fallback` episodes in the
   100-episode canary (e.g., `anilist-57-e8` cues `164–180`, causing a `+336 s`
   monotonic CTC runaway). Merging contiguous identical-text cues
   (`|cue.start_s - prev.end_s| <= 0.05 s`) is lossless and fixes both `.srt`
   simultaneous-speaker splits and `.ass` scene-cut splits.
2. **Pass-2 segmented fallback for global CTC collapses:**
   For `needs_fallback` episodes where global monotonic CTC collapses or runs away
   mid-episode (e.g., `anilist-75-e5` collapsing at cue `84`), re-align in
   overlapping 3–5 minute windows (and/or fall back to Kitsunekko candidate #2) so a
   local mismatch cannot poison the rest of the episode.

### Phase 4 — Post-Phase-3 Hardening & Gold Promotion
1. **Pass-2 fallback (~5–10% of episodes):** For Pass-1 `local_mad_s` failures, retry
   with segmented 3–5 min overlapping chunks and/or Kitsunekko candidate #2; quarantine
   remaining failures (~2–5%).
2. **Cue-level outlier handling (~2–5% of cues):** Flag high local-residual cues
   (`|Δ_i - local_median_Δ|`) as `low_confidence` or optionally run batched `±15 s`
   tight-window re-alignment via `/align/batch`.
3. **Human listening calibration:** Spot-listen to ~20–30 stratified episodes (~100 cues)
   across `local_mad_s` bands (SRT, rescued ASS, piecewise cuts, borderline MAD, outlier
   cues) before promoting Silver to Gold `canonical_aligned_subtitles`.
4. **Optional LLM text polish (decoupled from timing):** Layer nuanced vocalization/SFX
   text cleanup later if needed for mining/Anki without re-running alignment.

## Open Design Decisions to Confirm Later

These four choices only affect Phase 3 and can wait until Gates 0–2 are done:
1. **Token granularity:** cue-level only vs. cue + word/morpheme timings.
2. **Isolated drifted cues:** automatic `±15 s` tight-window re-alignment vs. flag-only.
3. **Asset boundary:** standalone `cleaned_subtitles` Silver asset vs. folded into alignment.
4. **Long recordings (>35–40 min movies/specials):** fixed overlapping chunk cap to
   bound adapter GPU VRAM.
