# ADR-0026: A Refutation Carries to Later Heads

Date: 2026-12-05
Status: Accepted
Supersedes: ADR-0013

This ADR supersedes ADR-0013's rule that a refutation holds only at its
own head (amendments "a concern refuted by hand", "a re-read on the
author's reply" and "a blocker refuted by hand"); the rest of ADR-0013
stands, with ADR-0024.

## Context

A refuted finding held only at the head where it was refuted. Each new
push gets a new read, and readers raised the same finding again on code
the push did not touch: Havne #95's file-length concern came back after
two refutations, #98's three concerns held again at a new head with no
change to their lines, and #72 took two fix rounds for 11 blockers, none
of them real. Each repeat costs a hand check, a re-read or a fix round.
Within one head, a re-read's dropped concerns were lost at the next
review at that head (a hand refutation, or a second re-read), so the
dropped concerns held the review again.

## Decision

**What a review keeps.** Each row of `review.refuted` keeps the refuted
finding as `item`: its severity, file, quote and claim, beside `finding`
and `how` (and `by`, the re-read's task, for a re-read's drop).

**At the same head.** A later review at a head, a hand refutation or a
second re-read, keeps every concern an earlier re-read at that head
dropped: it does not hold the review, the record keeps its row, and the
review lists it under "Concerns a re-read refuted earlier at this head:"
with how.

**At a later head.** A new read's record takes `refuted_before`: each
finding refuted at another head of the pull request, by hand or by a
re-read's drop, with that head, how, and whether by hand. A new finding
of the read is a follow-up row, never holding the review, when:

- a refutation in the same file has its quote at the new head, on lines
  the change since the refuting head does not touch (`pr_rules.touched`
  from that head, the test frozen code uses), and
- the new finding's quote overlaps those lines, and
- the new finding is a concern, or the refutation was by hand: a
  blocker carries only a hand refutation, since a model never drops a
  blocker.

The row's why is `refuted at <sha12>, unchanged: <how>`, so a deferral
recorded as a refutation names itself (Havne #86's
`core/src/core_operation_flash.cpp:218`, deferred to a fix branch) and
carries the same way. The other follow-up rules (outside
the change, prose, documentation and tests, frozen code) come first for
a concern. A refutation whose lines changed since its head carries
nothing, and git that cannot diff from that head carries nothing.
Refutations kept before review rules r6 have no `item` and do not carry.

**Versions.** `review_rules` `r6`. The board, the kinds, the questions
and the judge do not change: `JUDGE_VERSION`, `ld7`, `sr3`, `bc1` and
the pool's prompt `wp4` stay.

## Consequences

- A finding refuted once stays refuted while its code is unchanged, so
  a repeat costs no hand check, re-read or fix round.
- A wrong refutation now holds until its lines change, not until the
  next push: the hand check before `--refuted` carries more weight.
- A real defect a later read states better, on unchanged lines, is a
  follow-up row; the row names the refutation, so a reviewer can
  reopen it by hand.
- The follow-up rows file gains rows with this why.
