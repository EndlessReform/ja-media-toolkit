# Anime ASR · lexical CER implementation proposal

**For Gemini review · 2026-12-11 · pending implementation.** Recommend
making lexical CER the primary measure of written fidelity for sentence
mining if the revised scorer passes Tranche 6. Retain surface and reading
CER alongside it. A learner should be able to look up the right word,
recognize the grammatical form and trust a character's written name.

Start with the personal-name rule and measure AniList coverage. Keep
pronunciation overrides optional. Neither a general name resolver nor a
contextual grammar classifier should block the PR.

## Why revisit the decision?

The [frozen experiment](asr-benchmark-lexical-experiment.md) removed 6,692
of 23,620 MAI surface edits on held-out episodes (28.3%). In separate
samples, all 100 reviewed credits were acceptable and 63 of 66 harmful
homophone occurrences retained a penalty. Three misses motivate this work.
The 95% Wilson interval for retention was 87.5–98.4%, with additional
uncertainty from repeated terms and episodes. These figures describe the
existing candidate. The revised rules have not been validated.

The [queue trial](asr-benchmark-queue-review.md) answers a different
question. Only five of 36 selections differed between the two expanded
queues. Each set of five produced three hits. In clip 6, 博士ちゃん 吉野くん
against 葉風ちゃん 吉野君 cost four edits out of eight. Removing the two
君 → くん edits correctly left 葉風 → 博士 penalized. The clip then fell
out of the queue. A binary hit count gives no credit for measuring that
difference correctly. This supersedes the earlier proposal to require
review throughput or a model ranking change for adoption. Neither changing
the winner nor lowering CER alone establishes better learner judgments.

## 5A · protect written names and grammatical contrasts

**Measured scope.** Replayed the token metadata at the credited offsets
across all 9,555 segments and three saved models. Of 21,319 credited token
pairs, 9,821 went from no kanji to some kanji. Restricting that direction
to UniDic pos2 = 固有名詞 on either side affected 188, including 51
トウキョウ → 東京 and 12 イケブクロ → 池袋. Restricting it to pos3 = 人名 on
either side affected 103 occurrences across 47 segments and 13 distinct
pairs. Of these, 69 were かなめ → 要 and nine マオ → 真央, all in series 71.
These are model occurrences, not 103 independent mistakes.

**Proposed rule.** For an otherwise eligible credit, preserve the original
surface cost if the reference token is kana and the hypothesis introduces
kanji for a personal name. Preserve the opposite direction when all existing
checks pass. Keep the different-kanji veto. Do not exempt an unsupported
spelling solely because another character shares that reading. The probe
used absence of kanji as a proxy for kana. Compare a strict kana check
against all 47 segments before choosing the exact predicate. Inspect cases
such as サガラ → 相良 where the kanji may be correct. Record any legitimate
credits lost alongside harmful credits prevented.

**Grammar probes.** Both installed analyzers report the same normalized
root for the following forms. UniDic exposes these distinctions on the stem.

| Input | Lemma | orthBase | cType | pron |
| --- | --- | --- | --- | --- |
| 行きません | 行く | 行く | 五段-カ行 | イキ |
| 行けません | 行く | 行ける | 下一段-カ行 | イケ |
| いけません | 行く | いける | 下一段-カ行 | イケ |
| 使いません | 使う | 使う | 五段-ワア行 | ツカイ |
| 使えません | 使う | 使える | 下一段-ア行 | ツカエ |

All five stems have cForm = 連用形-一般. Pronunciation equality already
blocks 行きません → いけません and 使いません → 使えません. Adding cType
equality would reverse only three existing credits, all つくせ → 尽くせ.
Inspect these before adding a hard veto. Require regression tests for
both contrasts regardless of whether the extra check ships.

In 自転車の二人乗りは絶対にいけませんぞ, writing 行けません can suggest
inability to go. The analyzer gives both forms the same grammatical
features even in context. Requiring identical orthBase would also reject
ordinary kana variants. Keep this as a documented residual ambiguity and
a review fixture. Avoid a phrase blacklist while its prevalence is unknown.

## 5B · measure the name-reading opportunity

The local output/anilist-export.jsonl contains both name.native and
name.full on all 111 exported character records for the five series.
Series 71, 2904, 9513 and 11703 each have 25 records, and 14075 has 11.
This measures field completeness within the export. It says nothing about
cast completeness or how often the names occur in dialogue.

| Exported native | Exported full | Candidate reading or spelling check |
| --- | --- | --- |
| 不破真広 | Mahiro Fuwa | 真広 → まひろ |
| 鎖部葉風 | Hakaze Kusaribe | 葉風 → はかぜ |
| 皇神楽耶 | Kaguya Sumeragi | 神楽耶 → かぐや |
| 千鳥かなめ | Kaname Chidori | Preserve かなめ |
| メリッサ・マオ | Melissa Mao | Preserve マオ |
| 大神零 | Rei Oogami | 大神 → おおがみ |

