# Anime ASR · Tranche 4 listening comparison

**Include low-CER disagreements in research reviews. Keep the production
scorer and triage defaults unchanged.** The simple expanded queue found
more misleading MAI subtitles than the current cutoff in this sample.
Using lexical adjustment to rank those candidates produced no additional
hits overall. This closes the [lexical experiment](asr-benchmark-lexical-experiment.md)
without a recommendation to promote a new primary metric.

## What four minutes bought

Each queue had 36 slots under a four-minute audio cap. A hit means at least
one of the three transcripts would teach a wrong word, name, or grammatical
construction, or lose meaningful dialogue. Count each clip once regardless
of length, repeated errors or number of models affected.

| Queue | Audio seconds | Hits | Hits per audio minute | Uncertain | MAI hits | Qwen hits | Cohere hits |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| Current ≥15% reading CER | 228.35 | 21 | 5.52 | 7 | 13 | 13 | 18 |
| Expanded, surface ranking | 238.81 | 23 | 5.78 | 1 | 18 | 20 | 20 |
| Expanded, adjusted ranking | 236.21 | 23 | 5.84 | 2 | 16 | 19 | 20 |

Under the same four-minute allocation, the hit rates per budgeted minute
are 5.25, 5.75 and 5.75. Actual playback time differs because clips end
at different points. No queue received extra slots for leftover seconds.
The small adjusted-rate advantage comes entirely from 2.6 seconds less
audio. The trial measures listening yield. It cannot establish personal
review speed including reading, replaying, looking up words and editing.

### What changed for a learner

- **Clip 27** had a maximum reading CER of 4.5%. All three hypotheses
  wrote 東京総会 where the reference had トウキョウ租界. The sentence
  concerns a destination. A learner could easily mine the word for a
  general meeting. Both expanded queues caught it.
- **Clip 43** had 8.9% maximum reading CER. Two models wrote 再選 for
  再戦, changing a rematch into re-election. MAI was correct. Keep
  per-model counts when evaluating a specific subtitle workflow.
- **Clip 55** had 14.1% maximum reading CER. All models wrote 要 for
  かなめ. Surface ranking selected it and lexical ranking missed it.
  The converse happened for **clip 45**, where two models wrote 疎開
  for 租界 and MAI got it right. All three readings matched the reference.
- **Clip 21** cleared the existing cutoff because 姫様 was absent from
  all predictions. The local clip ends before any such call is audible.
  Treating this as a model omission would send effort to the wrong place.

A phonetic match alone cannot determine intended kanji. The judgments use
spoken context and the reference spelling together. I accepted harmless
kana fallback, breath sounds and paraphrasing of repeated calls where no
meaning was lost. I marked unresolved song fragments, cut-off words and
unclear responses separately. The polarity and reply cues are rough
sampling heuristics. For example, じゃねぇ versus じゃね can look like
a grammatical change. A cue alone never counted as a hit.

## Design and uncertainty

Use the original val-smoke-15 clips and the three default smoke prediction
files. Of 1,143 manifest rows, 1,123 had usable results for all three
models, including no-words. Removing previous review material and the
initial full-run convenience sample left 798 eligible rows from five series.
Only these local smoke clips were available for this comparison. Full
validation audio was unavailable. The smoke set includes previously seen
episodes, and the compared rows had no overlap with prior recorded judgments.

Use the maximum reading CER across the three models as in the existing
triage filter. Within each series, match slots in duration bands under 5,
5 to under 10 and 10 to under 30 seconds. Skip bands without sufficient
controls. Shuffle eligible high-error rows with seed 425. Reserve the same
18 high-error rows for all queues and draw 18 more for the control. This
tests the current eligibility rule with matched sampling, rather than taking
the first 36 rows in series order.

For the other 18 slots sample below the cutoff. Prefer suspected polarity
or missing reply differences, then prioritize conflicting kanji in the
first slot per band. Rank remaining ties by maximum surface CER across
models or the frozen UniDic-adjusted equivalent. All other rules are
identical. Both expansions selected seven clips flagged for a possible
polarity or reply issue. Inspect the code for the exact substring rules.

I listened to the 59 unique clips once in mixed batches (385.53 seconds
of source audio), with the reference visible, model order shuffled per
clip and queue membership concealed during labeling. The same judgment
applies wherever a clip appears. This avoids repeat exposure but the
three totals are correlated. This was a single AI listening review.

- The common 18 slots yielded 11 hits. The remaining 18 yielded 10, 12
  and 12. Only five slots changed between the expanded queues. Each set
  of five contributed three hits. That is too little separation to
  establish a reliable reranking advantage.
- Uncertain clips count as zero confirmed hits. If every uncertain clip
  were misleading, totals would be 28, 24 and 25. The control could win.
  The practical reason to broaden research sampling is coverage of
  demonstrable low-CER errors. A throughput gain remains uncertain.
- The original model order survived lexical rescoring in tranche 3.
  This targeted review cannot estimate general model quality or establish
  that the adjusted score predicts learner preferences better.

## Reproduction

From research/asr-benchmark run `uv run --no-sync python experiments/validate_queue.py`.
It rebuilds the selections from saved predictions, checks every blind ID
against the chosen segment and tallies the frozen judgments. The generated
exclusion list lives in experiments/listening_exclusions.txt. In
experiments/listening_judgments.jsonl, digits identify affected positions
in the shuffled transcript list, a dash denotes no confirmed issue and a
question mark denotes uncertainty. Recover model positions by shuffling
DEFAULT_MODELS with Python Random(546 + blind ID). The original WAVs under
output/slices/val-smoke-15 are needed for listening. No paid calls were made.
