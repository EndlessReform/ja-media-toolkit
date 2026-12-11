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

### Phase 3 — Production `forced_alignments` Silver Asset (**DONE — `08a7688`, `bdfe671`**)
- Implemented Silver `forced_alignments` (`forced_alignment_episodes` +
  `forced_alignment_cues`, migration `010_forced_alignments.sql`) backed by direct HTTP
  calls (`bsz = 1`, `c = 3`) to `cohere-transcribe-2-adapter`, per-episode S3 result
  markers, and 500-episode DuckLake checkpoints.
- Added the corpus-grain alignment review UI (`/operator/alignments`,
  `/operator/alignments/{canonical_id}`, exact-border clip playback, and SRT download).

### Phase 3.1 — Canary-Driven Fixes & Full-Corpus Backfill (**DONE — `4890270`, DEV snapshot `166`**)
1. **Merged contiguous/interleaved identical-text splits (`deduplicate_overlapping_cues`):**
   Merges back-to-back identical-text WebVTT/SRT and ASS splits (`<= 0.20 s`) and
   strips pure symbol/music-only cues (`♪～`, `～♪`).
2. **Tightened acceptance gate + Pass-2 overlapping-context fallback:**
   Tightened `accepted` to `local_mad_s <= 0.35`, `local_inlier_ratio_1s >= 0.85`, and
   `max_contiguous_outlier_run < 8` (`r > 1.0 s`). Added overlapping-context (`±8` cues,
   `±15 s` pad) 4-minute Pass-2 segmented re-alignment (`cohere-transcribe-2-pass2-v2`).
3. **Full-corpus backfill results (DEV DuckLake snapshot `166`, `1,904` canonical episodes,
   `~1h 45m` on RTX 5090, `0` crashes, `495,506` aligned cues):**
   - **`accepted`: `1,152`** (`1,055` `.srt` at `0.040 s` med MAD / `94.8%` med inlier,
     `87` via Pass-2; `97` `.ass` at `0.040 s` med MAD / `96.4%` med inlier, `9` via
     Pass-2).
   - **`needs_fallback`: `243`** (`220` `.srt`, `23` `.ass`):
     - `137` already `>= 85%` inlier (`0.049 s` med MAD) — mostly tripped `run = 8–11`
       on OP/ED songs.
     - `70` borderline `70–85%` inlier (`0.076 s` med MAD) — led by `anilist-57` (BECK,
       English dialogue/songs).
     - `17` partial breaks `40–70%` inlier (`0.217 s` med MAD).
     - `19` severe `< 40%` inlier (`9.35 s` med MAD) — **`17 / 19` are upstream matching
       bugs**, not aligner failures: `7 / 19` are `anilist-2159` (*Big Windup* S2 audio
       bound to S1 AniList ID `2159`), `10 / 19` are Kitsunekko `PTN.parse()` mis-parsing
       CRC32 hashes as episode numbers (`[E23AD666]` → ep 23, `[B0538E3D]` → ep 3),
       `1 / 19` is `anilist-20614-e12` (English speech in Australia), and only `1 / 19`
       (`anilist-1536-e15` cue 159 fight scene) is a genuine severe aligner collapse.
   - **`no_usable_subtitle`: `509`** (`479` no Kitsunekko files; `30` Gate 1
     `span_exceeds_audio`).

### Phase 3.2 — Preprocessing Hygiene, Episode-Matching Guard, and Kana-SFX Policy (**DONE — `ce1d1e0`, `6b7b3a3`**)

Human spot-listening on borderline `accepted` episodes (`anilist-348-e2`,
`anilist-16498-e8`, `anilist-21711-e5`) plus a full-corpus DuckDB audit across all
`414,069` `accepted` cues in snapshot `166` and two `flash_lite` subagent text audits
(`batch8_outlier_text.json`, `batch9_leaked_labels.json`) identified three distinct
pre-Gold issues:

- **Measured corpus findings (`414,069` `accepted` cues, snapshot `166`):**
  - `21,671` cues (`5.23%`) have `local_residual_s > 1.0 s`; `29,997` cues (`7.2%`)
    carry `cleaning_flags != ''`, accounting for `26.4%` (`5,720`) of all outliers.
  - **Leaked speaker/SFX parentheticals (`2,531` cues):** **`2,312` (`91.3%`)** occurred
    when `cleaning_flags != ''` (`219` when unflagged). In a 41-cue cross-series
    subagent audit (`batch9_leaked_labels.json`), **`40 / 41` (`97.6%`)** were
    `flagged_bypass_speaker_or_sfx` (e.g. `（笹部）`, `（窓が開く音）（宗介）`,
    `20:00（フタマルマルマル）`), `1 / 41` was an unmatched opening parenthesis, and
    `0 / 41` were legitimate dialogue.
    - **Root cause:** `clean_subtitle_text()` in
      `packages/core/src/ja_media_core/subtitle_cleaning.py` still contains an early
      `if flags: return` bypass inherited from the LLM-routing prototype, which skips
      all speaker-label, parenthetical-SFX, and reading-gloss stripping whenever
      `repetitive_kana` or another flag triggers.
  - **Outlier text taxonomy (`batch8_outlier_text.json`, `50` `local_residual_s > 1.0 s`
    cues across `50` accepted series):**
    - `25 / 50` (`50%`): `normal_dialogue` (acoustic/BGM/overlap timing drift).
    - `19 / 50` (`38%`): `non_lexical_sfx` (breathing/grunts/exclamations such as
      `ハァ ハァ…`, `はうっ はうっ はうっ はうっ…`, `うわッ`, `フッ`). Notably,
      space-separated repeats (`ハァ ハァ…`, `はうっ はうっ…`) had `cleaning_flags == ''`
      because `screen_subtitle_flags()` checks `repetitive_kana` without collapsing
      whitespace first.
    - `3 / 50` (`6%`): `lyrics_or_song`; `2 / 50` (`4%`): `leaked_markup_or_label`;
      `1 / 50` (`2%`): `other_non_dialogue`.

