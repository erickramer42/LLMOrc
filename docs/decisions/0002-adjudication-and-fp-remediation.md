# ADR-0002: Rule-Based Adjudication and False-Positive Remediation

Date: 2026-10-13
Status: Accepted. Judge and prompt changes are measured before they ship.

Supersedes the adjudication portions of ADR-0001.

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

The measurements, M-01 to M-47, are entries in [measurements-01-12.md](measurements-01-12.md), [measurements-13-24.md](measurements-13-24.md), [measurements-25-36.md](measurements-25-36.md) and [measurements-37-47.md](measurements-37-47.md). The judge and prompt changes that are not measurements follow; a judge change stamps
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
