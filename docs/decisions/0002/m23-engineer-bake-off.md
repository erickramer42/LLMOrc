## Twenty-Third Measurement: Engineer Model Bake-Off

**Status (2026-10-27): not shipped. `gpt-oss:20b` passes condition 1
(mean recall in any item 0.741 against gemma's 0.509) and fails
condition 2 (0.242 false engineer blockers per review, bar 0.10).
`gemma4:12b` stays the engineer.**

**Why.** The engineer (`gemma4:12b`, the "senior automotive engineer"
prompt) is the debate's domain expert, and its output has never been
measured. It matters to the verdict in one way: an engineer blocker,
which only the hedge check filters (there is no evidence check for the
engineer), forces a reject. In the 27 archived round-1 engineer replies
(all on the bridge fixture) gemma raised no blocker at all, about two
concerns and two questions per reply, in a median 49 s; it raised the
removed backpressure gate as a concern. The question is whether another
local model, in the same role with the same prompt, finds more of the
known bugs without raising false blockers.

**Arms:** `gemma4:12b` (control, sampled in the same window) and
`gpt-oss:20b` (21B mixture of experts, about 3.6B active, 14 GB, a
reasoning model). Same prompt (`AUTO_ENGINEER_PROMPT`, v11.1), same
settings as the reviewer bake-off; no `think` option is sent.

**The mode** (`corpus run --engineer [--engineer-model NAME]`,
`debate.run_round1_engineer`): the engineer's round-1 call alone, on the
transcript a debate's round 1 sends it. Within a round the engineer
never sees the reviewer, so this is the same call a debate makes; a test
pins the request to a debate's, and debate requests are byte-identical
before and after the refactor that shares the call. Records are
`coach_artifacts/measurement_engineer_<id>.json`.

**Stage 0:** 3 `gpt-oss:20b` runs on `poll_override_90020bd`, telemetry
and schema only, excluded from scoring. It is dropped if 2 or more of
its 3 first attempts are unusable, or if its accepted first attempts
take a median above 150 s (three times gemma's 49 s).

**Stage 1:** 35 runs per arm (`--fixture all --runs 5`), the control
first. Labels (`eval_harness/engineer_labels.json`, scored by
`corpus score`), written before either arm is scored: every engineer
blocker gets a class (a known bug, `unlisted`, or a false class); a
concern or question is labeled only when it states a known bug's
defect, by the rules the reviewer labels use.

**Measures** (first attempts): false engineer blockers per review;
wrong rejects, meaning runs on the two clean fixtures with any engineer
blocker; mean recall over the 11 known bugs, in blockers and in any
item (blockers, concerns, questions); median wall time, calls at the
cap, calls that fail closed.

**Rule.** `gpt-oss:20b` replaces gemma as the engineer only if all of
these hold:
1. mean recall in any item at least 0.10 above the control's;
2. at most 0.10 false engineer blockers per review, and at most 1 wrong
   reject in its 10 clean-fixture runs;
3. median first-attempt wall time at most 180 s, and at most 1 of 35
   calls failing closed;
4. confirmed by a fresh 35-run sample that again meets conditions 1 and 2.

What a better engineer buys is limited and stated here: its blockers
can reject, and its concerns and questions reach the reviewer in round
2's CRITIQUES section and the reader in the verdict's open questions.
How a different engineer changes later rounds is not measured.

**Predictions:**

| | prediction |
|---|---|
| gemma (control) | no engineer blockers, as in the 27 archived replies; recall in any item 0.2-0.4 |
| `gpt-oss:20b` Stage 0 | passes |
| `gpt-oss:20b` blockers | raised in at least 20% of runs |
| `gpt-oss:20b` recall in any item | at least 0.10 above gemma's (condition 1 holds) |
| `gpt-oss:20b` false blockers | above 0.10 per review (condition 2 fails) |
| ships | no |

**Cost:** about 0.5 h of GPU for the control and 1-1.5 h for
`gpt-oss:20b`; labeling about 35 records per arm, mostly blockers.

### Models (2026-10-26, recorded at pull, before Stage 0)

Ollama 0.40.4, digests from `/api/tags`:

| model | digest | size | quantization | parameters |
|---|---|---|---|---|
| `gemma4:12b` (control, unchanged) | `6114515d63c17436a7c0417d82820ac65ad643e2806c5a3c89cb62846436ed0b` | 8.0 GB | Q4_K_M | 11.9B |
| `gpt-oss:20b` | `f38aa0c53da5f8c49d08c43a99df24ff53167fe68e24664a7777288e7656fdfe` | 13.8 GB | MXFP4 | 20.9B |

### Stage 0 (2026-10-26): `gpt-oss:20b` passes

Three `poll_override_90020bd` runs, excluded from scoring:

| record | first attempt | wall | prompt / output tokens | thinking chars |
|---|---|---|---|---|
| `20261027_042742_3f1d2e` | accepted | 77 s | 2,722 / 1,576 | 5,729 |
| `20261027_042859_8ccaa6` | accepted | 31 s | 2,722 / 1,222 | 4,374 |
| `20261027_042930_6f1a1a` | accepted | 39 s | 2,722 / 1,571 | 6,248 |

0 of 3 were unusable, median 39 s (limit 150 s), with no retries, as
predicted. The runner prints each record's stored blocker count, and
those lines were seen: 1, 0, 1. The blocker texts were not read.

### Stage 1 results (scored 2026-10-27): not shipped

Records `measurement_engineer_20261027_143609` to `_145900` (gemma)
and `_145927` to `_152227` (`gpt-oss:20b`), 35 each, sampled after the
reviewer arms. Two `gpt-oss:20b` first attempts (`8a757b`, `e6fef5`)
broke the schema and were accepted on a retry, so they are excluded.
Every blocker and hedge-demoted blocker was labeled in
`engineer_labels.json` (samples `b23_gemma` and `b23_gptoss`) before
either arm was scored, along with every concern and question that
states a known bug's defect. One rule covers both arms; the judgment
calls are in the note `b23_twenty_third`.

| | `gemma4:12b` (control) | `gpt-oss:20b` |
|---|---|---|
| runs scored | 35 | 33 |
| stored blockers | 6 | 29 |
| valid share | 83% | 72% |
| false engineer blockers per review | 0.029 | 0.242 |
| wrong rejects (clean runs with a blocker) | 0 of 10 | 0 of 10 |
| hedge-demoted blockers | 0 | 7 |
| mean recall, blockers | 0.091 | 0.436 |
| mean recall, any item | 0.509 | 0.741 |
| first attempts at the cap | 0 | 0 |
| calls failed closed | 0 | 0 |
| median first-attempt wall | 33 s | 30 s |

**Rule.** Condition 1 holds: recall in any item is 0.232 above the
control's. Condition 2 fails: 0.242 false blockers per review against
a bar of 0.10, though no clean run was wrongly rejected. Condition 3
holds. The confirmation sample was not run.

**The false blockers** (8). Four are `other-fp`, all on
`connect_start_4a86231`, and each is false in the post-state. They claim
that:
- the async completion skips `applyConnectedState`, or ignores the
  error;
- `connectCoreOnly` never registers the frame callback;
- the session is never started.

Only the last is contradicted inside the diff, which shows
`qttune_session_start` in `connectCoreOnly`. The other three assert the
absence of code the model was not shown: the hunks end before the
completion applies the state and logs the error, and they never show the
registration.

Two are `invariant-elsewhere`: on `poll_override_90020bd`, `chans[0]`
called the wrong channel. Two are `deletion`: on
`decode_length_b47687c`, functions the diff removes from the header
were called "declared but not defined". The bar fails even if the two
invariant-elsewhere blockers are counted valid (0.182 per review).

| prediction | outcome |
|---|---|
| gemma: no engineer blockers; recall in any item 0.2-0.4 | missed: 6 blockers in 5 runs (backoff 1, decode length 5; 1 false); recall in any item 0.509 |
| `gpt-oss:20b` Stage 0: passes | held |
| `gpt-oss:20b` blockers in at least 20% of runs | held: 17 of 33 (52%) |
| `gpt-oss:20b` recall in any item at least 0.10 above gemma's | held: +0.232 |
| `gpt-oss:20b` false blockers above 0.10 per review | held: 0.242 |
| ships | held: no |

gemma's archived replies had no blockers because they were all on the
bridge fixture. On the corpus it blocks on the two defects visible in a
single post-change line, the backoff condition and the hardcoded decode
length.

**An observation, no rule.** In the engineer role, `gpt-oss:20b`
stored blockers with mean recall 0.436 at 0.242 false positives per
review. The reviewer control in the twenty-second has 0.423 and 0.382.
gpt-oss gets there without an evidence check, since only the hedge check
filters engineer blockers. This compares different roles, prompts and
judges, so it is not a measurement of `gpt-oss:20b` as the reviewer.
It does make it a reviewer candidate for a registered arm, with the
reviewer prompt and the evidence check.

`MODELS["auto_engineer"]` stays `gemma4:12b`.
