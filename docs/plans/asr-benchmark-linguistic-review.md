# Anime ASR benchmark · Phase 2 findings · 2026-12-11

**Keep reading CER for broad comparison. Prioritize meaning changes at low
CER and wrong written words at zero CER before tuning pronunciation rules.**
The MAI baseline still leads. A correct reading is useful for shadowing, but
a wrong word can make a mined sentence actively misleading.

### How much does the current review miss?

Current normalization on the same 9,555 validation segments puts 2,193
above or at the triage cutoff (maximum reading CER across models ≥15%).
Of the rest, 4,139 have a nonzero MAI reading error. The threshold selects
expensive mistakes in character counts, which can miss short changes inside
long windows. These examples fell below it for **all three models**.

| Reference → MAI | MAI edits / reading length | Consequence |
| --- | ---: | --- |
| 珍種 → 禁酒 twice, plus 人見 → 瞳 | 3 / 171 | Audio #75 clearly says ちんしゅ. A rare type becomes abstinence from alcohol. |
| 信じられる → 信じられない | 3 / 111 | Reverses polarity. Both peers agree with the reference (557ed7d1:0054). |
| ずるいです → 辛いです | 2 / 30 | Unfair becomes painful. Audio needed to resolve disagreement (9035d4e8:0077). |
| 六騎聖 → 6期生 | 11 / 156 | All three render a fictional title as a school cohort (a37f1184:0030). |

IDs abbreviate canonical ID prefix and segment number. Text disagreement
alone cannot establish what was spoken. Even all-model agreement can
mislead. In #99 the audio sounds like はかぜちゃん, the reference says
葉風ちゃん and all three models write 博士ちゃん.

**Zero reading error.** Of 3,491 MAI ties, 1,584 differ on normalized
surface. Three independent reviewers agreed on the first ten such pairs.
Four involved the same name 人見 written as 仁美 or 瞳, so this calibration
set cannot estimate prevalence. Kana ひとみ was acceptable for listening.

In a separate random 100 from the remaining 1,574, a reviewer marked 81
acceptable, 11 likely wrong names or fictional terms, three lexical risks
and five uncertain. 内申に響く → 内心に響く (school record vs inner feelings)
and 貴官 → 機関 (formal address vs organization) show why names alone are
insufficient. These are text judgments from five series. Do not extrapolate
14% to all lines. A SequenceMatcher replacement containing kanji on both
sides selected 321 of 1,584 and caught 12 of the 14 concerns in the same
sample (21 selected). Validate on fresh episodes before automating. It
missed トーシロー → 藤四郎. Audio #90 illustrates a limit of listening too.
絶て, 立て and 盾 sound alike. Check the surrounding scene before deciding.

### Which errors are spurious?

Replayed the scorer immediately before 5d2f61d and the current normalizer
against identical saved predictions. Rates use each version's own denominator.

| Model | Previous → current reading CER | Errors becoming ties | Ties becoming errors |
| --- | ---: | ---: | ---: |
| MAI | 5.014% → 4.859% | 265 | 288 |
| Qwen | 6.058% → 5.935% | 169 | 267 |
| Cohere | 7.389% → 7.322% | 156 | 277 |

MAI has fewer total edits per reference character but fewer perfect lines.
ブレーカー paired with ブレイカー occurs in 32 newly penalized lines.
Check the series spelling before folding long vowels. Among 46 MAI rows
with identical normalized surfaces but different readings, 105 edits
contribute just 0.020 percentage points. Defer general punctuation tweaks.

- **Pronunciation.** In #40 the speaker says まひろ. MAI and Qwen get it
  right. OpenJTalk reads 真広 as まさひろ. In a sensitivity check on 162
  references containing 真広, replacing it with まひろ on both sides before
  conversion reduced MAI edits from 478 to 310. Four lines got worse.
  This is a candidate for a series-specific reading check. Never rewrite
  displayed names globally. The current triage prompt still attributes
  readings to UniDic, which now supplies diagnostics only.
- **Reference coverage.** In #35 the clip audibly continues with 葉風ちゃんが
  吉野… after the reference ends. All three models incur ten edits each.
  In #68 a leading かい is audible before 人生. Count these separately from
  invented speech. #60 preserves 待て while omitting the grunt.