The right column is inferred. [AniList CharacterName](https://anilist.gitbook.io/anilist-apiv2-docs/docs/reference/object/charactername)
has no dedicated kana pronunciation field. The benchmark's
[series_context.py](../../research/asr-benchmark/src/asr_benchmark/series_context.py)
selects native or full for hotwords, losing the pairing in that derived list.
Read both from the same exported character record before flattening.
Keep existing hotwords and predictions fixed.

Measure coverage on actual reference mentions. Report unique characters,
mention counts, ambiguous splits, collisions, unmatched names, and how many
currently penalized kana fallbacks a reviewed mapping could rescue. Separate
repeated model outputs from distinct pieces of dialogue. For scale, both
analyzers retained 145 真広 → まひろ pairs in development. Manually check
the high-frequency candidates first. If a handful of names dominate, prefer
a small reviewed table over maintaining general transliteration logic.

## 5C · optional series-specific lookup

Only proceed if 5B shows useful recoverable errors. Generate candidates
locally from paired names and existing name segmentation. Reversed order,
long vowels, aliases and fictional readings make automatic conversion
uncertain. Abstain on competing matches and review every accepted mapping.
Store the series ID, character ID, native and Latin names, accepted written
component and kana, source hash and review decision together. Keep the
candidate report in the ignored experiment output. If adopted, version
only the reviewed mappings with the benchmark.

Allow a reviewed reading to rescue a known written reference name rendered
in kana within that series. Require the complete aligned name component.
Never use it to turn two conflicting kanji spellings into a match. Preserve
真広 → 真宙 as an error. Unknown, ambiguous and out-of-series cases retain
the baseline decision. Leave the transcript, global dictionary and reading
CER unchanged. Compare 5A alone against 5A plus the lookup on identical
inputs. Changing hotwords is a separate ASR experiment.

## 6 · independent validation and stopping rule

Freeze the proposed rule before sampling. The previous holdout informed
these changes and is now regression material. Use fresh episodes where
available, otherwise reserve unseen spelling pairs and report overlap.
If the saved pool cannot supply the target, report the shortfall. Do not
count duplicates or synthetic cases as independent corpus observations.

| Review group | Target | Purpose |
| --- | ---: | --- |
| Random newly credited or retained credits under the candidate | 300 | Estimate precision over all candidate credits |
| Uncommon distinct credited pairs | 200 | Find long-tail mistakes hidden by repetition |
| Independently identified harmful homophones | 200 | Check exact-word penalty retention |
| Grammar contrasts | 100 | Test polarity, modality and inflection, with authored fixtures reported separately |
| Affected personal-name segments | All 47 | Inspect every changed decision, including correct kanji |
| Accepted series mappings | All | Check spelling, reading, segmentation and scope |

Split raw pairs across blinded reviewers. Include neighboring dialogue,
listen where clips exist and double-review disagreements. Keep model names,
rule decisions and expected labels hidden. Score the exact word and report
uncertain cases, per-series spread, denominators and confidence intervals.
Keep enriched samples separate from the random precision estimate. Compare
surface, reading and lexical decisions on the same judgments. Quantify
avoidable penalties removed and harmful words newly forgiven.

**Proposed gates.** At least 98% acceptable credits on the random draw,
at least 95% retention of independently flagged harmful homophones, all
known inflection and conflicting-kanji regression fixtures passing, and exact
replay reproducibility. Report uncertainty alongside point estimates. Require
a concrete reduction in unnecessary corrections over raw surface scoring.
If results are borderline or a series shows systematic harm, retain the
experimental score pending review. No requirement to change model order.

Use JEV only if reviewer disagreement or volume justifies it. Calibrate on
an independently judged subset before bulk use. Ask whether the substitution
would teach a wrong word, form or identity. Measure disagreements by category.
Do not use the judge as its own validation set. No paid judging is authorized
by this proposal.

## 7 · integration, ownership and estimates

The research benchmark owns the scorer. Run locally against saved manifest
and prediction JSONL joined by segment ID, with Phase 1 retry handling.
Preserve the existing frozen [_lexical.py](../../research/asr-benchmark/src/asr_benchmark/_lexical.py)
baseline and its validation hash. Keep the candidate separately identifiable.
Record rule revision, dictionary versions, input hashes and mapping revision
in output/reports/audit/lexical/<run-hash>/ under research/asr-benchmark.
Keep run and segment IDs, offsets, raw costs, credited costs and reasons
for paired inspection. Reuse the existing score report if promoted. Keep
surface and reading values available and label older reports by revision.
No new service, CLI, database or retranscription is needed for text replay.

| Tranche | Difficulty | Estimated engineering time |
| --- | --- | ---: |
| 5A · personal names and grammar tests | Low | 1 h |
| 5B · metadata coverage | Low to moderate | 1–2 h |
| 5C · optional reviewed lookup | Moderate | 2–4 h |
| 6 · sample generation, review coordination and analysis | Moderate | 2–4 h |
| 7 · integration, tests and docs | Low to moderate | 1–2 h |

Planning estimate of 7–13 hours with 5C, or 5–9 without. Manual adjudication
and external API wait time are additional. The recommended PR boundary is
5A, 5B, 6 and conditional promotion in 7. Defer 5C if the mapping payoff
is weak or uncertain.

### Questions for Gemini

1. Does the directional 人名 check need a series-confirmed spelling exception
   for cases like サガラ → 相良? How should mistagged names fail safely?
2. Does cType add useful protection given the observed つくせ → 尽くせ cost?
3. Would a reviewed per-series table cover enough repeated errors to skip
   automatic romanization altogether?
4. Are the proposed sampling units and thresholds sufficient for promotion,
   given the five-series corpus and reuse of earlier review material?
