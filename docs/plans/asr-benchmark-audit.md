# Anime ASR benchmark audit

Proposed review sequence at 49bd582, including the reading change in 5d2f61d.
Start with score integrity and a listening pass before using small CER gains to
choose a model. A learner should be able to follow the line, look up the right
word or name, and replay a complete utterance for shadowing. Keep surface and
reading CER side by side. Neither measures all three outcomes.

## Quick pass

Paths below are relative to research/asr-benchmark. Local outputs are ignored.
Eight existing tests passed. No new inference or listening review was performed.

- In file order, take the first 200 non-error rows of
  output/runs/val-full/cohere__transcribe-2.jsonl, join to
  output/slices/val-full/manifest.jsonl by segment_id and apply current
  metrics.py to both texts. **37** pairs differed after surface normalization
  but had equal readings. These include ぶれてる／ブレてる and 人見が／瞳が.
  The former is fine for study. The latter could teach the wrong spelling or
  change the referent. Verify the character in context. This convenience sample
  gives neither a corpus rate nor a count of wrong subtitles.
- In output/triage/val-full-census-v2.jsonl, 2,337 unique segments have
  primary choices of asr_model (1,772), harness_or_gold (388) or
  scoring_or_domain (177). At an exploratory label score ≥0.8, 806 flag
  nonlexical sounds, 555 names and only one a normalizer/G2P trap. Labels
  overlap. These are automated judgments on selected clips. A grunt can
  coexist with dropped dialogue. Don't discount all 806 or infer that
  normalization is solved. Verify the historical scorer and selection settings
  before comparing to current results.
- Current probes give 橋 and 箸 the same ハシ, preserve キッテ versus キテ,
  and turn っ！ into an empty reading. The local runtime reports optional
  Nani prediction disabled. Record that setting when reproducing scores.

## 1. Can the numbers be trusted?

Review dataset.py and splicer.py through runner.py, metrics.py and triage.py.
Use a tiny offline fixture with hand-counted edits and identifiable audio edges.

1. Reproduce っ！ against real words. EditCounts.add returns insertions for
   an empty reference without accumulating them. score_predictions reports
   0.0 segment reading CER when the denominator vanishes. Count affected
   rows in val and separate undefined scores from perfect lines. Check empty
   surfaces separately, including hallucinations over silence.
2. Test missing, duplicate, failed, no-words and successful retries in both
   orders. Compare the rows used by scoring and triage. Report coverage per
   model and rerank on shared successful IDs alongside all available rows.
3. Reuse a prediction path after changing audio, hotwords or decoding options.
   Runner skips completed IDs. Trace CLI path selection and check for mixed
   runs. Check source offsets, stitch gaps, clipped syllables and duplicate
   speech against original clips, including OP/ED boundaries where available.

Exit with failing regression cases or explicit passes, affected counts and
before/after score and ranking deltas. Flag incomparable runs before phase 2.

## 2. Which differences matter while studying?

Freeze the shared IDs and replay old and current normalization on identical
predictions locally. Keep raw text and both normalized strings. Check the
triage prompt in triage_schema.py, which still describes UniDic readings.
Current readings use OpenJTalk while UniDic supplies name and OOV diagnostics.

- Start with 100 distinct validation clips using seed 42, balancing series
  and lengths where possible. Draw 20 random controls first, then 20 each
  from remaining reading ties with surface differences, low nonzero errors
  below the default 0.15 maximum across models, high errors flagged for
  sounds or condensation, and high errors flagged for names or omissions.
  Record shortfalls and selection order. The default triage filter can miss
  mistakes shared by all models. Sample from predictions before filtering.
- Listen blind to model identity with adjacent dialogue, then compare the
  subtitle, hypotheses and series names. Mark each hypothesis usable as-is,
  needs a spelling edit, or misleading/incomplete for study. Record timing
  problems separately. Allow uncertain calls and revisit disputed clips.
- Separate cause from learner impact. Probe negation, particles, tense,
  counters, speaker overlap, contractions, homophones, long vowels, small
  っ and clipped endings. Distinguish harmless sounds from meaningful
  responses like うん versus ううん. Check if existing labels can distinguish
  each recurring actionable failure, including ordinary lexical substitutions.
- Group repeated mismatches by text pair, series and model. Show examples
  of false alarms and harmful ties, counts per stratum and disagreements
  with automated labels. Keep random controls separate from enriched samples.

Exit with a short reviewed fixture set and a model comparison by study impact.
Propose a normalization or label change only when it addresses recurring cases
and passes counterexamples. Expand sampling if the model choice remains unclear.

## 3. Where does local CPU time go?

Profile fixed cached predictions locally, separating cold startup from three
warm repeats. Record CPU seconds, wall time, peak memory and clips/second for
slicing, scoring and triage preparation separately. Exclude provider latency.
Count OpenJTalk, UniDic and jiwer calls before optimizing.

metrics.py recomputes alignments for overall, series and matching slices,
and computes discarded hypothesis diagnostics. Try accumulating each edit
tuple once, skipping unused diagnostics, then reusing reference readings
across models if justified. Compare one change at a time. Keep only repeatable
wins with identical counts, slices, review ordering and triage inputs.

## 4. Can a fresh checkout reproduce the result?

Walk README.md through CLI help, a local fixture, resume and report inspection.
Map each output directory to its writer, reader, regeneration cost and safe
reuse conditions. Trace features and triage files absent from the documented
workflow. Check for missing external scripts before calling anything dead.
Inventory imports and callers across research and packages, duplicate loaders,
unused options and stale examples. Review dataset.py (345 lines) for a natural
split if responsibilities diverge. Avoid adding commands just to expose stages.

