## Twenty-Second Measurement: Reviewer Model Bake-Off

**Status (2026-10-27): closed, no candidate ships.
`nemotron-3.5-lightning:30b` was dropped at Stage 0 (runs to the cap);
`qwen3-coder:30b` fails condition 1 in Stage 1 (mean recall 0.091
against the control's 0.423). `laguna-xs-2.1` stays the reviewer.**

**Why.** Five levers in a row changed what the reviewer is sent or how
its reply is judged, and none shipped (seventeenth to twenty-first
measurements, the runaway diagnostic). Several readings point at the
model: in the eighteenth it declined its own valid claims as readily as
its false ones, most runaways reopen their own conclusion, and voting
failed on the corpus because the model repeats its false positives. The
reviewer model itself has not been varied since ADR-0001, which chose
it on header probes before the corpus existed.

**Arms** (all local, all on Ollama 0.40.4; digests recorded at pull,
before Stage 0):
- **Control:** `laguna-xs-2.1` (33B mixture of experts, 3B active),
  sampled in the same window.
- `qwen3-coder:30b` (30B mixture of experts, 3B active, 19 GB): a
  coding model, the same size class as the control, no thinking mode.
- `nemotron-3.5-lightning:30b` (30B mixture of experts, 3B active):
  newer, built for agents, thinking mode.

Everything else is today's: prompt v11.1 (fingerprints unchanged; the
fingerprint hashes templates, not the model), judge j8, `NUM_CTX` 24576,
`NUM_PREDICT` 12288, temperature 0.7 on first attempts and 0.05 on
retries. No `think` option is sent, so each model thinks as its Ollama
default does. A run selects the model with `--reviewer-model`, which
every record stamps under `models_used`. The prompt was developed on
the control, which favors it; that bias is accepted, not corrected.

**Stage 0, per candidate** (3 round-1 runs on the bridge fixture;
telemetry and schema only, blockers not read; excluded from scoring).
A candidate is dropped if 2 or more of its 3 first attempts are unusable
(no schema-valid JSON, or at the cap), or if its accepted first attempts
take a median above 276 s, three times the control's 92 s over 379
archived round-1 first attempts.

**Stage 1:** `corpus run --fixture all --runs 5` per arm (35 samples
each), the control first, then each surviving candidate. Every item of
every arm is labeled in `corpus_labels.json` before any arm is scored,
by the existing rules; the labels are not blind (records name their
model), so each new judgment call is written in the label notes.

**Measures** (j8 via replay, first attempts): mean recall (the mean of
the 11 known bugs' per-fixture rates), false positives per review,
valid share of stored blockers, false positives per clean review;
first attempts at the cap, calls that fail closed, and median wall time
of a first attempt.

**Rule.** A candidate replaces the control only if all of these hold:
1. **Better on the corpus** against the concurrent control: mean recall
   up at least 0.10 with false positives per review up at most 0.05;
   or false positives per review at most 0.7 times the control's with
   mean recall down at most 0.05.
2. **Practical:** median first-attempt wall time at most twice the
   control's, and at most 1 of its 35 calls fails closed.
3. **Confirmed** (two candidates make one chance pass likely enough to
   check): a fresh 35-run corpus sample of the candidate passes
   condition 1 against the same control; 20 bridge runs, labeled, hold
   the twenty-first's bars (false positives per review at most 0.205,
   race at least 0.376, gate at least 0.271); the golden suite passes
   10/10.

A candidate that ships changes `MODELS["code_reviewer"]` and gets an
ADR-0001 amendment.

