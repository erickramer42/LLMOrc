## Forty-Fourth Measurement: Opus on Corpus v2

**Status (2026-12-10): run; the result is in [m44-result.md](m44-result.md).**

**Why.** The [forty-first](m41-corpus-v2-baseline.md) measured the local
reviewer on corpus v2: at its first stage 12 of 38 stored blockers
valid (32%) and mean recall 0.164 per known bug. "As well as a hosted
model" has no number on v2 yet. This measurement gives the corpus a
hosted-model target, per bug class, for the checklist-question reads
that follow, and shows which classes are hard for any model.

### Design

- **Same request, other model.** Each fixture's round-1 reviewer
  request is the one the forty-first sent (prompt
  `v11.1-critiques-feedback`, the fixture's own index, the same
  proposal and diff), built by the same code path
  (`debate.run_round1_review` with the fixture's index). The only
  change is the model: `claude-opus-5-5`, through the headless CLI with
  tools off, one turn, no session, no settings sources. The harness
  reaches it through its OpenAI-compatible provider, pointed at a local
  shim that runs the CLI, so the system prompt, the user message, the
  JSON parse, the evidence and hedge checks and judge
  `j11-addressed-text` are the harness's own, and a stored blocker means
  what it meant in the forty-first.
- **Fence strip (added 2026-12-10, before any scored call).** Ollama's
  JSON mode returns bare JSON; the CLI has no such mode, and Opus's
  first reply to a trial call (not scored, not kept) wrapped the JSON in
  a code fence, which the harness rejects as invalid JSON. The shim
  removes one wrapping fence from a reply and changes nothing else, so
  a first attempt is judged on its content as the local model's is. The
  shim's log marks each reply it stripped.
- **Bytes match before the first call.** Per fixture, the record's
  `prompt_fingerprint`, its first attempt's `prompt_chars` and its pack
  `sha256` must equal the forty-first's (35 of 35 records per fixture
  agree among themselves). A fixture that differs is not run.
- **Sample.** 9 fixtures (seven with bugs, two clean) by 3 runs, 27
  first attempts. A retry the harness makes is a further call, kept in
  the shim's log and excluded from scoring, as in the forty-first. Every
  call is checked: `num_turns` 1, `is_error` false, Opus the only key of
  `modelUsage`. A call that fails a check is re-run and listed.
- **Labels before scores.** Each stored and demoted item is labeled
  `valid` or `false`, with its class, against the code the commit
  leaves, by the forty-first's rules, in
  `eval_harness/corpus_v2_opus_labels.json`, before `corpus score` runs.
  A known bug counts as found when a stored blocker's claim describes
  it; a symbol match alone is a pointer, read before it counts. The
  labeler is an Opus-family model, the model under test's family: a bias
  the result carries, and the labels list the hand-readable reasons.
- **Compared with.** The forty-first's first stage (5 runs per fixture,
  43 first attempts, labeled in `eval_harness/corpus_v2_labels.json`),
  per class. Stage 1 has more runs per fixture than this sample, so a
  class's recall is read as found runs of total runs, not as a bare
  fraction.

### Predictions (recorded 2026-12-10, before any call)

| Metric | Prediction |
|---|---|
| Valid share of stored blockers, pooled | 65 to 90% |
| Mean recall per known bug | 0.40 to 0.70 |
| `decode_length_8` found | 0.8 to 1.0 of runs |
| `start_before_gui_owns` and `frame_count_race` found | 0.5 to 1.0 each |
| `poll_needs_filter_at_parse` found (its cause is outside the diff) | 0 to 0.2 |
| Stored blockers per run, clean fixtures | 0 to 0.7 |

**What it decides.** Nothing ships. Its per-class recall is the target
the checklist-question reads are measured against, and the classes Opus
also misses are the ones no reader of this diff size is expected to
find without a deterministic check.
