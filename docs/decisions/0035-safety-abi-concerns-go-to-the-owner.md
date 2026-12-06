# ADR-0035: Only a Blocker Requests Changes on a Safety or ABI Pull Request; Its Concerns Go to the Owner

Date: 2026-12-05
Status: Accepted
Supersedes: ADR-0013

This ADR supersedes two amendments of ADR-0013: "concerns hold a safety
or abi approval" and, in "an action list, and changes requested for a
labeled concern", the REQUEST_CHANGES for a labeled concern. The rest of
ADR-0013 stands, with ADR-0024, ADR-0026, ADR-0028 and ADR-0034.

## Context

A concern is a risk to check, not a shown defect: it needs no cause, and
its claim may hedge. On a `safety` or `abi` pull request a standing
concern posted REQUEST_CHANGES, so a concern held the merge as a blocker
does, and only a fix push, a refutation by hand or a re-read lifted it.
Each such round cost a read and an answer from the author for a risk no
one had shown; the churn ADR-0013 records on 2026-12-03 (9 open pull
requests, 31 reads, no approval) came from these holds.

## Decision

**Only a blocker requests changes.** On a `safety` or `abi` pull request,
as on any other, a review requests changes only for a blocker that
stands at the head: its quote and its cause are code at the head, its
claim names both and does not hedge, and the second model's check
supports it where the pool checks blockers. A blocker whose check
refutes it is a concern, as before. No new field is asked of a reader.

**Concerns go to the owner.** A read of a `safety` or `abi` pull request
that would approve with a concern standing, or with a concern confirmed
by hand, posts a COMMENT saying the pull request is labeled, no blocker
stands at the head, so no changes are requested, and its concerns go to
the owner, who decides them; it lists them as before. The record keeps
their finding numbers as `review.for_owner`. The action list gives that
COMMENT the `owner` move: decide the concerns its review lists. pr-watch
places no hold for it.

**What stays.** The full-read rule comes first: a read with one of two
first readers missing, a delta read with no full read merged in, or a
changed file read in part, gets its own COMMENT and full read before any
concern reaches the owner; a full read by hand that leaves concerns
standing is still refused. Re-reads stay: an author's reply to the
owner's COMMENT gets a re-read of its concerns, and a re-read that
refutes them all approves. Refutations by hand, the strong model for
these reads and the third-round hold of ADR-0034 are unchanged.

**Versions.** `review_rules` `r9`. No prompt, `large_diff_read`, pool
prompt, board or `JUDGE_VERSION` change.

## Consequences

- A labeled pull request with no standing blocker never gets
  REQUEST_CHANGES, so the author is asked to change code only for a
  shown defect; a concern waits on the owner instead, and a COMMENT does
  not approve, so the merge still waits for an approval.
- An owner's COMMENT dismisses earlier REQUEST_CHANGES as any review
  with no standing blocker does.
- The Thirty-Third Measurement's prediction (1) names APPROVE or a
  REQUEST_CHANGES with a blocker; a read under `r9` can end at a COMMENT
  for the owner, which it counts as neither. The Thirtieth's second ship
  rule widens the concern hold, which is now this COMMENT.
