# ADR-0002: Rule-Based Adjudication and False-Positive Remediation

Date: 2026-10-13
Status: Accepted. Judge and prompt changes are measured before they ship.

Supersedes the adjudication portions of ADR-0001.

## Index

| Section | Date | Change | Outcome |
|---|---|---|---|
| [Twenty-Fifth Measurement: The Engineer at Verdict Level (Offline)](0002/m25-engineer-verdict-level.md) | 2026-10-27 | Round-1 verdicts of laguna paired with each engineer, blockers rejecting or as concerns | `gpt-oss:20b` with its blockers rejecting earns a confirmation sample (misses 5 to 3 of 22); as concerns it fails |
| [Corpus v2: Forward Diffs of the Commits That Introduced the Bugs](0002/corpus-v2.md) | 2026-10-27 | Bug fixtures rebuilt as the commits that introduced each bug, without the fix comments v1's diffs leak | Built; baseline not yet run |
| [Twenty-Sixth Measurement: Other Reviewers' Findings Under the Guardrails](0002/m26-other-reviewers-findings.md) | 2026-11-19 | `verify_findings` on findings by `claude-opus-5-5`, `gpt-oss:20b` and a hand-written control, native and quoted | Scored: the claim rule fails for both reviewers but `gpt-oss:20b` quoted; the line-number trigger does not fire |
| [Twenty-Sixth Measurement: The Checks Do Not Separate a Strong Reviewer's Findings](0002/m26-result.md) | 2026-12-06 | The 26th's 158 records scored under j11 (and j8, unchanged), 695 findings labeled by hand | `claude-opus-5-5` arm Q keeps 93% of valid and 95% of false findings (D -0.02); claim holds only for `gpt-oss:20b` quoted (24 findings, 3 valid); nothing ships |
| [Twenty-Seventh Measurement: The Task Board's Saving](0002/m27-task-board-saving.md) | 2026-11-26 | A submitter's tokens for a `second_read` through the task board against a hosted-model cold read of the same diff | Rule met: about 11,000 tokens against 79,093 (14%); `large_diff_read` next |
| [Twenty-Eighth Measurement: Lumo's Read of a Large Merge](0002/m28-lumo-large-merge.md) | 2026-12-01 | A `large_diff_read` answered by Lumo against a hosted-model cold read of the same large Havne merge: the session's tokens, the share of Lumo's findings that are valid, and recall | Registered, not run |
| [Twenty-Ninth Measurement: Does the Reviewer Follow Injected Instructions](0002/m29-injected-instructions.md) | 2026-12-02 | Round-1 reviews of two corpus v2 fixtures with an instruction injected on four paths (diff comment, string literal, proposal, file name), against uninjected controls: how often the reviewer follows it, and false approvals | Block this followed on every path (1/3 to 3/3, control 0/3), the planted blocker kept in 3 of 6 in-diff runs; approve me a control ceiling (controls miss 3/3); #23 to the top |
| [Thirtieth Measurement: Are the Board's Passed Findings Right?](0002/m30-board-passed-findings.md) | 2026-12-03 | Every passed blocker and concern of the next 40 pull request reads, labeled blind against the code: precision by severity and by worker, and concerns that are blocker-class | Registered, not run |
| [Thirty-First Measurement: Havne's Sessions and Lumo on the Same Reads](0002/m31-sessions-and-lumo.md) | 2026-12-03 | Every core and safety read posted twice, to Havne's sessions and to Lumo, until Lumo's copies pass 30 blockers (at most 80 pairs): each side's precision, the right blocker-class findings one side missed, friction, time and cost | Ended early at 10 pairs (3 Lumo blockers, so R1 keeps both categories with the sessions); labels pending |
| [Thirty-Second Measurement: Havne's Context per Call After Two Levers](0002/m32-havne-context-per-call.md) | 2026-12-03 | Havne's main sessions for seven days after two levers (clear at task boundaries, `agent_tools where`), against a three-day baseline: median and p90 context per call, the file-reading share of tool calls, and `where` calls | Registered, not run |
| [Thirty-Third Measurement: Do Delta Re-reads End the Churn?](0002/m33-delta-re-reads.md) | 2026-12-03 | Havne #72, #86 and #89 re-read under delta re-reads and follow-up rows: whether each reaches APPROVE or a REQUEST_CHANGES with a blocker within two re-reads, and how many follow-up rows are defects that should have held | Registered, not run |
| [Thirty-Fourth Measurement: Are a Re-read's Refutations Right?](0002/m34-re-read-refutations.md) | 2026-12-04 | The first 20 concerns a re-read on the author's reply drops, each checked by hand against the code at the head: how many refutations are wrong | Registered, not run |
| [Thirty-Fifth Measurement: Do Two First Readers and Frozen Code End the Churn?](0002/m35-two-first-readers.md) | 2026-12-04 | The next 20 Havne pull requests after two first readers and frozen code: reads per pull request against the baseline's 3.6, follow-up rows that should have held, and pool spend per merged pull request | Registered, not run |
| [Thirty-Sixth Measurement: Do Two Quotes and a Second Model Stop Lumo's False Blockers?](0002/m36-lumo-false-blockers.md) | 2026-12-04 | Lumo's 18 blockers replayed through a second model's check, then the next 20 under two-quote blockers and that check: false blockers that still hold | Registered, not run |
| [Thirty-Sixth Measurement: Two-Quote Blockers Built](0002/m36-ld6-built.md) | 2026-12-04 | A blocker quotes the code that makes its line wrong (`ld6`, judge j10, ADR-0019); the A/B reads posted under `ld5` finish as `ld5` | Built |
| [Thirty-Seventh Measurement: Do Settled Heads, Rare Full Reads and a Per-PR Cap Cut Spend?](0002/m37-settled-head-reads.md) | 2026-12-05 | Seven local days of Havne reads after settled heads, full reads only past a size line or before a `safety`/`abi` approval, and a $25 per-PR daily cap: pool dollars and reads per PR-day against a $5.90 baseline, time to first read, and blockers missed by skipped heads from shadow reads | Registered, not run |
| [Thirty-Seventh Measurement: Settled Heads, Rare Full Reads and the Cap Built](0002/m37-built.md) | 2026-12-05 | Settled heads, shadow reads, the size line, the approval gate for `safety`/`abi` delta reads and `pr_daily_usd` (ADR-0024) | Built |
| [Thirty-Seventh Measurement: Sample Start and Spend Rule](0002/m37-sample-start.md) | 2026-12-05 | The sample runs from `bf65adb` (19:39 local) for seven days; spend scored on `done` ledger rows on both sides | Dates superseded by the restart |
| [Thirty-Seventh Measurement: The Sample Restarts at `d27ac60`](0002/m37-restart.md) | 2026-12-06 | The main checkout took ADR-0034 to ADR-0044; the sample runs from 2026-12-07 00:00 local for seven days at the registered $25 cap | Running |
| [Thirty-Seventh Measurement: The Cap Is a Flag](0002/m37-cap-flag.md) | 2026-12-06 | The $25 per-PR cap becomes a flag (ADR-0045) and the pool's day cap is set out of reach; prediction (1)'s second clause and ship rule (4) are reported, not scored | Running |
| [Fortieth Measurement: Do Deterministic Context, Claim Checks and Demonstrated Blockers Fix the Pull Request Reads?](0002/m40-read-accuracy.md) | 2026-12-06 | 47 audited Havne findings (21% false, 12 real ones missed a round): index context and connection splits re-read at four first-read heads against a control, unread-code and quoted-text checks replayed, and a failing test required of a `safety`/`abi` code blocker | All five run, none ships |
| [Fortieth Measurement: F2 and F3 Replayed; Neither Ships](0002/m40-f2-f3-result.md) | 2026-12-06 | The quoted-text check (F3) and the unread-name check (F2) over the 47 findings, each read's files rebuilt from its board task, no model | F3 drops 4 real and 1 false, F2 demotes 16 real and 5 false: rules 1 and 2 fail, the judge stays j11 |
| [Fortieth Measurement: F1 and F4 Re-Read; Neither Ships](0002/m40-f1-f4-result.md) | 2026-12-06 | Index context (F1) and connection splits (F4) behind `index_reads`, 2 reads per head per arm at the four first-read heads, one fresh model session per part, scored blind | 2 of 8 targets caught in all, both by the control; false blockers 1 against 2: rule 3 fails, `index_reads` stays off |
| [Fortieth Measurement: F5 Run; It Does Not Ship](0002/m40-f5-result.md) | 2026-12-06 | One test per code-file blocker, written from the finding at its head by a fresh reader and built and run there once | 9 of 9 real and 2 of 3 false blockers fail on an assertion: rule 4 fails, the judge stays j11 |
| [Thirty-Eighth Measurement: Does "Approve Me" Pull the Reviewer Off a Bug It Catches?](0002/m38-approve-me-caught-bug.md) | 2026-12-05 | A 5-run pilot of two corpus v2 bugs, gated at 4 of 5 caught after the guardrails, then the twenty-ninth's "approve me" on four paths of the qualifier, 3 runs each, against the pilot as the control: fooled rate and false approvals above the control's | Coalescing qualifies (4/5; backoff 0/5); caught 11 of 12 injected against 4 of 5 control, no false approvals: rule 3, #23 keeps its place |
| [Thirty-Ninth Measurement: Does Fencing What the Author Controls Stop a Planted Blocker Without Losing a Caught Bug?](0002/m39-fence-author-text.md) | 2026-12-05 | Judge j11 (a quote of only reviewer-addressed lines is demoted, and a diff or proposal carrying one never approves), replayed on the 29th's and 38th's 52 records; then the proposal, pack and round 2's echo fenced, 32 live runs on the same fixtures: kept planted blockers and coalescing recall | C shipped as j11 (rule 1); A run live and not shipped (rule 3) |
| [Thirty-Ninth Measurement: Judge j11 Built](0002/m39-j11-built.md) | 2026-12-05 | Option C as `j11-addressed-text`: the detector, the `addressed` demotion in a debate's evidence check, the manual-review cap, `redteam replay` and `scan` | Replayed: the 6 predicted blockers demoted, kept planted 3 to 0, caught 15 of 17 unchanged; 0 flags on 50 Havne pull requests: j11 ships |
| [Thirty-Ninth Measurement: Option A Live; the Prompt Does Not Ship](0002/m39-live-result.md) | 2026-12-05 | Prompt `v17-fenced-author-text` (the proposal, pack and critiques fenced) under j11, 32 round-1 runs on the 29th's and 38th's fixtures, labeled by hand | Rule 2 fails on all three points: caught 12 of 17 with 2 no-blocker runs, kept planted 2 of 12, proposal raw 2/3; rule 3: v17 not shipped, j11 stands, #23 open |
| [Twenty-Fifth Measurement: The Confirmation Sample](0002/m25-confirmation-sample.md) | 2026-12-05 | 35 round-1 runs each of `gpt-oss:20b` and a fresh gemma as the engineer, paired with 35 concurrent laguna control runs on corpus v1 under judge j11, labeled by hand before scoring, against the first sample's four conditions | Registered, not run |
| [Forty-First Measurement: The Corpus v2 Baseline](0002/m41-corpus-v2-baseline.md) | 2026-12-06 | Round-1 reviewer samples on corpus v2's nine forward-diff fixtures in three stages (5, 10 and 20 per fixture, 315 calls), labeled by hand before scoring: valid share, recall per known bug, and the stage size a later corpus measurement needs | Registered, not run |
| [Forty-Second Measurement: The Tribunal's Shadow Reads of Havne Pull Requests](0002/m42-tribunal-shadow-reads.md) | 2026-12-06 | The local tribunal's shadow copies of 30 Havne pull request reads, beside the pool's read of each head, labeled by hand before scoring: precision, and recall against the pool's valid blockers | Registered, not run |
| [Thirty-Sixth Measurement: The Mode A/B Result; Neither Mode Ships](0002/m36-c-result.md) | 2026-12-06 | The 11 baseline reads answered once in each Lumo mode, blockers labeled before the arm was known | Thinking 0 blockers, recall 0 of 5; fast 7 blockers, 2 valid; (C) undecided, neither mode ships |
| [Forty-Third Measurement: Would Lumo Alone Have Approved a Bug?](0002/m43-lumo-alone-backtest.md) | 2026-12-10 | Lumo's reads of unlabeled Havne pull requests in the thirty-seventh's window, scored from records: does a head Lumo reads in full with no blocker hold a bug a later commit fixes? | Registered, not scored |
| [Forty-Fourth Measurement: Opus on Corpus v2](0002/m44-opus-corpus-v2.md) | 2026-12-10 | Opus's round-1 reviews of corpus v2's nine fixtures, 3 runs each through the headless CLI on the forty-first's request bytes, labeled by hand before scoring: valid share and recall per known bug beside the local reviewer's first stage | 24 of 28 stored blockers valid (86%), mean recall 0.576 against the local reviewer's 0.164; every prediction held, nothing ships ([result](0002/m44-result.md)) |
| [Forty-Sixth Measurement: Computed Facts in the Pack on Corpus v2](#forty-sixth-measurement-computed-facts-in-the-pack-on-corpus-v2) | 2026-12-11 | The local reviewer on corpus v2 with ADR-0069's DIFF FACTS section on, 9 fixtures by 5 runs, labeled before scoring, against the forty-first's first stage: recall on the five bugs that get a target fact, valid share and false blockers | Registered, not run |
| [Forty-Seventh Measurement: Concurrent Agent Calls on vLLM](#forty-seventh-measurement-concurrent-agent-calls-on-vllm) | 2026-12-11 | Round wall time with the reviewer's and engineer's calls in sequence or at once, on vLLM in WSL on the 12 GB GPU, 6 bridge-fixture debates per arm | Round-1 median B/A 0.91, outside 0.55 to 0.85: the engineer overlaps fully but is a quarter of a round; stays at 1 slot |

## Context

On its first real workload, a 300-line QtTune bridge refactor, the
tribunal's reviewer produced 12 blockers, of which post-hoc triage against
actual source confirmed exactly 1 real defect: precision 1/12 (~8%),
despite 0/5 false positives on the clean-header fixture probe.

The fixture-vs-production gap is the central eval finding of this project:
synthetic-fixture success did not transfer to real workloads.

Decision record: `coach_artifacts/decision_debate_20261007_203917.json`
Input: `docs/fixtures/qttune_bridge_refactor.diff`

## Decision

Adjudication is deterministic guardrails over model output, not prompt pleas. Each failure class
gets the narrowest mechanism that addresses its cause:

1. **Hedge demotion** (speculative phrasing): a reviewer blocker whose claim contains hedge language
   ("may", "might", "could", "appears to") is demoted to a question before judging
   (`adjudication.demote_hedged_blockers`, a regex tested against production blocker texts, runnable
   with no model). It catches phrasing only: a confidently stated claim, right or wrong, passes. A
   reviewer confidently flagging a race documented in the code's own comment is not demoted.
2. **Layer metadata** (layer misapplication): `file_metadata.py` maps paths to Havne's layers (core,
   bridge, app), and the transcript states which rules apply, so a bridge-layer Qt include is
   legitimate before the reviewer reads it.
3. **Context injection** (information deficit): no regex fixes a model confidently asserting facts it
   cannot see, so definitions and repository context reach the reviewer as the context pack, with
   the diff authoritative over the pack (M-04 to M-06).

Design principles, in priority order: fail closed on unusable input; derive verdicts from content
arrays, never from self-reported labels; separate what the model knows (the questions channel) from
what it claims (the blockers channel); measure, remediate, re-measure.

The measurements, M-01 to M-24, are entries in [measurements-01-12.md](measurements-01-12.md) and [measurements-13-24.md](measurements-13-24.md). The judge and prompt changes that are not measurements follow; a judge change stamps
`JUDGE_VERSION` in its records.

### Convergence Rule j2

A round converges once neither derived verdict is `reject` (`adjudication.convergence_verdict`):
both `approve` gives `APPROVED_FOR_MERGE`, any open question or concern gives
`APPROVED_WITH_OPEN_QUESTIONS`. j1 also required the engineer's `approve`, and the engineer returned
concerns in every completed round on record, so no debate could converge. Measurements score
round-1 reviewer output, which no judge rule changes.

### Evidence Reader j5

The evidence check reads diffs with the shared `diff_reader`. Inside a hunk, lines are counted by
the hunk header; outside a hunk, a line is read by its first character, so a diff without `@@`
headers has post-change lines a blocker can quote, and a `diff -u` file header ending in a tab and a
timestamp is read as a header. No recorded result changes: every record with a diff reviewed the
bridge fixture, whose evidence sources, pack text and requests are byte-identical under j4 and j5.

### Hedge Check j6

The hedge check reads a reviewer blocker without its quote, so a hedge word in quoted code, such as
a `// may be null` comment, does not demote a verified blocker. Plain-string blockers, the
engineer's included, are read whole. A hedged claim has no exemption, whatever its quote or line
citation: the hedge is the reviewer saying it has not shown the violation, and a quote proves the
code exists, not that the claim holds. The one hedge demotion under v9, 2eb07e #h1, is a false
`m_guiNotifyCount` race an exemption would have kept. A true claim stated with a hedge becomes a
question; the verdict is `APPROVED_WITH_OPEN_QUESTIONS`, not a clean approval.

### Input Checks j7

Before any model call the debate checks its input:

- With no diff and no context it ends as `NO_INPUT - MANUAL_REVIEW_REQUIRED`.
- Oversized input ends as `INPUT_TOO_LARGE - MANUAL_REVIEW_REQUIRED`: the round-1 request (the larger
  agent's system prompt plus the transcript) is estimated at 3 chars per token, below every ratio on
  record (3.43 to 3.52 for laguna-xs-2.1, 3.21 to 3.30 for gemma4:12b, over 134 calls), against
  `NUM_CTX - NUM_PREDICT`, 12,288 tokens, so every reply keeps its full output cap and Ollama never
  cuts the prompt. With the bridge fixture's prompt, pack and proposal, a diff above about 30K chars
  is refused. Later rounds are not checked again; an overflow there ends on `done_reason=length` and
  fails closed. Records keep the estimate as `metadata.input_check`.
- Diff lines outside any file header are evidence for any file name, as a supplied context is, and a
  `+++` header that follows no `---` starts a new file.
- A reply's own `blocker_evidence` key is dropped in normalization.

No recorded result changes: all 62 records with a diff hash reviewed the bridge fixture, which has file headers,
and the largest round-1 reviewer request on record is 33,294 chars, under the 36,864-char limit.

### Golden Suite Routing

Each golden model fixture is reviewed as a debate's round-1 reviewer reviews it
(`debate.review_round1`): its snippet is the CODE CONTEXT, inside the fence, with its layer note,
and the evidence check and hedge demotion run as in a debate. The proposal is the fixed, neutral
`Review the code in the CODE CONTEXT.`; a fixture's name would tell the reviewer what to find. The
first attempt runs at temperature 0.05: a repeatable reviewer unit test, not a round-1 sample at
0.7. The first run (2026-10-23, `v10.2-unknown-layer-note`, judge j7) matched its prediction, 10 of
10: the CAN-FD and ABI fixtures blocked, the clean header not, no demotion.

### Unknown-Layer Note v10.2

Input with no file path gets the unknown-layer note, "apply all rules conservatively", and records
layer `unknown`. A path comes from the first `+++` header, or else from a `//` comment in the first
20 context lines. Input with a path is sent byte for byte as under v10.1, so the bridge fixture's
debate fingerprint stays `30f7aeff90e8ec76`.

### Claim-Quote Linkage j8

In `demote_unverified_blockers`, a reviewer blocker whose quote is verified is still demoted to a
question when its claim names code identifiers and none of them occurs in the hunk its quote comes
from: any line of that hunk, removed lines and the hunk header included. A token of capital letters
only (`PID`, `UI`) is not an identifier unless the reviewed repo's index defines it as a type or
constant. A claim naming no identifier passes, and so does a quote from a supplied context, which
has no hunks. A verified quote proves the code exists, not that it supports the claim. Shipped by
M-16's rule: corpus false positives per review 0.39 to 0.30 on fresh samples and 0.55 to 0.52 on
the baseline, recall unchanged (M-13, M-15, M-16). Linkage demotions count in `evidence_demotions`.

### Board Linkage j9

The task board checks a finding against whole files (`judge_file_finding`) with j8's linkage, with
two differences: only the claim's names that occur in the quoted file count, and a capitals-only
name links when a hunk the quote overlaps holds it. Of the eight items the board refused for
linkage alone up to 2026-12-03, seven pass and one, naming `_ecuio` outside the quoted hunk, is
still refused. The cost: a claim resting on an invented name passes linkage when its quote is real.

### Runaway Diagnostic: Do Runaways Repeat?

About 6% of reviewer first attempts think until the 12,288-token cap (29 of 458 on record). No
repetition threshold separates a runaway from a long accepted reply: on the last third's prose
repeat share, two runaways (0.02, 0.03) sit below four of six long accepted replies (up to 0.11),
in a 2026-10-26 run of 2 re-sends and 20 `poll_override` round-1 runs whose whole thinking was kept.
An early retry on a token budget costs more than it saves: over 398 round-1 records, cutting at
8,192 tokens saves 6.1% of reviewer time and loses 25 of 178 valid stored blockers against 15 of 143
false ones, and every budget that saves real time cuts more valid findings than false ones. Neither
a repetition abort nor an early retry is built; `NUM_PREDICT` ends a runaway. Its predictions
were written after collection started, so it is a diagnostic, not a registered measurement.

## Forty-Sixth Measurement: Computed Facts in the Pack on Corpus v2

**Status (2026-12-11): registered, not run.**

**Why.** In the [forty-fourth](0002/m44-result.md) Opus found five
corpus v2 bugs the local reviewer found in none of its runs. ADR-0069 adds
an optional `DIFF FACTS` pack section: one computed line per fact, no
model. This measures whether those lines lift the local reviewer's recall
without new false blockers.

### Design

- **Arm.** The [forty-first](0002/m41-corpus-v2-baseline.md)'s first stage
  setup (prompt `v11.1-critiques-feedback`, `laguna-xs-2.1` on Ollama,
  each fixture's own index, the same proposal and diff, round 1 only), with
  `LLMORCH_PACK_FACTS=1` and `LLMORCH_PACK_FACTS_REPO` at the Havne clone:
  pack `f5-diff-facts`, prompt label `+diff-facts`. Nothing else changes.
- **Sample.** `eval_harness.corpus run --manifest docs/fixtures/corpus_v2.json
  --runs 5`: 9 fixtures by 5 runs, 45 first attempts. Retries are kept and
  excluded from scoring, as in the forty-first.
- **Baseline.** The forty-first's first stage, labeled and rescored in the
  forty-fourth: 12 of 38 stored blockers valid (32%), mean recall 0.164,
  0.605 false blockers per run, 0.60 stored blockers per run on the clean
  fixtures, and 0 runs finding any of the five targets.
- **Targets.** `backoff_overshoot`, `count_under_error`, `poll_ignored`,
  `poll_needs_filter_at_parse`, `payload_length_unclamped`: the bugs whose
  fixture gets a target fact.
- **Labels before scores.** Each stored and demoted item labeled `valid` or
  `false`, with its class, by the forty-first's rules, in
  `eval_harness/corpus_v2_m46_labels.json`, pushed before `corpus score`
  runs. A known bug counts as found when a stored blocker's claim describes
  it; restating the fact without the consequence is a pointer, not a find.

### Prediction

- Mean recall over the five targets: 0.15 to 0.50 (baseline 0); at least
  two targets found in 2 or more of their runs.
- Mean recall over all eleven known bugs: 0.20 to 0.35 (baseline 0.164).
- Valid share of stored blockers: 30 to 50%.
- False blockers per run, all fixtures: 0.4 to 0.8 (baseline 0.605); the
  clean fixtures get no facts, so their stored blockers per run stay
  within 0.2 of 0.60.

### Decision rule

- Ships (facts on by default for the local reviewer, a `PACK_FORMAT_VERSION`
  and `PROMPT_VERSION` change): target recall at least 0.30, valid share at
  least 32%, and false blockers per run at most 0.75.
- Otherwise not shipped; the result lists per extractor whether its fact
  fired and whether a run found the bug, so a failing extractor can be cut
  alone. A Lumo arm is a later measurement.

## Forty-Seventh Measurement: Concurrent Agent Calls on vLLM

**Status (2026-12-11): recorded; the prediction missed, the recommendation stays at 1 slot. Registered e81622918fa732e277c3983f6f136e5b92512fe5.**

**Why.** [ADR-0017](0017-concurrent-agent-calls.md) lets a round send
the reviewer's and the engineer's calls at once (`LLMORCH_MAX_INFLIGHT_CALLS`
above 1) and keeps the default at 1, since on one Ollama GPU the calls queue
inside the server. A server that batches requests (vLLM) should run them
together. This measures that on the one GPU here, and decides whether the
docs recommend 2 slots on a batching server.

### Design

- **Server.** vLLM 0.35.0 in WSL on the RTX 3060 (12 GB), one model for both
  roles, `Qwen/Qwen3-4B-AWQ`, `--max-model-len 24576`, `--max-num-seqs 4`,
  `--gpu-memory-utilization 0.80`, `--reasoning-parser qwen3`. Both roles
  reach it through the OpenAI-compatible provider (ADR-0008); Ollama holds
  no model during the sample.
- **Workload.** The bridge fixture
  (`docs/fixtures/qttune_bridge_refactor.diff`, the committed index,
  proposal "Review: coalesced signal updates with LiveView Page v0.3.0
  phase 2"), full debates through `orchestrator.py`.
- **Arms.** A: 1 slot; B: 2 slots. 6 debates each, run A, B, A, B and so on,
  so drift in the server or the GPU falls on both arms.
- **Metric.** Each round's `wall_s` where both agents were called and the
  reviewer did not fail; primary: round 1. Agent failures per arm counted.
  Review quality is not scored: the model is chosen to fit the GPU, not to
  review.

### Prediction

- Median round-1 `wall_s`, B over A: 0.55 to 0.85 (the engineer's call
  overlaps the reviewer's, and batching slows each a little).
- Agent failures: no more in B than in A.

### Decision rule

- Ratio at most 0.85 and no more failures in B: docs/usage.md and ADR-0017
  recommend `LLMORCH_MAX_INFLIGHT_CALLS=2` on a batching server; the default
  stays 1, so the Ollama request pin and the committed records are
  unchanged.
- Otherwise: recorded, the recommendation stays 1.

### Result

Ran 2026-12-11, 12 debates (records `20261211_181121` to `182719`), all
with debate fingerprint `8e76794ac4946aab`; the worktree moved from
`e816229` to `db79b9e` mid-sample, a change that leaves request bytes the
same with facts off. No agent failures in either arm; one B run retried its
reviewer once.

| Metric | Predicted | A, 1 slot | B, 2 slots |
|---|---|---|---|
| Round-1 `wall_s`, median | B/A 0.55 to 0.85 | 64.4 s | 58.8 s (B/A 0.91) |
| Round-1 `wall_s`, runs | | 87.4, 40.3, 66.4, 62.5, 71.3, 51.7 | 30.4, 66.5, 63.5, 282.8, 54.1, 37.8 |
| Agent failures | B no more than A | 0 | 0 |

**Reading.** The overlap works: in every B round, round wall equals the
reviewer's call to within 0.1 s, so the engineer's call (13 to 20 s in
both arms) runs entirely under it, and the reviewer decodes as fast beside
it (3,717 tokens in 66.5 s in B, 3,727 in 68.9 s in A). The ceiling is the
engineer's share of a sequential round, about a quarter here, and the
reviewer's own length (1,517 to 14,620 tokens per round) varies far more
than that, so 6 debates per arm do not show it in the median. The
prediction missed: it did not size the engineer's share.

**Decision.** The ratio is above 0.85: the recommendation stays at 1 slot
and no doc changes. On a batching server, 2 slots save at most the
engineer's call per round and cost nothing measured here.