- **Missing speech.** A reviewer classified all 177 unresolved Qwen rows
  from text and peer outputs. 44 contain useful Japanese, 24 are ambiguous,
  106 mostly sounds and three other material. Of the 137 under three
  seconds, 31 contain useful wording (1.47% of all 2,105 short clips).
  Series 9513 alone accounts for 106 of 177. The historical SFX label
  at ≥0.8 would exclude 13 of the 44 useful cases. Keep mixed lines.
  In the smoke audio I heard うるせぇ (#58) and 待てよ or 待ってよ followed
  by すごい (#98) despite empty Qwen output. MAI also missed a clearly
  audible カッコいい in #96. Lost replies matter across models.

### Review coverage and next decision

Three reviewers separately covered ties, Qwen omissions and 100 nonzero
MAI mismatches with surface differences plus all 46 equal-surface mismatches.
I inspected 60 low-error MAI differences and checked selected full lines
against both peers. Random text draws used separate Python Random(42)
samples in manifest order. Groups overlap. The ignored local directory
research/asr-benchmark/output/reports/audit/49bd582 contains review.jsonl
(438 distinct IDs across the sampled groups and omissions, text order
reference, MAI, Qwen, Cohere). The 46 equal-surface cases are separate.

For audio, 1,123 smoke rows matched full references, IDs and timestamps and
had all three predictions. Using smoke predictions and full historical
labels, draw 20 without replacement per planned group in order with seed
42 (no series balancing), then include eight remaining Qwen no-word clips.
listen.html plays local WAVs with shuffled models and a reference reveal.
listen.json preserves the order. I listened to **31 of 108**, including
all 12 no-word clips, then targeted useful contrasts. This was a spot check,
not a blind estimate. Reviewed numbers were 2, 6, 16, 20, 21, 24, 28, 35,
40, 45, 50, 55, 57, 58, 60, 68, 69, 75, 76, 81, 82, 87, 90, 95, 96,
97, 98, 99, 100, 106 and 108. Full-episode context remains unverified.

**Recommended next experiment.** On held-out episodes compare the current
review queue with an equal listening budget that includes kanji replacements,
polarity changes and lost short replies below threshold. Count confirmed
misleading lines per review minute and keep random controls. Record impact
per model (usable, spelling edit, meaning changed, speech lost, uncertain)
alongside existing clip-level causes. Separate boundary spill from omitted
dialogue. Revisit scorer changes only if this changes model selection or
reliably saves manual corrections. No new labels or scorer behavior adopted.

## Proposal for Gemini Neon review · lexical equivalence

**Original proposal, reviewed below.** Test whether Japanese dictionary entries can
distinguish spelling preferences from wrong vocabulary. Start with UniDic
through Fugashi, retaining the spelling of proper nouns. Compare Sudachi on
the same examples. Approval would authorize an offline experiment only.
Keep the current scores and their history intact. Choosing a primary metric
requires a separate decision after validation.

For sentence mining, サスケ君 and サスケくん should be interchangeable.
Learning 内心 where the speaker is discussing 内申 would teach the wrong
word. Surface CER charges for both changes. Reading CER forgives both.
A dictionary lemma groups spellings of a word. It can distinguish words that
sound identical, but cannot by itself resolve the intended sense in a scene.

### What the installed analyzers actually returned

| Input | UniDic lemma | UniDic role | Pronunciation |
| --- | --- | --- | --- |
| 君 in サスケ君 | 君 | suffix | クン |
| くん in サスケくん | 君 | suffix | クン |
| 君 in 君は誰 | 君-代名詞 | pronoun | キミ |
| 構想 / 高層 | 構想 / 高層 | common nouns | コーソー |
| 内申 / 内心 | 内申 / 内心 | common nouns | ナイシン |
| 分かる / わかる | 分かる / 分かる | verbs | ワカル |

Sudachi also unifies the suffix via normalized_form() while dictionary_form()
retains くん. Sudachi can treat 科学技術 as one token and 化学技術 as two.
UniDic splits both before 技術. This matters if every token costs one edit.
Versions in the benchmark lockfile are Fugashi 1.5.2, UniDic Lite 1.0.8,
SudachiPy 0.7.0 and SudachiDict Core 20261015.

### Pilot results and limits

Reused the 100 MAI pairs above, excluding the ten calibration pairs. Apply
normalize_surface_ja to each side and compare entire ordered token sequences
for equality. UniDic keys were (lemma or surface, pos1, cForm). The guarded
variant adds the original token spelling when pos2 is 固有名詞. Sudachi keys
were (normalized_form(), part_of_speech()[0], part_of_speech()[5]). Retain
auxiliaries and particles. These are comparisons of whole lines. No lexical
edit distance or model ranking has been computed.

| Rule | Acceptable pairs matched / 81 | Likely harmful pairs kept distinct / 14 | Uncertain pairs matched / 5 |
| --- | ---: | ---: | ---: |
| Surface | 0 | 14 | 0 |
| Reading | 81 | 0 | 5 |
| UniDic | 58 | 13 | 2 |
| UniDic preserving proper nouns | 58 | 14 | 2 |
| Sudachi | 51 | 14 | 1 |

The first two rows follow from sample selection. UniDic gave 潤一郎 and
純一郎 the same lemma ジュンイチロウ. Preserving proper nouns fixed that
miss **on the sample that motivated the change**. It may also penalize
acceptable kana such as ひとみ. The 14/14 result needs independent testing.
A line can remain distinct for an unrelated difference while its harmful
substitution disappears. Inspect the changed words within each line.

### Proposed offline experiment after approval

1. Freeze the same 9,555 val-full IDs and three saved models. In
   research/asr-benchmark, join output/slices/val-full/manifest.jsonl
   ref_text to output/runs/val-full/*.jsonl hyp_text by segment_id.
   Use Phase 1 retry and no-words handling. Check coverage against the
   [Phase 1 totals](asr-benchmark-audit.md#phase-1-findings--2026-12-11).
   Pin input hashes, scorer revision, analyzer versions and sampling seed.
2. Run locally on CPU. Compare both analyzers and the simpler alternative of
   accepting only dictionary-confirmed spelling variants at aligned spans.
   Keep unknown words literal. Test parsing before punctuation removal,
   since deleting boundaries can change the analysis of 大神くん、君は.
   Check suffixes, kana fallbacks, compounds, names, numbers and ambiguous
   segmentation. Require 内申／内心 and 科学／化学 to remain distinct.
   Require 信じられる／信じられない and 食べた／食べる to retain their
   grammatical differences. Lemma alone loses inflection.
3. Compare token edit rate against a conservative character score that
   forgives aligned equivalent spans and otherwise retains surface edits
   with the original surface reference length. Keep unchanged text free of
   penalties from tokenization alone. Report each denominator. Never compute
   character distance on serialized grammatical tags. Compare examples,
   rankings and review yield across metrics with different units.
4. Reserve fresh episodes outside the pilot where available. Report overlap
   if the pilot spans too many episodes. Draw random controls and separately
   sample newly forgiven and newly penalized spans across models and series.
   Include partial errors inside long lines. Blind model and rule names,
   listen where local audio exists and mark unresolved context explicitly.
   Measure missed meaning changes, needless corrections and review time.
   Promote a rule only if it reduces needless corrections without hiding
   more consequential mistakes on fresh material. If results are mixed,
   keep it as a review aid and retain the existing benchmark.
5. Keep per-segment comparisons, token alignments, summaries and timing
   under ignored output/reports/audit/<revision>/<input-hash>/ in the
   benchmark directory. Join by model run and segment ID for review.
   Record conclusions here. No new service, database or CLI is proposed.
   Costs are local parsing, manual review and maintaining dictionary-specific
   regression examples. Sudachi is currently a transitive dependency.

**Replay boundary.** Any number of text-only scoring passes can reuse saved
references and hypotheses. Changing scoring, tokenization or thresholds
requires no transcription. Changing clip audio, windowing, prompts, hotwords
or decoding requires matching saved predictions or new inference. Missing
word timings and confidence traces cannot be recovered from text alone.
Fresh paid triage calls are unnecessary for this comparison.

### Questions for the second opinion

- Is preserving all proper-noun spellings too strict for kana fallback?
  Can we protect conflicting kanji without accepting unrelated homophones?
- Which token features preserve inflection without charging for parser
  disagreements? Where should compound boundaries affect edit cost?
- Would forgiving aligned variants within surface CER be easier to interpret
  than a separate token score? Which failure cases would change that choice?
- What independent review would justify making this the primary metric for
  choosing subtitles to mine?

## Second opinion · Gemini Neon review

**Verdict: approve the offline experiment with a narrower scope.** Using UniDic
`lemma` or Sudachi `normalized_form()` to separate orthographic variation
(*hyōki-yure*) from lexical substitutions is standard, battle-tested Japanese
NLP—not a 1990s rule-based pipeline—provided it stays a lightweight dictionary
check rather than evolving into bespoke POS or word-sense heuristics.

### Scope tightenings before running

1. **Drop Token Edit Rate; test fail-closed span forgiveness on Surface CER
   only.** Japanese token edit distance suffers from segmentation jitter and
   incomparable denominators across analyzers. Instead, align `ref_s` and
   `hyp_s` at the character level: equal spans always cost `0`, and only
   substitution spans consult the analyzer. If the analyzer confirms equivalence
   (same lemma/normalized form, same POS + inflection, passes script guard),
   forgive the span (`0`); on parser disagreement or OOV, **fail closed** and
   retain the Surface CER edit cost and original denominator
   (`0 <= Forgiven Surface CER <= Surface CER`).
2. **Test Sudachi in `SplitMode.A`.** Default Mode `C` creates the compound
   mismatch (`科学技術` vs `化学技術`). Mode `A` matches UniDic short-unit
   granularity with a single parameter. Note also that `unidic-lite` 1.0.8 is a
   ~2011 snapshot whereas `SudachiDict Core` 20261015 is current; if Sudachi
   wins and is promoted, add `sudachipy` and `sudachidict-core` as direct
   dependencies via `uv add`.
3. **Parse before punctuation removal.** Running the analyzer on
   NFKC-normalized text with punctuation intact (then dropping punctuation
   tokens) avoids boundary misparses such as `大神くん、君は`.
4. **Keep the experiment time-boxed alongside low-CER triage.** Phase 2 showed
   that severe meaning reversals (`珍種→禁酒`, `信じられる→信じられない`) have
   nonzero reading CER and were missed due to the 15% clip cutoff, so lexical
   equivalence complements—rather than replaces—better low-CER triage.

### Answers to the four review questions

- **Proper nouns vs. kana fallback:** Preserving all `固有名詞` spellings is too
  strict for acceptable kana fallbacks (`ひとみ` for `人見`) and misses
  mis-tagged names. Prefer a **script-conflict guard**: never forgive
  kanji-to-different-kanji substitutions (`人見→瞳`, `潤一郎→純一郎`,
  `内申→内心`, `貴官→機関`), while allowing kanji-to-kana with matching reading
  and lemma (or tagging it separately as `kana_fallback`).
- **Inflection features & compound boundaries:** `(lemma, pos1, cForm)` for
  UniDic and `(normalized_form(), pos[0], pos[5])` with `SplitMode.A` for
  Sudachi are sufficient when gated as fail-closed forgiveness on Surface CER.
- **Forgiven Surface CER vs. Token Edit Rate:** Forgiven Surface CER is easier
  to interpret, shares a denominator with Surface CER, and guarantees unchanged
  text incurs zero penalty.
- **Promotion criteria for a primary metric:** Learner-usable transcript quality
  is genuinely distinct from both raw Surface CER (noisy on *hyōki-yure*) and
  Reading CER (blind to homophones). Lexical-forgiven Surface CER is a viable
  **primary decision metric for mining and model selection**—with raw Surface
  CER and Reading CER retained as dictionary-free regression anchors—if it
  passes three criteria on held-out episodes outside the 100-pair pilot:
  1. **Forgiveness precision ≥ 95%** (minimal false forgiveness of meaning
     changes);
  2. **Harmful-homophone retention ≥ 90%** on zero-reading-CER errors; and
  3. **Decision or review payoff** (clarifies model ranking on learner impact or
     measurably increases confirmed misleading lines found per review minute).


### Disposition after review

The [proposed implementation tranches](asr-benchmark-lexical-experiment.md)
adopt the shared surface denominator and compare UniDic with Sudachi A.
They revise substitution-only handling for unequal-length spellings and
separate validation of the metric from testing the review queue.
