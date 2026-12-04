## Twenty-Fourth Measurement: `gpt-oss:20b` as the Reviewer

**Status (2026-10-27): registered before any sample; scored the same
day: fails condition 1, so laguna stays the reviewer.**

**Why.** In the twenty-third measurement, `gpt-oss:20b` worked as the
engineer, with no evidence check. Its stored blockers there had mean
recall 0.436 at 0.242 false positives per review. The reviewer control
in the twenty-second had 0.423 and 0.382. Those numbers come from
another role, prompt and judge, so they say nothing firm about it as a
reviewer. They make it the best untested candidate.

**Design.** The twenty-second's, with one candidate:
- **Arms:** `laguna-xs-2.1` (the concurrent control) and `gpt-oss:20b`
  (digest `f38aa0c53da5…`, as recorded in the twenty-third; `ollama
  list` shows the same ID on 2026-10-27). Prompt v11.1, judge j8,
  `NUM_CTX` 24576, `NUM_PREDICT` 12288, temperature 0.7 on first
  attempts and 0.05 on retries. No `think` option is sent.
- **Stage 0:** 3 bridge runs of the candidate (`round1 run --runs 3
  --reviewer-model gpt-oss:20b`), telemetry and schema only, excluded
  from scoring. The candidate is dropped if 2 or more first attempts are
  unusable (no schema-valid JSON, or at the cap), or if the median
  accepted first attempt takes over 276 s. A dropped candidate ends the
  measurement before Stage 1. Stage 1 then follows without a stop.
- **Stage 1:** `corpus run --fixture all --runs 5`, the control first,
  then the candidate (35 runs each). Every item of both arms is labeled
  in `corpus_labels.json` (samples `b24_laguna` and `b24_gptoss`) before
  either arm is scored, by the existing rules and notes, including
  `b22_twenty_second`. The labels are not blind.
- **Measures and rule:** the twenty-second's, unchanged. Conditions 1
  (better on the corpus), 2 (practical) and 3 (confirmed) are read
  against the concurrent control. Condition 3's golden suite now
  includes the 13 judge cases; they do not depend on the model, so the
  live fixtures are what can fail.

