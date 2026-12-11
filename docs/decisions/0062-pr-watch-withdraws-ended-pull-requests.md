# ADR-0062: pr-watch Withdraws the Board Work of Merged and Closed Pull Requests

Date: 2026-12-11
Status: Accepted
Supersedes: ADR-0013

This ADR supersedes ADR-0013's amendment "stale reads of a held pull
request" in what a pass withdraws; the rest of ADR-0013 stands.

## Context

A pass looked only at open pull requests. A pull request that merged or
closed with a read, a full read, a check or a pair task still open or
claimed kept that work on the board: workers claimed reads no review
would use, and `pr-actions` listed the reads of a pull request that was
gone. Havne #215's reads were withdrawn by hand, and #222 and #223 still
showed after they merged.

A read at an older head also stayed claimed after the head moved when its
record already held a review. A hand review posts that review while the
read, a split read whose parts are claimed, is not finished, and the
withdrawal skipped every read whose record held a review.

## Decision

**Ended pull requests.** Each pass, for every open or claimed board task
of the project posted as `pr-<n>` whose pull request is not in the open
list, asks GitHub for that pull request. One that is merged or closed has
those tasks withdrawn with the reason `#<n> merged at <sha>` or `#<n>
closed at <sha>` (the merge commit, or the head for a close; 12
characters), and the pass's line reads `#<n> merged at <sha> (withdrew
<tasks>)`. A finished task, a withdrawn one and every record stay. A
failed call for a pull request withdraws nothing of it and gives its line
`#<n> error: <why>`; a failed listing gives one error line and the pass's
other lines stay.

**Reads of older heads.** A read at an older head is withdrawn when it is
open or claimed, with or without a review in its record. The state check
that skips finished tasks stays.

**`pr-actions`.** It lists the pass's open pull requests and the open
reads after the withdrawals, so a merged or closed pull request and its
reads leave the list in the pass that withdraws them.

**Versions.** No prompt, kind, board or judge version changes.

## Consequences

- A merged or closed pull request holds nothing on the board after the
  next pass that reaches GitHub.
- Each pass asks GitHub once for each ended pull request that still has
  open or claimed work, and for no other.
- A shadow copy (`pr-shadow-<n>`) is not touched.
