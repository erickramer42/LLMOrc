# ADR-0034: Re-reviews Read the Author's Replies, Answered Concerns Rest, and a Third Round Is Held

Date: 2026-12-05
Status: Accepted
Supersedes: ADR-0013

This ADR supersedes three rules of ADR-0013: what a delta read is given
(amendment "delta re-reads, follow-up rows and the pool's own quote
check"), the event table's REQUEST_CHANGES once a pull request has had
two rounds of it, and which reviews dismiss an earlier REQUEST_CHANGES
(amendment "a later read with no blocker dismisses the earlier
REQUEST_CHANGES"). The rest of ADR-0013 stands, with ADR-0024, ADR-0026
and ADR-0028.

## Context

Each review round costs both sides: a read, and the author's fix or
answer. A delta read judged the earlier findings without the author's
answers to them, so a finding the author had answered stood and was
answered again. A later read raised again a concern the author had
answered with code, on lines no push touched. And a pull request could
go round after round with no one but the reader and the author on it: on
2026-12-03, #72 had 10 rounds and #86 7 with no approval (ADR-0013).

## Decision

**Replies in a delta read.** A delta read (ADR-0013, ADR-0024) is given,
beside the diff since the last reviewed head and the findings that stood
after it, the author's replies since that head's first review that no
re-read at that head took: pull request comments, review comments and
review bodies by the pull request's author account, read through
`pr_github`. Each is fenced as data behind a mark hashed from its text,
as a re-read's replies are, and the instructions say a reply is no
ground for a verdict: an earlier finding still drops only on a `fixed`
or `refuted` item whose quote passed the board's checks. Past 20 replies
or 20,000 characters the newest that fit are sent; a reply that matches
the project's denylist is not sent. The record keeps the ids sent as
`replies` and the count left out as `replies_left_out`. A full read gets
no replies. A read with replies is not split (ADR-0025), as a read with
earlier findings is not.

**Answered concerns rest.** When a read is posted at a new head, each of
the author's replies is matched to the review it answers: the latest
review at another head whose head's first review came before the reply.
A reply answers a concern that stood after that review when one
paragraph or list item of the reply holds a reference `path:N` or
`path:N-M` naming the concern (its file, lines overlapping its quote at
that head) and at least one other reference citing evidence: lines a
file at that head holds, with at least 8 characters that are not spaces.
A path may be given in full or as a unique tail of one. The record keeps
each as `answered_before`: the concern, the head, the reply's id and the
cited lines' text.

A new concern of the read whose quote overlaps an answered concern's
lines is a follow-up row, never holding the review, while the change
since that head touches neither the concern's lines nor any cited line
(`pr_rules.touched`, the test ADR-0026 uses for a refutation). The row's
why is `answered at <sha12>, unchanged: reply <id> cites <path:N-M>`. A
cited line that cannot be found at the new head, or git that cannot
diff, carries nothing. The other follow-up rules come first.

Blockers are left out: a reply is the author's text, and a blocker drops
only by a fix or a hand check (ADR-0026). A blocker that keeps coming
back reaches the hold below.

**A third round is held.** A pull request's REQUEST_CHANGES rounds are
its other heads whose latest review is a REQUEST_CHANGES, posted after
its latest APPROVE and its latest escalation. When a review would
request changes and the pull request has two such rounds, or its head
already had an escalation, the review is a COMMENT instead: its first
lines name the heads where changes were requested, say the items go to
the owner and that pr-watch holds the pull request until it is released,
and then list the blockers and concerns as a REQUEST_CHANGES would. The
review keeps `escalated` with those heads. The pass that sees it holds
the pull request in `pr-hold`'s file, once per head, with the reason
`for the owner: changes were requested at <n> earlier heads; review
<id> at <sha12> lists the items`; its line starts `held: for the
owner`. The action list gives that move to `owner` (decide the items,
then `pr-hold --release`), and the push to the notify inbox sends that
need, not `merge-ready`. After a release, rounds count afresh from the
escalation.

An escalated COMMENT dismisses no earlier REQUEST_CHANGES: its blockers
may stand, and only a review that finds none standing dismisses.

**Versions.** `review_rules` `r8`. `large_diff_read` `ld8` (the
paragraph on replies), the pool's prompt `wp5` (a delta read's replies
under their own header), board `b25` (no split of a read with replies).
`JUDGE_VERSION`, `sr3`, `bc1` and the server's version do not change:
`claim_task` returns a task's replies in its bundle as it does for a
re-read.

## Consequences

- A delta read costs its replies' text, at most 20,000 characters, and
  can save an answer per round.
- A concern answered with a wrong citation rests until its lines or the
  cited lines change; the row names the reply, so a reviewer can reopen
  it by hand. The match is textual: a reply that names a concern by no
  line, or cites a path the head does not hold, answers nothing.
- A pull request whose third review would request changes waits for a
  person instead of starting a fourth round. A COMMENT does not approve
  and earlier REQUEST_CHANGES stay, so the merge stays blocked.
- The Thirty-Seventh Measurement's window may overlap these rules: fewer
  rounds and replies in delta reads change spend per PR-day, and a
  sample read under `r8` cannot tell them from settled heads.
