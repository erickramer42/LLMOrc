# ADR-0054: A Full Read by Hand Lifts the COMMENT on Files a Note Left Unnamed

Date: 2026-12-06
Status: Accepted
Supersedes: ADR-0013

This ADR supersedes the part of ADR-0013's amendment "a full read by
hand" that limits `pr-review --read-in-full` to the COMMENT of the
full-read rule on a `safety` or `abi` pull request; the rest of ADR-0013
stands, with ADR-0035.

## Context

A read whose note does not name every changed file gets a COMMENT, "The
answer does not name these changed files as read", on any pull request.
Only a new push or a new read lifted it: a full read by hand was refused
on a pull request without the label, and on a labeled one the COMMENT
came before the full-read rule, so the hand read was refused there too,
even when it named every file the note left unnamed.

## Decision

**The lift.** A full read by hand that names every changed file the
note left unnamed (`all` names them all) lifts that COMMENT, on any pull
request. One that leaves an unnamed file out lifts nothing: it is
refused with the reason, which names the files the note left unnamed.

**What stays.** A blocker still requests changes, and on a `safety` or
`abi` pull request a standing concern still goes to the owner and the
full-read rule still asks for every file read in part to be named. A
named file outside the read's diff, or no `HOW`, is refused. A hand read
posts only when the review becomes an approval; one that lifts neither
this COMMENT nor a `safety` or `abi` hold is refused, and nothing is
posted. The hand read is kept on the review as before, so a later review
at the head lifts the same COMMENT.

**Versions.** `review_rules` `r11`. No prompt, kind, board or
`JUDGE_VERSION` change.

## Consequences

- A pull request whose only hold is a note that missed a file is
  approved after one hand read of those files, without a push or another
  model read.
- The hand read is a claim by whoever ran it, as before: the review
  names the files and how they were read.
