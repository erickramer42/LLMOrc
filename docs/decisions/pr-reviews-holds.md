# Pull Request Review Holds

What holds pr-watch's APPROVE at a pull request's head: the review items open there and how they close.

## ADR-0174: No APPROVE Posts While a Review Item Is Open at the Head

Status: Accepted
Date: 2026-12-25

Three Havne pull requests merged on an APPROVE with their own review items open: #404's listed its concern at the head
it approved, #396's second followed a full read whose silence closed the first review's two concerns, and #420's came
while a dispatcher fix round for its items still ran. A concern never held an APPROVE, while the dispatcher and
`agent_tools review` (ADR-0040) counted the same concern as holding.

- **The gate.** No APPROVE posts (a read's review, a carried re-approval, one posted again after refused text, an
  owner-armed one) while an item is open at the head: a review thread not resolved; an item of a posted review holding
  or stale there (`agent_tools review`, decided and cleared items left out); a blocker its hand check left open; a
  concern the read about to post keeps standing; a dispatcher job still running on the pull request. The read's review
  posts as a COMMENT naming the items and keeps its approval body; a carried approval is refused, so a read follows. An
  owner-armed approval skips concerns only, as the arming decides them (ADR-0108).
- **Fail closed.** When the threads, the records, git or the dispatcher state cannot be read, the review is a COMMENT
  that says so.
- **Later items.** An item open at a head after its APPROVE dismisses that APPROVE and posts a COMMENT naming the items,
  or a REQUEST_CHANGES naming them when the dismissal fails. A read that fails then leaves the approval as it is.
- **Closing.** Each pass reads a gated COMMENT's items again; once none is open, the head is no draft, no refused text
  holds and every check passed, the APPROVE posts from the same read. An item closes when a later read drops it, its
  quote leaves the file, a reply re-read or a person's hand check refutes it (a blocker the hand check refuted stays on
  the review as a concern and holds nothing), `pr-decide` decides it or `pr-hold-clear` clears it.
- **Silence closes no concern.** From review rules r13 a concern at a later head is a follow-up (ADR-0092), so a later
  full read silent on an earlier concern, or a read listing it again as a follow-up, leaves it open.
- **Versions.** No prompt, judge or evidence check changes: `PROMPT_VERSION`, `JUDGE_VERSION` and `review_rules` stay.
