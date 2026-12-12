# Anime ASR · lexical scoring experiment

**Proposed after [Gemini Neon’s review](asr-benchmark-linguistic-review.md).**
Start with one reversible change to how we count written errors. Remove
surface edits only when the analyzer supports the same word in the same
grammatical form. Keep the original reference length. Drop token edit rate
from this experiment. Its unit changes with tokenization, which makes it
hard to tell whether a score improved because of better subtitles.

The experiment can inform this PR without making a new score the default.
Decide separately whether it helps choose a model or find bad study lines.
No retranscription, paid judging, service changes or new CLI are required.

## What changes after the second opinion

- **Use complete words to decide which edits to forgive.** Local jiwer
  alignment of サスケ君 → サスケくん inserts く and substitutes 君 → ん.
  Forgiving only substitutions leaves one error. 分かった → わかった
  substitutes 分 → わ, leaving かった equal. Parsing those fragments alone
  loses the verb. 食べる → 食べない also contains an insertion and a
  substitution. Adjacency alone cannot justify removing either.
- **Keep kana fallback visible.** Local Sudachi A normalizes both suffixes
  to 君 and splits 科学技術 and 化学技術 into two units each. It keeps
  人見 and ひとみ distinct before さん. Requiring equal normalized forms
  will retain a penalty there. Record those cases separately. Never let
  a matching reading alone erase the difference.
- **Preserve the two existing scores.** Surface CER is independent of the
  dictionary. Reading CER depends on OpenJTalk and its dictionary. Pin the
  versions for replays. The pilot compared whole token sequences. Its
  14/14 result cannot establish the precision of the new span rule.

## Tranche 1 · prove the counting rule on small fixtures

Work locally in the research/asr-benchmark environment. Start with tests
using the same surface normalizer and character alignment as metrics.py.
Get token boundaries from the full utterance with punctuation intact.
Map each token back to normalized character offsets and verify the mapped
text reproduces the scorer’s surface string. Retain raw cost where mappings
are ambiguous, including analyzer rewrites or overlapping candidate spans.

Start with one complete token on each side bounded by matching alignment
positions. Compare UniDic lemma, pos1 and cForm against their counterparts
on the other side, or Sudachi A normalized form, major POS and inflection
within that analyzer. Require known tokens. Block different kanji spellings
when both sides contain kanji and the ordered kanji differ. Measure the
cost of this conservative rule on legitimate variants. Retain standalone
insertions and deletions. Remove all original edits enclosed by a verified
pair exactly once, including length differences. Never realign to improve
a score. Record the original costs and the exact reason for each removal.

| Fixture | Expected result |
| --- | --- |
| サスケ君 ↔ サスケくん, 分かった ↔ わかった | Forgive the entire variant in both directions |
| サスケ君 → サスケくんだ | Keep the extra だ even if the suffix matches |
| 君は誰, 大神くん、君は | Preserve the pronoun distinction and inspect parsing before punctuation removal |
| 内申 → 内心, 科学技術 → 化学技術, 潤一郎 → 純一郎 | Keep the conflicting kanji edits |
| 食べる → 食べない, 信じられる → 信じられない | Preserve negation |
| Unknown names, missing replies, repeated text | No automatic credit from unknown or ambiguous tokens |

**Exit** when identical surfaces always cost zero, adjusted edits stay
between zero and original edits per segment, and the examples above pass.
If a rule needs a growing exception list, stop and report the failing pairs.

## Tranche 2 · replay and choose one candidate