Exit with a tested minimal runbook, an artifact map and a ranked cleanup list
with callers checked. Preserve expensive predictions. Keep review notes and
derived samples under local output/reports/audit/ keyed by revision and input
hashes. Summarize decisions in this plan after each phase. No new service,
remote writes or paid reruns are needed for the initial review.

## Phase 1 findings · 2026-12-11

**Proceed to listening review with MAI as the baseline.** The three saved
val-full runs support the same ranking on identical segments. Treat the two
smoke Cohere variants as tied. Before running new decoding experiments,
protect against silent reuse of previous inputs. This was an audit only.
The runner, exporter and scoring policy are unchanged.

### Full validation replay

Local files under research/asr-benchmark/output at 49bd582. Join each
runs/val-full JSONL to slices/val-full/manifest.jsonl by segment ID, keep
the latest success, and count unresolved NO_WORDS as empty text. Independently
sum RapidFuzz Levenshtein distances after the current surface and reading
normalizers. Divide by 444,882 surface or 532,271 reading characters.
All 9,555 IDs are unique in the manifest. All three models cover every ID
under this policy, so restricting to common coverage changes neither score.

| Saved model | Surface edits | Surface CER | Reading edits | Reading CER |
| --- | ---: | ---: | ---: | ---: |
| MAI 2.5 | 48,833 | 10.977% | 25,865 | 4.859% |
| Qwen Audio 3.1 Flash | 55,506 | 12.477% | 31,588 | 5.935% |
| Cohere Transcribe 2 | 59,488 | 13.372% | 38,974 | 7.322% |

Only these three files were available for full validation. The historical
frequency-penalty run cannot be verified from them. Avoid comparing old
reading scores directly to this replay. OpenJTalk emitted an overlength
warning during Cohere processing. Its effect on pronunciation is unverified.
No full-validation reference normalized to an empty surface or reading.
Defer that edge case.

**Keep no-words responses in the denominator.** Qwen logged 357 such
responses across 180 IDs. Three later succeeded. Using the first response
instead changes either CER by under 0.001 percentage points. Dropping the
177 unresolved lines would improve reported reading CER to 5.758% and surface
CER to 12.277% while ignoring 1,011 reference characters. Of 2,105 clips
under three seconds, 137 had this outcome (6.51%), versus 40 of 7,450 longer
clips (0.54%). Prioritize these short clips in phase 2. Listen for missed
replies versus vocalizations, silence or faulty boundaries before assigning
blame. Duration alone does not establish the cause.

### Smoke comparison

On val-smoke-15, hosted Cohere and MAI each lack ten different IDs after
HTTP 402/429 failures. Intersect all five usable ID sets, including no-words,
before recomputing both edit sums and reference lengths. Each cell shows
available coverage → shared 1,123 clips, in percent.

| Run | Available / 1,143 | Surface CER | Reading CER |
| --- | ---: | ---: | ---: |
| MAI | 1,133 | 10.075 → 10.066 | 4.361 → 4.326 |
| Qwen 3.1 | 1,143 | 11.569 → 11.601 | 5.405 → 5.397 |
| Cohere hosted | 1,133 | 11.221 → 11.249 | 5.540 → 5.563 |
| Cohere local | 1,143 | 11.237 → 11.266 | 5.562 → 5.560 |
| Qwen3 ASR 1.7B | 1,143 | 16.233 → 16.223 | 8.555 → 8.540 |

The only rank reversal is smaller than the coverage effect. The CLI scores
files independently. Its model labels also collapse distinct filenames,
including actual W3 hotword and baseline runs. Show the run stem and warn
when usable ID sets differ, even if counts match. Preserve per-run coverage
alongside any paired comparison.

### Audio and resume checks

- All five smoke manifests have identical concatenated normalized surface
  text per episode across 15 episodes, 3,955 cues and 54,135 characters.
  Reading lengths range from 64,886 to 64,891 as window boundaries change.
  All 2,997 saved WAV durations match within one 16 kHz sample. This checks
  duration and reference retention, not spoken content. The full slice has
  only a manifest locally. Its 122 adjacent same-episode overlaps reach
  540 ms. Padding may explain some. Do not infer duplicated speech.
  Stitched rows retain outer timestamps only, so internal source offsets
  and OP/ED bleed remain unverified.
- tests/test_benchmark_integrity.py checks exact sample selection and the
  400 ms silent splice with a synthetic waveform. It also checks retry order,
  missing and failed calls, no-words deletions and scorer/triage agreement.
  Run `uv run pytest -q` in research/asr-benchmark. Ten tests passed.
- **Highest priority before another rollout.** A temporary one-row replay
  changed the audio path, duration, prompt and keyterms. The runner returned
  one cached result and zero pending. The CLI keys paths by slice and model,
  and runner.py checks successful IDs only. Separately, dataset.py skips
  existing clip filenames even when changing window parameters. W3 raw and
  Demucs intentionally share IDs and durations, so duration checks alone
  cannot protect this comparison. No saved prediction had an unknown ID or
  duration mismatch. Historical settings cannot be reconstructed from those
  fields.
- For now use distinct slice directories for different audio and preserve
  each prediction file under a distinct name before changing settings.
  Recommended follow-up is a local mismatch check on export inputs and on
  audio plus effective request settings before resume. Keep old JSONL
  readable. Test that identical inputs resume and changed inputs cannot
  silently reuse output. No paid rerun is warranted by this audit.

## Phase 2 results

See the [linguistic review](asr-benchmark-linguistic-review.md) for listening findings, scorer comparisons and review priorities.