**Known bias.** The bug fixtures are reverse diffs of fix commits, and
their removed lines keep the fix's comments, which often describe the
bug (the manifest's `leak` note). That inflates every arm's recall
alike. It leaves the comparison between arms fair, but not the absolute
numbers.

**Predictions** (informed by the twenty-third's engineer data, which
I had seen):

| | prediction |
|---|---|
| Stage 0 | passes; median first attempt below the control's 92 s; no first attempt at the cap |
| false positives per review | at most 0.7 times the control's: claims of unseen or removed code fail the quote rule here, though they stood as engineer blockers |
| mean recall (stored) | within 0.05 of the control's; its removal-caused bugs lose their quotes as laguna's do |
| condition 1 | holds, by the false-positive branch |
| first attempts at the cap, Stage 1 | at most 1 of 35 |
| ships at this stage | no decision: passing condition 1 leads to the confirmation sample, which needs a separate go |

**Cost:** about 1 h of GPU for the control and 0.5-1 h for the
candidate, plus Stage 0.

### Stage 0 (2026-10-27): passes

Three bridge runs, excluded from scoring:

| record | first attempt | wall | prompt / output tokens | thinking chars |
|---|---|---|---|---|
| `20261027_155605_eb66a7` | accepted | 130 s | 8,678 / 4,005 | 16,544 |
| `20261027_155816_9bcc9a` | accepted | 178 s | 8,678 / 5,509 | 21,858 |
| `20261027_160114_38df9d` | accepted | 177 s | 8,678 / 4,664 | 21,013 |

0 of 3 were unusable and none reached the cap. The median is 177 s
(limit 276 s), so Stage 1 started at 16:04 UTC without a stop. The
prediction "median below the control's 92 s" missed: as the reviewer,
`gpt-oss:20b` thinks for 4,000-5,500 tokens, where as the engineer it
used about 1,500. That bears on condition 2 (at most twice the
concurrent control's median), which is read on the corpus, where the
requests are smaller. Only the gate's telemetry lines were read. The
runner's blocker counts for these three records were not.

### Stage 1 results (scored 2026-10-27): fails condition 1

Records `measurement_round1_20261027_160411` to `_165405` (control) and
`_165537` to `_173442` (`gpt-oss:20b`), 35 each, sampled back to back.
No first attempt in either arm was retried, reached the cap or failed
closed. Every item was labeled in `corpus_labels.json` (samples
`b24_laguna` and `b24_gptoss`) before either arm was scored. The labels
are not blind; the judgment calls are in the note `b24_twenty_fourth`.
Scored with judge j8:

| | `laguna-xs-2.1` (control) | `gpt-oss:20b` |
|---|---|---|
| runs scored | 35 | 35 |
| stored blockers | 44 | 27 |
| valid share | 66% | 59% |
| false positives per review | 0.429 | 0.314 |
| false positives per clean review | 0.40 | 0.60 |
| mean recall, stored | 0.436 | 0.309 |
| mean recall, any item | 0.691 | 0.436 |
| runs with a stored blocker | 22 of 35 | 16 of 35 |
| valid items evidence-demoted | 20 | 10 |
| first attempts at the cap | 0 of 35 | 0 of 35 |
| calls failed closed | 0 | 0 |
| median first-attempt wall | 70 s | 60 s |
| median output tokens, first attempt | 3,316 | 2,554 |

The control matches the twenty-second's (0.423 recall, 0.382 false
positives per review) and the archived v11.1 sample (0.413, 0.409).
`replay --corpus` reproduces the control's stored split. It does not
reproduce one candidate item, `80e7de #3`: gpt-oss added a `quote2`
field, and the replay's parser reads it into the quote, so the replay
demotes a blocker the live judge kept. The table uses the live
judge's stored split; under the replay the candidate's recall would be
0.29, which changes nothing below.

**Rule.** Condition 1 fails on both branches. Recall is 0.127 below the
control's, where the first branch needs +0.10 and the second allows at
most -0.05. False positives are 0.73 times the control's, just over the
second branch's 0.7 (0.300). The recall shortfall alone fails the
condition. Condition 2 holds (60 s against a 140 s limit, none failed
closed). No confirmation sample was run.

**Reading.**
- **Quieter, and mostly by dropping valid blockers.** gpt-oss stored 27
  blockers to laguna's 44: valid ones fell from 29 to 16, false ones
  from 15 to 11. It lost
  `poll_ignored` and `poll_needs_filter_at_parse` (4 runs to 1),
  `start_before_gui_owns` (3 to 1) and `staging_clear_per_frame` (4 to
  1). It gained `payload_length_unclamped` (0 to 2 stored, 4 in any item),
  the one known bug the control never finds, and the trusted-count pair
  (1 to 3 stored).
- **Its false positives are concentrated.** 5 of its 11 come from one
  `ecu_support_7d297b4` run (`59d83b`): data races claimed on state only
  the GUI thread touches. The control's 15 are spread over 9 runs, mostly
  invariant-elsewhere on `poll_override_90020bd`.
- **The quote rule caught the class it raised as the engineer.** On
  `connect_start_4a86231` it raised 6 claims that the async connect never
  starts, stores or cleans up the session (the completion's
  `applyConnectedState` lies past the hunk's end). In the twenty-third,
  the same kind of claim stood as engineer blockers. Here the evidence
  check demoted all 6. The mechanism behind the false-positive prediction
  held. The recall half of that prediction did not: the candidate stores
  fewer valid claims in the first place.
- **The bridge was the slow case.** On the corpus its median output was
  2,554 tokens and its median call 60 s, faster than laguna's. Stage 0's
  177 s came from 4,000-5,500 tokens on the larger bridge request.

**Two models together (exploratory, not registered).** Pairing run *i*
of each arm within a fixture:
- **Union** of both models' stored blockers: recall 0.564, false
  positives 0.743 per review. That is +0.128 recall over the control,
  but +0.314 false positives, against the +0.05 that the first branch
  allows.
- **Corroboration** (keep a control blocker only when the paired
  candidate run stored a blocker in the same hunk): false positives
  0.114, recall 0.200.

Neither combination passes condition 1, and either one doubles the
calls. Hunk-level agreement is a coarse test. A finer one would match
claims, not hunks, and would be a measurement of its own.

| prediction | outcome |
|---|---|
| Stage 0: passes | held |
| Stage 0: median first attempt below the control's 92 s | missed: 177 s |
| Stage 0: no first attempt at the cap | held |
| false positives at most 0.7 times the control's | missed, narrowly: 0.73 times (0.314 against 0.429) |
| mean recall (stored) within 0.05 of the control's | missed: -0.127 |
| condition 1 holds, by the false-positive branch | missed: fails both branches |
| first attempts at the cap, Stage 1: at most 1 of 35 | held: 0 |
| ships at this stage: no decision | moot: condition 1 failed, no confirmation sample |

`MODELS["code_reviewer"]` stays `laguna-xs-2.1`; ADR-0001 is not
amended.