Freeze the saved manifest, predictions, retry policy, dictionaries and
revision by hash or version. Under research/asr-benchmark/output, read
slices/val-full/manifest.jsonl and runs/val-full/*.jsonl. Join by segment_id
within each run. Confirm the [Phase 1 totals](asr-benchmark-audit.md)
before interpreting changes. Include unresolved no-words as empty text.

Keep all 65 episodes touched by the 100 pilot pairs or ten calibration pairs
on the development side. Compare UniDic and Sudachi A there. Inspect newly
forgiven words and still-penalized variants across series, including cases
where only part of a line improves. Report edits removed, skipped mappings,
runtime and repeated error patterns. Pick one candidate before opening the
remaining results. Prefer the simpler existing dependency when results tie.

**Exit** with a frozen rule, sample list and per-span diagnostics, or stop
if neither analyzer removes useful amounts of noise safely. Store ignored
artifacts in output/reports/audit/<revision>/<input-hash>/ keyed by run,
segment ID and character offsets. Keep historical summaries untouched.

## Tranche 3 · validate learner impact independently

The local manifest leaves **59 episodes, 4,483 segments, all five series**
outside the pilot and calibration episodes. These are held out from that
pilot only. Exclude previously inspected lines from fresh judgments and
record other overlap. Score all three models locally. Keep the analyzer
and model hidden during review. Use neighboring lines and available audio.
Mark unresolved cases and report their number separately.

- Randomly sample 100 newly forgiven spans across runs. Count acceptable
  removals over judged removals. Show uncertain cases and the result if
  all uncertain removals were mistakes. Inspect repeated names by episode.
- Independently sample zero-reading-error surface disagreements before
  looking at which edits were removed. Label harmful words first, then
  count how many of those exact words retain their penalty. A different
  error elsewhere in the line earns no credit. Report raw counts and
  uncertainty. A handful of harmful examples leaves promotion undecided.
- Use Gemini’s proposed 95% precision and 90% harmful-homophone retention
  as screening targets. Report numerators, denominators and episode spread.
  Avoid tuning on this set. If either target fails, keep the current defaults.

**Exit** with the decision on safety and paired model results. Lower CER
is guaranteed by construction and cannot demonstrate learner benefit.

## Tranche 4 · test the review queue and decide

This can start alongside tranche 2 using development episodes. Preserve
the current ≥15% reading CER queue as the control. Under equal listening
time, compare it with a queue that also samples low-CER polarity changes,
lost replies and conflicting kanji. Then compare that expanded queue with
and without lexical forgiveness to isolate what the scorer contributes.
Use distinct comparable clips, rotate review order and count confirmed
misleading lines per minute. Report missing audio coverage. Do not treat
a text-only review as a listening result.

**Decision** after the safety checks and a separate usefulness test

- Promote only if the new score improves agreement with independent
  learner judgments when choosing a model. Keep both old scores visible.
- If only review yield improves, use the rule for triage only.
- If the broader queue explains the gain, keep the queue change alone.
  If results are inconclusive, leave the current scorer unchanged.

Any promotion is a separate user decision. If Sudachi becomes a direct
runtime dependency, declare it and its dictionary via uv add in the
benchmark environment. Until then the experiment uses the existing lockfile.

## Tranches 1 and 2 · development results

**Freeze UniDic for independent validation.** Both candidates retained a
nonzero cost on all 14 concerning MAI pilot lines. UniDic cleared the full
cost on 48 of 81 acceptable pairs versus 37 for Sudachi A. All five uncertain
pairs retained a cost. This is development feedback on the same pilot, with
no claim of held-out precision. A residual error elsewhere in a line can
still conceal a wrongly forgiven word.

### Why the rule changed

The proposed lemma, major POS and inflection keys grouped 使え and 使い as
使う, 動詞, 連用形-一般 in both analyzers. We saw this in actual predictions
for 魔法を使えません. Changing it to 魔法を使いません turns inability into
a statement about behavior. **Require matching token pronunciation as an
additional condition** (UniDic pron, Sudachi reading_form). Reading alone
can never authorize a match. Tests cover both directions of サスケ君 and
サスケくん, mixed lines and the negative potential contrast.

The initial projection also skipped roughly 14% of model lines because
the parser saw wave dashes before the scorer's kana elongation step.
Applying the same wave-dash rule before NFKC while keeping punctuation
removed all projection failures on development. The unguarded first pass
is superseded. Its totals cannot isolate the effect of pronunciation.

### Paired development replay

All three full raw surface edit totals matched Phase 1. Only the 65 episodes
listed in research/asr-benchmark/experiments/lexical_development.txt were
lexically scored. Each run covers 5,072 segments and 237,121 surface
characters. The other 59 episodes remain reserved for lexical validation.

| Run | Surface CER | UniDic | Sudachi A | UniDic newly exact lines |
| --- | ---: | ---: | ---: | ---: |
| MAI 2.5 | 10.633% | 7.495% | 8.274% | 471 |
| Qwen Audio 3.1 Flash | 12.220% | 9.157% | 9.974% | 367 |
| Cohere Transcribe 2 | 12.939% | 10.029% | 10.770% | 396 |

The ordering is unchanged. UniDic credited 11,257 spans across all five
series, including 7,533 shared with Sudachi at identical offsets and
spellings. Of 6,446 changed model lines, 5,212 still have errors. Review
those partial matches too. Both passes took roughly 2.3 seconds each on
this machine including JSONL writing, excluding the baseline check.

- Among UniDic-only credits, ねぇ → ねえ (414), ねー → ねえ (389),
  オレ → 俺 (341) and 事 → こと (182) remove recurring spelling noise.
  Sudachi-only credits include つき → 付き (43) and いう → 言う (23).
- Validate names in both directions. UniDic credited 人見 → ひとみ
  42 times where Sudachi did not. Kana to invented kanji such as マオ
  → 真央 can still pass dictionary checks. A reading match cannot verify
  a character's official spelling. Both retained 人見 → 瞳 and 内申 → 内心.
- Conservative misses remain. Both retained 145 aligned 真広 → まひろ
  pairs. The fixed path for サスケ君 → サスケくんだ aligns 君 with だ,
  so the rule keeps all three edits. It cannot safely isolate the suffix
  on that path. Keep this limitation visible during span review.

### Reproduction and handoff

Run from research/asr-benchmark with the original local outputs present.

```sh
uv run --no-sync pytest -q
uv run --no-sync python experiments/replay_lexical.py
```

The frozen run is output/reports/audit/lexical/1988b10bf1346c0a/.
summary.json pins source, split, inputs, lockfile and package versions.
unidic.jsonl and sudachi_a.jsonl contain original and adjusted edit counts,
mapped token pairs, normalized offsets, keys and decisions. Both JSONL
hashes matched on a second replay. Keep this UniDic rule fixed for tranche 3.
No production score, prediction, triage threshold or dependency changed.

## Tranche 3 · independent episode validation

**Advance the frozen candidate to the review-queue experiment. Keep the
existing defaults.** The observed rates cleared both screening targets.
The uncertainty on harmful-word retention still includes values below 90%.
The model order stayed the same, and the cost of missing a wrong study word
is visible in the examples below.

| Held-out check | Result | Target | Approximate 95% Wilson interval |
| --- | ---: | ---: | ---: |
| Acceptable among randomly sampled credits | 100/100 | ≥95% | 96.3–100% |
| Flagged harmful occurrences retaining an edit | 63/66 | ≥90% | 87.5–98.4% |
| Lines retaining every flagged occurrence | 57/60 | — | 86.3–98.3% |

The first sample asks how often a removed edit is safe. The second
deliberately looks where a matching pronunciation could hide a wrong word.
The estimates therefore have different denominators. Intervals assume
independent draws and may be optimistic for recurring terms within a series.
These are model-assisted Japanese text judgments with spot listening.
They do not measure the learner's personal lookup or correction time.

### What slipped through

| Blind ID | Reference → prediction | Why it matters |
| --- | --- | --- |
| 31 | マオ → 真央 | Introduces an unsupported name spelling. The adjusted line scored zero. |
| 137 | 千鳥かなめ → 千鳥要 | The clip confirms the sound. The reference supplies the spelling. Another edit survived elsewhere, concealing this miss in a line-level check. |
| 285 | いけません → 行けません | In 自転車の２人乗りは絶対にいけませんぞ the speaker prohibits an action. The written form invites a reading about inability to go. The adjusted line scored zero. |

Two failures point to a directional distinction. Accepting kana for a known
name helps listening. Supplying kanji for a kana name can teach a spelling
the reference never asserted. Test that distinction on new material if
needed. Avoid tuning a blacklist to these three examples. The rule preserved
捕捉 → 補足, 贖罪 → 食材 and 気道 → 軌道 among other real disagreements.

### Coverage and reproducibility

The frozen scorer processed 4,483 segments from 59 episodes, with 207,761
reference characters per run and no projection failures. All input and
scorer hashes and package versions matched the development replay.
Only the review draws excluded earlier inspections.

| Model | Surface CER | Adjusted CER | Newly exact lines |
| --- | ---: | ---: | ---: |
| MAI 2.5 | 11.369% | 8.148% | 429 |
| Qwen Audio 3.1 Flash | 12.769% | 9.638% | 343 |
| Cohere Transcribe 2 | 13.866% | 10.887% | 354 |

- Three reviewers independently handled disjoint batches of 100 raw
  reference/prediction pairs without model IDs or credit decisions.
  Shuffle 1,873 eligible surface disagreements with equal readings (seed
  1201), taking the first pair per segment until 300. A later overlap
  check excluded IDs 149 and 245 from a previous normalizer comparison.
  Of 298 across 57 episodes, 60 had harmful lexical substitutions, 16
  were uncertain, one concerned punctuation alone and 221 were acceptable.
  Exclude unresolved cases from the harmful-word denominator. Two repeated
  substitutions each occurred twice. Count each occurrence on the original
  character alignment. The 66 occurrences cover 33 episodes.
- A separate reviewer inspected 100 credits randomly drawn from 8,882
  eligible spans outside those 300 segments, mixed with 25 uncredited
  controls (seeds 1202–1204). Neither model nor credit status was shown.
  The credits covered 95 segments, 43 episodes and all five series.
  Cohere supplied 38, MAI and Qwen 31 each. Series 9513 contributed 58.
  No credited case was uncertain, so treating uncertain credits as mistakes
  gives the same result. The review included 14 matching smoke audio
  excerpts across both samples. Most judgments rely on text and context.
- Run `uv run --no-sync python experiments/validate_lexical.py` from
  research/asr-benchmark. The frozen lexical_judgments.jsonl fixture stores
  group, blind ID, run, segment ID, judgment and normalized offsets with
  paired substrings. The script recomputes every selected reading tie and
  intersects the original edit ranges with the exact reviewed words. The
  verified local output is output/reports/audit/lexical/7eaadb55fe77e476/.
  No new transcription, production metric or routing change was made.

## Tranche 4 · listening results

The [matched listening comparison](asr-benchmark-queue-review.md) found
23 misleading clips in each expanded queue and 21 under the current cutoff.
Keep the lexical score experimental. Include low-CER contrasts in future
research samples. The comparison did not establish a benefit from lexical
reranking or measure personal review speed.

## Follow-up · implementation review requested

The [Tranches 5–7 design](asr-benchmark-lexical-implementation.md) revises
the promotion criterion after reviewing the five changed queue selections.
Judge written fidelity directly. Keep queue throughput as a separate outcome.
The frozen experiment remains the baseline until the revised rule passes
independent validation and the user approves promotion.
