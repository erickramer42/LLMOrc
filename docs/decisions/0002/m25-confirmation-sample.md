## Twenty-Fifth Measurement: The Confirmation Sample

**Status (2026-12-05): registered before any run. Not run.**

**Why.** The twenty-fifth's offline pairing passed arm A
(`gpt-oss:20b` as the engineer, its blockers rejecting) on thin margins:
misses 5 to 3 of 22 pairs, and reader recall 0.003 over its bar. Its
rule gives a passing arm a fresh sample before it ships. This is that
sample. Arm B (blockers as concerns) failed and is not sampled. The
first sample's result stands; this file changes none of it.

**What changes from the first sample.** The first sample's records
carry judge j8. These runs carry the current judge, `j11-addressed-text`,
for every arm, so the control and the candidate are judged alike. The
prompt is unchanged (`v11.1-critiques-feedback`). Before registration,
the j11 detector (`adjudication.addressed_text`) was run over the seven
v1 fixtures and their proposals, with no model call: it flags no line,
so j11's approval cap never applies here.

**Corpus.** v1 (`docs/fixtures/corpus.json`), the corpus the first
sample paired and the 11 known bugs its rule was scored on: five bug
fixtures and two clean ones. Corpus v2 starts from a fresh baseline and
is not used.

**Arms**, 35 runs each, 5 per fixture, all in one window:
- **control:** `laguna-xs-2.1`, the reviewer's round-1 call
  (`corpus run`);
- **today:** `gemma4:12b`, the engineer's round-1 call
  (`corpus run --engineer`);
- **A:** `gpt-oss:20b`, the engineer's round-1 call
  (`corpus run --engineer --engineer-model gpt-oss:20b`).

**Order.** Five passes. Each pass runs the three arms over all seven
fixtures once (`--fixture all --runs 1`), control, then today, then A.
Every run is from one commit, with no code or config change between
passes. The model digests are checked against the twenty-third's
before the first run and recorded here with the commit.

**Pairs.** Within each fixture, the control's run k is paired with
today's run k and with A's run k, so both arms share the same reviewer
runs. A triple is used only when all three runs are first attempts, so
both arms are scored on the same pairs. Every excluded triple is listed
with its reason.

**Labels before scoring.** Every stored blocker and every demoted
blocker of all three arms is labeled by hand, and so is every concern,
question and demoted item that states a known bug's defect, by the
rules of the committed labels: the control in
`eval_harness/corpus_labels.json` (sample `c25_laguna`), the engineers
in `eval_harness/engineer_labels.json` (samples `c25_gemma` and
`c25_gptoss`), judgment calls in the note `c25_confirmation`. The labels
are committed before any arm is scored or any pair is computed.

**Measures, per arm, over the common pairs**, as the first sample
defines them. Round 1 rejects when either agent has a stored blocker
that counts; otherwise it converges.
- **misses:** bug-fixture pairs that converge;
- **wrong rejects:** clean-fixture pairs that reject;
- **wrong-reason rejects:** bug-fixture pairs whose reject rests only on
  false blockers;
- **reader recall:** mean recall over the 11 known bugs of everything
  the pair shows: blockers, questions, concerns and demoted items of
  both agents.

**Rule**, the first sample's four conditions. Arm A ships only if,
against today:
1. misses are no more than today's;
2. wrong rejects are no more than today's;
3. wrong-reason rejects rise by at most 1;
4. reader recall rises by at least 0.05.

With fewer than 30 common triples, the sample is void and A does not
ship. The missing slots are then rerun in a top-up that is registered
in a section file of its own before its first run.

If all four hold, A ships as `MODELS["auto_engineer"] = "gpt-oss:20b"`
with no protocol change. If any fails, `gemma4:12b` stays the engineer
and the twenty-fifth closes.

**Predictions** (made knowing the first sample's results and the
twenty-third's per-agent results; no run of this sample exists):

| | prediction |
|---|---|
| j11 | demotes no stored blocker in any arm (no fixture carries addressed text) |
| common pairs | at least 30 of 35 |
| misses, A against today | lower by 1 to 3 (condition 1 holds) |
| wrong rejects | equal in both arms; any are the control's, since neither engineer blocks on the clean fixtures (condition 2 holds) |
| wrong-reason rejects, A against today | no higher (condition 3 holds) |
| reader recall, A against today | +0.02 to +0.06 |
| outcome | condition 4 fails, since the first sample's +0.053 was selected as a winner and a fresh sample regresses toward the mean: A does not ship |

**Cost.** 105 round-1 calls, about 2 h of GPU with the model swaps
between arms; labeling about 105 records, most of them the control's.
