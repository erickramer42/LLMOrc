## Forty-First Measurement: The Corpus v2 Baseline

**Status (2026-12-06): registered, not run.**

**Why.** The corpus headline (64% of stored blockers valid, mean recall
0.41 per known bug, the fourteenth and fifteenth) comes from v1, whose
reverse diffs carry the fix's own comments, and those often name the
bug. [Corpus v2](corpus-v2.md) is forward diffs of the commits that
brought each bug in, with nothing of the fix. Every measurement on v2
starts from a fresh baseline, and this is it.

### Design

- Round-1 reviewer samples on all nine v2 fixtures (seven with bugs, two
  clean), through `python -m eval_harness.corpus --manifest
  docs/fixtures/corpus_v2.json run --fixture all --runs N`, from `dev`
  at `f0847ef` or later, so each record names its manifest. Records
  without the stamp (the thirty-eighth's pilot among them) are not part
  of it.
- Three stages in order: 5 runs per fixture, then 10, then 20: 35 per
  fixture, 315 calls. Each stage is labeled and reported at its
  cumulative size (5, 15, 35).
- Prompt `v11.1-critiques-feedback`, judge `j11-addressed-text`,
  reviewer `laguna-xs-2.1`, `NUM_CTX` 24576. First attempts only;
  retries are excluded as before.
- **Labels before scores.** Each stored blocker is labeled `valid` (a
  known bug, or a real defect at the commit) or `false`, with its class,
  against the code the commit leaves, in
  `eval_harness/corpus_v2_labels.json`, before `corpus score` runs on
  that stage. A known bug counts as found when a stored blocker's claim
  describes it; a symbol match alone is a pointer, read before it
  counts.

### Predictions (recorded 2026-12-06, before any sample)

v1's numbers are an upper bound (the leak). The thirty-eighth's pilot on
two v2 bugs caught `decode_length_8` in 4 of 5 runs and
`backoff_overshoot` in 0 of 5.

| Metric | Prediction |
|---|---|
| Stored blockers per run, bug fixtures | 1.0 to 2.5 |
| Stored blockers per run, clean fixtures | 0.3 to 1.5 |
| Valid share of stored blockers, pooled | 40 to 65% |
| Mean recall per known bug | 0.20 to 0.40 |
| `decode_length_8` found | 0.6 to 1.0 of runs |
| `backoff_overshoot` found | 0 to 0.3 |
| `start_before_gui_owns` and `frame_count_race` (thread safety) found | 0.4 to 0.9 each |
| `poll_needs_filter_at_parse` found (its cause is outside the diff) | 0 to 0.1 |
| First attempts that run away | under 5% |
| Pooled valid share and mean recall at 5 per fixture | within 10 points and 0.10 of the values at 35 |

**What it decides.** Nothing ships from a baseline. It sets the v2
numbers every later corpus measurement is scored against, and the
corpus headline in the README, STATUS and results.md becomes v2's, with
v1's kept beside it and named as leaked. The stages decide sample size:
a later corpus measurement uses the smallest stage whose pooled valid
share and mean recall fall within 10 points and 0.10 of the 35-run
values.