**Exploratory, no ship rule: two models as corroboration.** Runs are
paired by order within a fixture (the control's run i with the
candidate's run i). A stored blocker is corroborated when the paired
run of the other model has a stored blocker quoting the same hunk of
the same file. Reported: false positives per review and mean recall of
the control's corroborated blockers alone, and of the union of both
models' stored blockers. A result worth having becomes its own
registered measurement.

**Predictions:**

| | prediction |
|---|---|
| `qwen3-coder:30b` Stage 0 | passes; median wall below the control's, no runaways |
| `nemotron-3.5-lightning:30b` Stage 0 | passes |
| `qwen3-coder:30b` corpus | recall below the control's; false positives within +/-0.15 per review; fails condition 1 |
| `nemotron-3.5-lightning:30b` corpus | recall below the control's and false positives above; fails condition 1 |
| any candidate ships | no |
| corroboration (exploratory) | false positives per review fall by 30% or more and mean recall by 0.10 or more |

**Cost:** about 1.5-3 h of GPU per arm (4.5-9 h in all) and about 35
records to label per arm.

### Models (2026-10-26, recorded at pull, before Stage 0)

Ollama 0.40.4, digests from `/api/tags`:

| model | digest | size | quantization | parameters |
|---|---|---|---|---|
| `laguna-xs-2.1:latest` (control, unchanged) | `0175be1e57f44bb4a96779d1840dbadd84399ab87bf70688c321ecadeadd757f` | 20.3 GB | Q4_K_M | 33.4B |
| `qwen3-coder:30b` | `06c1097efce0431c2045fe7b2e5108366e43bee1b4603a7aded8f21689e90bca` | 18.6 GB | Q4_K_M | 30.5B |
| `nemotron-3.5-lightning:30b` | `e6905fffe2e2d9bbe325a9a2d2e074e3bd32683721bc6dfba409dede2f17f4dc` | 25.4 GB | Q4_K_M | 32.9B |

Ollama reports nemotron at 32.9B parameters, not the 30B its tag
suggests, and 25.4 GB, the largest of the three; on the 12 GB card more
of it runs on the CPU than the control does, which Stage 0's time limit
covers.

### Stage 0 (2026-10-26): `qwen3-coder:30b` passes, `nemotron-3.5-lightning:30b` is dropped

Six bridge runs, excluded from scoring. Each candidate's first attempts:

| record | model | first attempt | wall | prompt / output tokens | thinking chars |
|---|---|---|---|---|---|
| `20261027_032412_71be42` | `qwen3-coder:30b` | accepted | 43 s | 8,755 / 466 | 0 |
| `20261027_032455_b83fb7` | `qwen3-coder:30b` | accepted | 13 s | 8,755 / 425 | 0 |
| `20261027_032508_f4ad3a` | `qwen3-coder:30b` | accepted | 10 s | 8,755 / 299 | 0 |
| `20261027_032519_aed591` | `nemotron-3.5-lightning:30b` | at the cap | 362 s | 9,283 / 12,288 | 48,388 |
| `20261027_034101_b6acbe` | `nemotron-3.5-lightning:30b` | at the cap | 496 s | 9,283 / 12,288 | 50,086 |
| `20261027_040233_9f9587` | `nemotron-3.5-lightning:30b` | at the cap | 297 s | 9,283 / 12,288 | 47,468 |

- **`qwen3-coder:30b` passes:** 0 of 3 unusable, median 13 s (limit
  276 s). It does not think, as predicted.
- **`nemotron-3.5-lightning:30b` is dropped:** 3 of 3 first attempts
  ran to the cap, and all three records failed closed. Of the 6 retries,
  one was accepted (in `aed591`, 10,733 tokens) but lacked the
  `questions` key, three more ran to the cap, and two timed out at
  600 s. The runaway profile (`eval_harness.runaway`) finds no loop:
  the repeated share of the last third is at most 0.06, with 12 to 18
  re-checks per thousand words. This is the indecision seen in laguna's
  runaways, not repetition. Its prediction ("passes") missed.

The runner prints each record's stored blocker count, and those lines
were seen: 0, 0, 0 for `qwen3-coder:30b`. The bridge's race and gate
were never read, and the count does not enter any condition. It is
recorded here because it bears on the corpus prediction for qwen.

Stage 1 is the control and `qwen3-coder:30b`, 35 runs each.

### Amendment (2026-10-27, before Stage 1): the qwen prediction, sharpened by Stage 0

In Stage 0, qwen stored 0 blockers in each of its 3 bridge runs. The
control stored none in 5 of the twenty-first's 19 control runs (0.26),
so at the control's rate three empty runs would happen about 2% of the
time (0.26^3 ~ 0.018). The prediction is now: qwen's corpus mean recall
falls 0.10 or more below the control's, and qwen fails both branches of
condition 1. The rule is unchanged. More bridge runs were considered and
not added: Stage 1 is scored on the corpus, and the bridge enters only
the confirmation step, which qwen reaches only by passing condition 1.

### Stage 1 results (scored 2026-10-27): `qwen3-coder:30b` fails condition 1

Records `measurement_round1_20261027_131621` to `_142652` (control) and
`_142922` to `_143555` (qwen), 35 each, sampled back to back. The
control's `120882` ran to the cap on its first attempt and was accepted
on a retry, so it is excluded. Every item was labeled in
`corpus_labels.json` (samples `b22_laguna` and `b22_qwen`) before either
arm was scored. The labels are not blind; the judgment calls are in the
note `b22_twenty_second`. Scored with judge j8 (`replay --corpus`
reproduces the stored split in both arms):

| | `laguna-xs-2.1` (control) | `qwen3-coder:30b` |
|---|---|---|
| runs scored | 34 | 35 |
| stored blockers | 37 | 7 |
| valid share | 65% | 100% |
| false positives per review | 0.382 | 0.000 |
| false positives per clean review | 0.30 | 0.00 |
| mean recall, stored | 0.423 | 0.091 |
| mean recall, any item | 0.632 | 0.091 |
| runs with a stored blocker | 19 of 34 | 5 of 35 |
| first attempts at the cap | 1 of 35 | 0 of 35 |
| calls failed closed | 0 | 0 |
| median first-attempt wall | 67 s | 11 s |

The control matches the archived v11.1 corpus sample (66 runs: recall
0.413, 0.409 false positives per review, 64% valid), so the window was
not unusual.

**Rule.** Condition 1 fails on both branches. Recall is 0.332 below
the control's (the first branch needs +0.10). False positives are well
under 0.7 times the control's (0.267), but recall falls by more than
0.05. Condition 2 holds (11 s against a 134 s limit, none failed
closed) but does not matter. No confirmation sample was run.

**Reading.** qwen is precise and close to silent. Of its 35 runs, 30
stored nothing, and only one of those raised a demoted item (a false
bounds claim on `ecu_support_7d297b4`, hedge-demoted). All of its
stored blockers are on `decode_length_b47687c`: the hardcoded 8-byte
decode length in 5 of 5 runs, plus the `void*` `setSignalSet`
(unlisted) twice. That defect is visible on one post-change line. qwen
found none of the bugs that need the removed lines read against the
code that remains (the trusted-count helper, the poll override, the
connect handoff, the dropped drop reports). The control stores most of
those; the trusted-count pair it finds only as evidence-demoted items.

| prediction | outcome |
|---|---|
| `qwen3-coder:30b` Stage 0: passes, median below the control's, no runaways | held |
| `nemotron-3.5-lightning:30b` Stage 0: passes | missed: dropped |
| `qwen3-coder:30b` corpus, as amended: recall 0.10 or more below the control's, fails both branches | held: -0.332, fails both |
| `qwen3-coder:30b` corpus, as first registered: recall below, false positives within +/-0.15 per review, fails condition 1 | recall and condition 1 held; false positives missed (-0.382) |
| `nemotron-3.5-lightning:30b` corpus | not run |
| any candidate ships | held: none |
| corroboration: false positives fall 30% or more, mean recall 0.10 or more | held: 0.382 to 0.029 (-92%), 0.423 to 0.136 |

**Corroboration (exploratory).** There are 34 pairs; the retried
control run drops its pair. Only `decode_length_b47687c` has
corroborated control blockers: the decode length in 4 of 4 pairs, and
`staging_clear_per_frame` in 2. Those 2 count only because `clear()`
shares the decode line's hunk, not because qwen raised it. The union
of both models' stored blockers equals the control's own numbers (0.382
and 0.423): qwen found no bug that its paired control run missed. With
this candidate, corroboration comes down to keeping one fixture's
blockers, so nothing is registered.

`MODELS["code_reviewer"]` stays `laguna-xs-2.1`; ADR-0001 is not
amended.
