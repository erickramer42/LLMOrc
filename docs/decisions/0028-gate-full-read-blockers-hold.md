# ADR-0028: The Gate's Full Read Holds Its Blockers Anywhere in the Change

Date: 2026-12-05
Status: Accepted
Supersedes: ADR-0013, ADR-0024

This ADR supersedes ADR-0013's delta rule (amendment "delta re-reads,
follow-up rows and the pool's own quote check": "a new finding quoted
from anywhere else is a follow-up row") for the blockers of ADR-0024's
gate full read, and ADR-0024's sentence that the gate's answer "merges
into the review as ADR-0013's full read of files in part does". The
rest of both stands.

## Context

The approval gate (ADR-0024) holds a delta read's approval of a
`safety` or `abi` pull request for a full read of the whole change,
since a delta read sees only what changed since the last review. The
gate's answer merged into the delta read's record, and the delta rule
then judged its findings by the delta's lines: a new finding whose
quote missed them was a follow-up row. Havne #86 was approved and
merged on 2026-12-05 at 19:19 UTC with the gate full read's blocker
(`core/src/core_operation_closed.cpp:72`, task
`task_20261205_191410_404979`) posted as a follow-up, "outside the
change since the last read". The full read exists to catch what the
delta reads missed, and the delta rule demoted exactly that.

## Decision

**A gate blocker holds.** On a `safety` or `abi` pull request, a
blocker the merged full read raised holds wherever its quote sits in
the change: the delta's lines do not make it a follow-up row. A blocker
merged with the delta read's own (the full read's number named as
`also`) counts as the full read's. Its quote is checked as every
finding's is; a blocker check (`check_blockers`) still demotes it to a
concern when the check does not support it.

**What stays.** A concern of the full read keeps the delta rule: outside
the delta's lines it is a follow-up row. A blocker refuted by hand at an
earlier head on lines unchanged since (ADR-0026) is still a follow-up
row, since a person decided it. Frozen code (ADR-0013, amendment of
2026-12-04) makes only concerns follow-up rows and never touches a
blocker; a record with `frozen_from` takes frozen code instead of the
delta rule, so there a gate blocker already held.

**Versions.** `review_rules` `r7`. The board, the kinds, the questions
and the judge do not change: `JUDGE_VERSION`, `ld7`, `sr3`, `bc1` and
the pool's prompt `wp4` stay.

## Consequences

- A labeled pull request whose gate full read finds a blocker anywhere
  in its change gets REQUEST_CHANGES, not an approval.
- A false blocker in code the delta did not touch now holds the review
  until a hand check refutes it, where before it cost nothing.