- **Recommended Phase 3.2 scope of work:**
  1. **Remove the `if flags: return` bypass in `clean_subtitle_text()`:** Always run
     deterministic speaker-label, parenthetical-SFX, and reading-gloss cleanup while
     still returning `flags` as metadata for downstream filtering. Eliminates `>90%` of
     leaked speaker/SFX parentheticals immediately.
  2. **Tighten `screen_subtitle_flags()` for inline kana SFX & vocalizations (no NER/LLM
     required for v1):**
     - Collapse whitespace/punctuation before checking `repetitive_kana` so
       `ハァ ハァ…` and `はうっ はうっ…` are flagged consistently.
     - Add a narrow, deterministic `non_lexical_vocalization` flag for cues composed
       solely of short kana interjections/grunts/gasps (with unit tests verifying real
       short Japanese dialogue like `はい`, `うん`, `えっ`, `いや`, `そう` is not
       flagged).
     - At Gold ASR-benchmark export time, filter out cues with `cleaning_flags != ''`
       or `local_residual_s > 0.5 s` (retaining `~360k+` clean, tightly-aligned lexical
       Japanese cues). Optional LLM text polish remains decoupled and only ever needs to
       inspect the `~7%` flagged subset if mining/Anki later wants to rescue them.
  3. **Fix upstream episode-matching bugs (`17 / 19` severe failures):**
     - Fix `matches_runtime_episode()` in
       `envs/services/src/ja_media_services/kitsunekko_subtitles/episode.py` to prefer
       indexed `episode_local` over `PTN.parse(stem)` (preventing CRC32 hash digits from
       masquerading as episode numbers).
     - Add an exact `episode_local == episode_number` guard in
       `packages/data/src/ja_media_data/products/forced_alignment/candidates.py`.
     - Add a binding override for *Big Windup* Season 2 (`anilist-2159` → Season 2
       AniList ID).
  4. **Calibrate Gold episode promotion bar:** Spot-check a small slice of the `137`
     `needs_fallback` episodes that already have `>= 85%` inlier (`0.049 s` med MAD) and
     only tripped `max_contiguous_outlier_run = 8–11` on OP/ED lyrics before deciding
     whether to trim/exclude OP/ED runs or keep them out of Gold v1.

### Phase 4 — Gold v1 (`canonical_aligned_subtitles`, **DONE**)
- **Contract (model-agnostic episode grain):** Added DuckLake migration
  `011_canonical_aligned_subtitles.sql` and Dagster asset `canonical_aligned_subtitles`
  (`gold-aligned-v1` promoted from `cohere-transcribe-2-pass2-v3`). Each row points to
  two durable S3 artifacts per episode (`gold/dev/canonical-aligned-subtitles/gold-aligned-v1/<canonical_id>.{srt,json}`):
  a human-consumable `.srt` and a cue-grain `.json` manifest carrying per-cue
  `benchmark_eligible` (`flags == ''`, `|local_residual_s| <= 0.5 s`,
  `0.4 <= dur <= 15.0 s`, `1.5 <= chars/s <= 20.0`, `not is_series_repeat` across
  `>= 3` episodes of the same series, plus stray `≫`/`≪` and unclosed `((` cleanup).
- **Model-configurable ASR windowing:** `build_asr_segments()` in
  `packages/data/src/ja_media_data/products/canonical_aligned_subtitles/segments.py`
  greedily merges contiguous `benchmark_eligible` cues up to any model's `max_segment_s`
  (e.g. `28 s` Whisper, `35 s` Cohere, `None` for 1:1 cues) without baking windowing
  into durable Gold.
- **Materialized DEV Gold v1 splits (`1,153` episodes, `80` series, `330,243` clean cues,
  `196.98` hours of aligned speech, `0` series leakage across splits):**
  - `train`: `904` eps (`69` series; `831` `.srt` / `73` `.ass`), `259,151` cues, `152.11 h` (`0.039 s` med MAD)
  - `val`: `124` eps (`5` series; `112` `.srt` / `12` `.ass`), `32,727` cues, `21.66 h`
  - `test`: `125` eps (`6` series; `113` `.srt` / `12` `.ass`), `38,365` cues, `23.21 h` (`0.047 s` med MAD)
- **Deferred follow-ups (non-blocking):** audio-level OP/ED fingerprinting (needed only
  for full-episode long-form ASR), *Big Windup* S2 (`anilist-2159`) binding override, and
  optional LLM polish on the `~7%` flagged Silver cues.

## Open Design Decisions to Confirm Later

These four choices only affect Phase 3 and can wait until Gates 0–2 are done:
1. **Token granularity:** cue-level only vs. cue + word/morpheme timings.
2. **Isolated drifted cues:** automatic `±15 s` tight-window re-alignment vs. flag-only.
3. **Asset boundary:** standalone `cleaned_subtitles` Silver asset vs. folded into alignment.
4. **Long recordings (>35–40 min movies/specials):** fixed overlapping chunk cap to
   bound adapter GPU VRAM.
