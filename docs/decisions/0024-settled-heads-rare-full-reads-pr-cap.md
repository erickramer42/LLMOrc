# ADR-0024: Settled Heads, Rare Full Reads and a Per-PR Day Cap

Date: 2026-12-05
Status: Superseded by ADR-0028 in how the gate full read's blockers count and by ADR-0045 in the per-PR day cap; the rest stands
Supersedes: ADR-0013

This ADR supersedes ADR-0013's full-read cadence (section "Delta
re-reads": "every third read after it"); the rest of ADR-0013 stands.
The Thirty-Seventh Measurement (ADR-0002) registers its prediction and
ship rule.

## Context

From 2026-12-03 to 2026-12-05 the pool spent $224.21. One pull request
pushed six heads in 105 minutes and each got a read, four of them full
at about $11.70 against about $1.70 for a delta. Since delta reads went
live, $34.05 went to full reads made only because a round was a third
one. A pull request can also spend without a bound: $38.57 on one in a
day.

## Decision

**Settled heads.** pr-watch records when it first sees each head without
a read (`pr_seen.json` beside the board). A pull request's first read
posts at once. A later head's read posts once every check at the head
has finished, whatever its outcome, or `SETTLE_MINUTES` (15) have passed
since pr-watch first saw it; until then the step reads `settling: <head>
waits for its checks (<states>) or <n> more quiet minutes`. A re-approval
(ADR-0013) needs no read and does not wait. A head that a newer head
replaces before it has a read is a skipped head: pr-watch appends a row
to `pr_skipped.jsonl` and names it in the step, `(skipped <head>,
replaced before it settled)`. The next read's delta runs from the last
reviewed head, so the skipped head's change is in it.

**Shadow reads.** A skipped head whose commit id, read as a hexadecimal
number, is a multiple of `SHADOW_EVERY` (3) gets a shadow read: a
`large_diff_read` of the pull request's change at that head, posted as
`pr-shadow-<n>` for the pool's workers alone (`<prefix>*`), on the
pool's light model, never reviewed or posted to GitHub. Its worktree is
removed once its task is over. Its ledger entry has no `pr`, so it counts
toward the pool's day cap but not a pull request's.

**Full reads.** A later read is full when no earlier reviewed read left
a standing list; when the last reviewed head is not an ancestor of the
new head, a merge follows it, or nothing changed since it; or when the
changed lines from the last reviewed full read's head to the new head
pass `FULL_LINES` (400) or half the pull request's changed lines. With
no reviewed full read, the read is full. The every-third-round rule is
gone.

**The approval gate.** A delta read whose review would approve a
`safety` or `abi` pull request posts a COMMENT instead ("so a read of
the change since the last review does not approve it; a full read of
the change follows"), unless a full read by hand covers the head. The
full read pr_full_read then posts reads the pull request's whole change
from its base, with the first read's question and no earlier findings;
its answer merges into the review as ADR-0013's full read of files in
part does, and that review can approve. A delta read held for files
read in part takes the same full read of the whole change.

**A per-PR day cap.** A pool entry's optional `pr_daily_usd` caps one
pull request's pool spend for the local day, counting the estimates the
pass reserves (ADR-0023). A read of a pull request at or past it is not
claimed by the pool and returns to every worker; the pass logs `pull
request cap: #<n> at $<x> of $<cap> today, <k> reads left to the other
workers`. Left out, there is no cap.

**Versions.** No prompt, kind, board or judge version changes: the
shadow read and the gate's full read use the first read's question.

## Consequences

- A later read starts up to 15 minutes after its push, or when the
  checks finish.
- A labeled pull request approved through delta reads pays one full
  read before its approval.
- A pull request past its cap waits for a free worker, which may be
  slower.
- `pr_seen.json` and `pr_skipped.jsonl` grow by a line per head; the
  shadow rows carry the labels the Thirty-Seventh Measurement needs.
