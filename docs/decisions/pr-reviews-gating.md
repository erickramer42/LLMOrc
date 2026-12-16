# Pull Request Review Gating

When a pull request head gets a read and of what kind, what holds a review, and which findings carry from one head to the next.

## ADR-0024: Settled Heads and Rare Full Reads

Status: Superseded by ADR-0028 in how the gate full read's blockers count and by ADR-0045 in the per-PR day cap; the rest stands
Date: 2026-12-05
Supersedes: ADR-0013

A pull request that pushes several heads in an hour must not get a full read of each, and a delta read of a labeled pull
request must not approve it. The Thirty-Seventh Measurement (ADR-0002) registers the ship rule.

- **Settled heads.** pr-watch records when it first sees each head without a read (`pr_seen.json` beside the board). A
  pull request's first read posts at once. A later head's read posts once every check at the head has finished, whatever
  its outcome, or `SETTLE_MINUTES` (15) have passed since pr-watch first saw it; until then the step reads `settling:
  <head> waits for its checks (<states>) or <n> more quiet minutes`. A re-approval needs no read and does not wait. A
  head a newer head replaces before it has a read is skipped: pr-watch appends a row to `pr_skipped.jsonl` and names it
  in the step, `(skipped <head>, replaced before it settled)`. The next read's delta runs from the last reviewed head,
  so the skipped head's change is in it.
- **Shadow reads.** A skipped head whose commit id, read as a hexadecimal number, is a multiple of `SHADOW_EVERY` (3)
  gets a `large_diff_read` of the pull request's change at that head, posted as `pr-shadow-<n>` for the pool's workers
  alone (`<prefix>*`), on the light model, never reviewed or posted to GitHub. Its worktree goes once the task is over.
  Its ledger entry has no `pr`, so it counts toward the pool's day cap but not a pull request's.
- **Full reads.** A later read is full when no earlier reviewed read left a standing list; when the last reviewed head
  is not an ancestor of the new head, a merge follows it, or nothing changed since it; or when the changed lines from
  the last reviewed full read's head to the new head pass `FULL_LINES` (400) or half the pull request's changed lines.
  With no reviewed full read, the read is full. There is no fixed cadence of full reads. A pull request with the
  `safety` or `abi` label gets a full read of every new head, never a delta read, so one push costs one read rather
  than a delta read and a queued second one.
- **The approval gate.** A delta read (one posted before the label was added) whose review would approve a `safety` or
  `abi` pull request posts a COMMENT instead ("so a read of the change since the last review does not approve it; a
  full read of the change follows"), unless a full read by hand covers the head. The gate's full read (`pr_full_read`) reads the whole change from its base
  with the first read's question and no earlier findings, and its answer merges into the review as a scoped full read's
  does (ADR-0013). A delta read held for files read in part takes the same full read of the whole change.
- **Read size.** The review cap sizes a delta read by its own change from the last reviewed head, not the whole pull
  request's; a delta whose change cannot be diffed is sized as the whole pull request. A full read sizes by the whole.
  A gate full read over the cap is recorded as `full_read_error` with one COMMENT saying so, and not retried.

No prompt, kind, board or judge version changes: the shadow read and the gate's full read use the first read's question.
A labeled pull request pays one full read per head, and a later read starts up to 15 minutes after its push or when the
checks finish. The shadow rows carry the labels the Thirty-Seventh Measurement needs.

## ADR-0026: A Refutation Carries to Later Heads

Status: Accepted
Date: 2026-12-05
Supersedes: ADR-0013

A finding refuted once must not come back on code the push did not touch: each repeat costs a hand check, a re-read or a
fix round. This supersedes ADR-0013's rule that a refutation holds only at its own head.

- **What a review keeps.** Each row of `review.refuted` keeps the refuted finding as `item` (severity, file, quote,
  claim) beside `finding` and `how`, and `by`, the re-read's task, for a re-read's drop.
- **At the same head.** A later review at the head (a hand refutation or a second re-read) keeps every concern an
  earlier re-read at that head dropped: it does not hold the review, the record keeps its row, and the review lists it
  under "Concerns a re-read refuted earlier at this head:" with how.
- **At a later head.** A new read's record takes `refuted_before`: each finding refuted at another head of the pull
  request, by hand or by a re-read's drop, with that head, how, and whether by hand. A new finding is a follow-up row,
  never holding the review, when a refutation in the same file has its quote at the new head on lines the change since
  the refuting head does not touch (`pr_rules.touched` from that head, the frozen-code test), the new finding's quote
  overlaps those lines, and the finding is a concern or the refutation was by hand: a blocker carries only a hand
  refutation, since a model never drops a blocker. The row's why is `refuted at <sha12>, unchanged: <how>`, so a
  deferral recorded as a refutation carries the same way. The other follow-up rules (outside the change, prose,
  documentation and tests, frozen code) come first for a concern. A refutation whose lines changed, or git that cannot
  diff from its head, carries nothing; refutations kept before `review_rules` `r6` have no `item` and do not carry.

A wrong refutation now holds until its lines change, not until the next push, so the hand check before `--refuted`
carries more weight. A real defect a later read states better on unchanged lines is a follow-up row that names the
refutation, so a reviewer can reopen it by hand.

## ADR-0028: The Gate's Full Read Holds Its Blockers Anywhere in the Change

Status: Accepted
Date: 2026-12-05
Supersedes: ADR-0013, ADR-0024

The gate's full read (ADR-0024) exists to catch what delta reads missed, and the delta rule demoted exactly that: a
blocker it raised outside the delta's lines was posted as a follow-up row, and a pull request was merged with one.

- **A gate blocker holds.** On a `safety` or `abi` pull request, a blocker the merged full read raised holds wherever
  its quote sits in the change. A blocker merged with the delta read's own (the full read's number named as `also`)
  counts as the full read's. Its quote is checked as every finding's is, and a blocker check (`check_blockers`) still
  demotes it to a concern when the check does not support it.
- **What stays.** A concern of the full read keeps the delta rule: outside the delta's lines it is a follow-up row. A
  blocker refuted by hand at an earlier head on unchanged lines (ADR-0026) is still a follow-up row, since a person
  decided it. Frozen code makes only concerns follow-up rows and never touches a blocker; a record with `frozen_from`
  takes frozen code instead of the delta rule, so there a gate blocker already held.

A labeled pull request whose gate full read finds a blocker anywhere in its change gets REQUEST_CHANGES, not an
approval. A false blocker in code the delta did not touch holds the review until a hand check refutes it. `review_rules`
`r7`.

## ADR-0034: Re-reviews Read the Author's Replies, Answered Concerns Rest, and a Third Round Goes to the Owner

Status: Accepted
Date: 2026-12-05
Supersedes: ADR-0013

Each round costs a read and the author's fix or answer. A delta read judged earlier findings without the author's
answers, and a later read raised again a concern the author had answered with code on lines no push touched. This
supersedes ADR-0013's delta read inputs, its REQUEST_CHANGES once a pull request has had two rounds, and which reviews
dismiss an earlier REQUEST_CHANGES.

- **Replies in a delta read.** A delta read gets, beside the diff and the findings that stood, the author's replies
  since that head's first review that no re-read at that head took: pull request comments, review comments and review
  bodies by the author account, read through `pr_github`. Each is fenced as data behind a mark hashed from its text, and
  the instructions say a reply is no ground for a verdict: an earlier finding still drops only on a `fixed` or `refuted`
  item whose quote passed the board's checks. Past 20 replies or 20,000 characters the newest that fit are sent; a reply
  matching the project's denylist is not sent. The record keeps the ids as `replies` and the count left out as
  `replies_left_out`. A full read gets none. A read with replies is not split (ADR-0025), nor is one with earlier
  findings.
- **Answered concerns rest.** When a read posts at a new head, each reply is matched to the review it answers: the
  latest review at another head whose head's first review came before the reply. A reply answers a concern that stood
  after that review when one paragraph or list item of it holds a reference `path:N` or `path:N-M` naming the concern
  (its file, lines overlapping its quote at that head) and at least one other reference citing evidence: lines a file at
  that head holds, with at least 8 characters that are not spaces. A path may be given in full or as a unique tail of
  one. The record keeps each as `answered_before`: the concern, the head, the reply's id and the cited lines' text. A
  new concern whose quote overlaps an answered concern's lines is a follow-up row while the change since that head
  touches neither the concern's lines nor any cited line, with why `answered at <sha12>, unchanged: reply <id> cites
  <path:N-M>`. A cited line not found at the new head, or git that cannot diff, carries nothing. The other follow-up
  rules come first. Blockers are left out: a reply is the author's text, and a blocker drops only by a fix or a hand
  check.
- **A third round goes to the owner.** A pull request's REQUEST_CHANGES rounds are its other heads whose latest review is a
  REQUEST_CHANGES, posted after its latest APPROVE and its latest escalation. When a review would request changes and
  the pull request has two such rounds (`MAX_ROUNDS`), or its head already had an escalation, the review is a COMMENT
  instead: its first lines name the heads where changes were requested and say the items go to the owner, and then list
  the blockers and concerns as a REQUEST_CHANGES would. The review keeps `escalated` with those heads. pr-watch places
  no hold: it reads and reviews every new head as it does any other, and rounds count afresh from the escalation, so a
  pull request gets at most two rounds of requested changes before each COMMENT. An escalated COMMENT dismisses no
  earlier REQUEST_CHANGES, since its blockers may stand; only a review that finds none standing dismisses.
- **The owner's one stop is the merge.** When the head has the reviewer account's APPROVE, every check passed and
  GitHub's `auto_merge` on the pull request is empty, the pass's line ends `; ready: manual merge (auto-merge not
  set)`. The action list gives that item to `owner` (merge it) and the notify push sends it once per head as
  `merge-ready`. An approved head with auto-merge set, or with a check not passed, is on `checks` and sends nothing.

A delta read costs its replies' text, at most 20,000 characters. A concern answered with a wrong citation rests until
its lines or the cited lines change; the row names the reply, so a reviewer can reopen it. The match is textual: a reply
that names a concern by no line answers nothing. A COMMENT does not approve and earlier REQUEST_CHANGES stay, so the
merge stays blocked. `review_rules` `r8`; `large_diff_read` `ld8` carries the paragraph on replies and the pool's prompt
`wp6` their header.

## ADR-0035: Only a Blocker Requests Changes on a Safety or ABI Pull Request; Its Concerns Go to the Owner

Status: Accepted
Date: 2026-12-05
Supersedes: ADR-0013

A concern is a risk to check, not a shown defect: it needs no cause, and its claim may hedge. A standing concern on a
`safety` or `abi` pull request used to post REQUEST_CHANGES, costing a read and an author's answer for a risk no one had
shown. This supersedes ADR-0013's concern hold for labeled pull requests and its REQUEST_CHANGES for a labeled concern.

- **Only a blocker requests changes.** On any pull request a review requests changes only for a blocker that stands at
  the head: its quote and its cause are code at the head, its claim names both and does not hedge, and the second
  model's check supports it where the pool checks blockers. A blocker whose check refutes it is a concern.
- **Concerns go to the owner.** A read of a `safety` or `abi` pull request that would approve with a concern standing,
  or one confirmed by hand, posts a COMMENT saying the pull request is labeled, no blocker stands at the head, so no
  changes are requested, and its concerns go to the owner, who decides them; it lists them as before. The record keeps
  their numbers as `review.for_owner`. The action list gives that COMMENT the `owner` move, and pr-watch places no hold.
- **What stays.** The full-read rule comes first: a read with one of two first readers missing, a delta read with no
  full read merged in, or a changed file read in part gets its own COMMENT and full read before any concern reaches the
  owner. A full read by hand that leaves concerns standing is still refused. Re-reads stay: an author's reply to the
  owner's COMMENT gets a re-read of its concerns, and a re-read that refutes them all approves. Refutations by hand and
  the strong model for these reads are unchanged, as is the third-round escalation (ADR-0034).

A labeled pull request with no standing blocker never gets REQUEST_CHANGES; its concerns wait on the owner, and a
COMMENT does not approve, so the merge still waits for an approval. An owner's COMMENT dismisses earlier REQUEST_CHANGES
as any review with no standing blocker does. `review_rules` `r9`.

## ADR-0036: A Review Lists Only What Is New

Status: Accepted
Date: 2026-12-05
Supersedes: ADR-0013

The checks line of each approval named every check and its conclusion though an approval posts only once every check
passed, and a pull request's later reviews posted again the follow-up rows its last review already listed. The author
reads all of it each round and learns nothing from the repeats.

- **The checks line names only what did not pass.** An approval, and a re-approval, says every check at the head passed
  and how many; it names only checks that did not pass and are excused: those canceled before a runner took them under
  the project's `unrun_cancels`. A failed or pending check never reaches a posted review.
- **Follow-ups list only what is new.** A review lists the follow-up rows that the pull request's last posted review of
  a read did not keep; a row is the same when its file and quote are. Rows that review kept are counted in one line with
  a link to it, which may link further back. A first review lists every row, and a row whose quote moves to another file
  or changes counts as new.
- **What stays.** The record keeps every follow-up row of the read, and the follow-up rows file gains each of them, so
  the hand labels of the Thirty-Third Measurement (ADR-0002) see the same rows. Blockers, concerns, the blockers' checks
  and the earlier findings dropped are listed in full.

`review_rules` `r10`.

## ADR-0054: A Full Read by Hand Lifts the COMMENT on Files a Note Left Unnamed

Status: Accepted
Date: 2026-12-06
Supersedes: ADR-0013

A read whose note does not name every changed file gets a COMMENT, "The answer does not name these changed files as
read", on any pull request, and only a new push or read lifted it: a full read by hand was refused without the label,
and with it the COMMENT came before the full-read rule. This supersedes the part of ADR-0013's `--read-in-full` that
limits it to the full-read rule's COMMENT on a labeled pull request.

- **The lift.** A full read by hand that names every changed file the note left unnamed (`all` names them all) lifts
  that COMMENT on any pull request. One that leaves an unnamed file out lifts nothing and is refused with the reason,
  naming the files the note left unnamed.
- **What stays.** A blocker still requests changes; on a labeled pull request a standing concern still goes to the owner
  (ADR-0035) and the full-read rule still asks for every file read in part to be named. A named file outside the read's
  diff, or no `HOW`, is refused. A hand read posts only when the review becomes an approval; one that lifts neither this
  COMMENT nor a labeled hold is refused and posts nothing. It is kept on the review, so a later review at the head lifts
  the same COMMENT.

A pull request whose only hold is a note that missed a file is approved after one hand read of those files, with no push
or model read. The hand read is a claim by whoever ran it: the review names the files and how they were read.
`review_rules` `r11`.

## ADR-0087: A Project That Forbids Comments Never Gets a Read That Asks for One

Status: Accepted
Date: 2026-12-13

A read asked for a comment on a new row of a Havne header ("the new row carries no comment naming the feature, its
release and its evidence"), where Havne's comment check refuses any added comment that is not a directive or a one-line
trap. A finding like that cannot be acted on and costs the author a round.

- **The setting.** A project's `profile.json` may say `"comments": "forbidden"` (the Havne profile does). Any other
  value, a missing key or an unreadable file leaves comments allowed, so the guard never drops a finding on a profile it
  cannot read.
- **The guard.** With the setting on, a new finding of either severity whose claim asks for an added comment or docstring,
  or says one is missing ("no comment", "add a comment", "needs a docstring", "undocumented"), is a follow-up row with the
  reason "it asks for a comment the project forbids": logged with the others, never a blocker, a concern or a request for
  changes. The patterns are a table in `pr_rules`. A claim about a comment that is wrong, stale or refused by the comment
  check holds as before, and so does every finding when the setting is off.
- **The instructions.** A task posted for such a project ends its `second_read` and `large_diff_read` instructions with
  a line saying the project forbids comments and evidence goes in the pull request body or an ADR, never a code comment.
  A task for any other project reads the instructions as before. The kinds move to `sr4` and `ld10`; the board keeps
  `sr3` and `ld9` for reads in flight.

`review_rules` `r12`; `second_read` `sr4`; `large_diff_read` `ld10`.

## ADR-0092: After the First Posted Review, Every Concern Is a Follow-Up

Status: Accepted
Date: 2026-12-14

Each push to a pull request got a fresh read, and a read finds concerns in code the author already answered or the
first review already raised. Held concerns made a later review a COMMENT, or on a `safety` or `abi` pull request a hold
for the owner, round after round, with no blocker behind them.

- **The rule.** Once a pull request has a posted review at any head, every concern at a later head, new or repeated
  (a stood earlier finding included), is a follow-up row with the reason "a concern after the first posted review does
  not hold this one". It posts under "Follow-ups (these do not hold this review):" (ADR-0036), and a row the last review
  already kept is counted, not listed again. A concern the other follow-up rules already name keeps its own reason. A blocker a check, a hosted check or a hand
  check kept as a concern is one too, so a later head's review holds only blockers.
- **What stays.** The first review keeps its concerns as before. A blocker holds as before, and so does an unverified
  finding. A read with no blocker then takes the no-concern path: it approves, and on a `safety` or `abi` pull request
  no concern is left to go to the owner (ADR-0035), so the read approves when every changed file was read in full. A
  concern confirmed by hand still goes to the owner.
- **Where.** `pr_rules.apply` decides it from the pull request's other records, so the posting, the re-read and the
  unanswered check all see the same view. `pr_records` lives in `pr_rules` and `pr_review` re-exports it.

`review_rules` `r13`.

## ADR-0093: Full Reads Accumulate Coverage, and Files Left Unread Get a Follow-Up Read Before the Review Posts

Status: Accepted
Date: 2026-12-14

On a 74-file pull request, four full reads over four pushes each left 13 to 17 of the same files (the last in path
order, a verification folder) unnamed or in part, and no posted review said so: a blocker's REQUEST_CHANGES and an
escalated COMMENT replace the reason that names unread files, and the full-read rule of ADR-0013 runs only for a COMMENT
held for files in part. A finding in those files surfaced only at the fifth head.

- **Order.** A full read's payload carries `first`: the changed files no earlier read of the pull request read in full,
  or that a push changed since, in diff order. The board writes the diff with those files ahead of the rest (a part
  split follows that order too), so each push's read covers what the last ones left. A read whose files all count as
  covered, or none, has no `first`.
- **Follow-up read.** A done full read that left files unread (and on a `safety` or `abi` pull request in part) gets one
  read limited to those files before its review posts, reusing the full-read machinery (`whole`, merged by
  `pr_pair.view`); pr-watch waits for it. A file read in full by either counts as read. A failed or refused follow-up
  read posts nothing more: the review posts from the first read.
- **The body.** A review whose read still has changed files not named as read says so, listing them (at most 20), unless
  its reason already does; a read with a blocker or an escalated COMMENT included. With no blocker such a read is a
  COMMENT, as before.

The kind moves to `ld11` (the board keeps `ld10`); `review_rules` `r14`.

## ADR-0108: A Signed Comment Approves One Head

Status: Accepted
Date: 2026-12-15

A pull request comment approves a head only when its signature verifies against ADR-0063's pinned key; a login alone approves nothing.

- **The comment.** `python scripts/sign_approval.py --repo R --pr N --head SHA --key K` prints the body: the line `approve <repo>#<n> <head>` and its `ssh-keygen -Y sign -n orchestrator-approve` signature. The key's text lives in `tasks/pr_owner_approval.py`; `approve_at_green.py` reads it from there.
- **The check.** Each pass, `pr-watch` reads the comments of the project's `owner` and the pull request's author, runs `ssh-keygen -Y verify -n orchestrator-approve` on each against the pinned key, then checks that the signed line names this repository, this pull request and the current head. The first that passes is recorded as `<repo>_pr<n>_<head12>.owner_approval.json` (comment, author, signature digest), and the pass line says so once.
- **Fail closed.** A wrong key or namespace, an edited line, another repository, pull request or commit, a head that moved since signing, an `ssh-keygen` that is missing or fails, and a comment with no signature block record nothing; the newest refusal is on the pass line. One approval per head: a later comment, a copy of the first included, changes no record, and a new head needs a new signature.
- **Nothing else moves.** No unsigned comment approves anything. The standing rule, the hand check and `approve_at_green.py` read no record yet (ADR-0063); the record is what a later gate reads.

The tests sign with a throwaway keypair, and each refusal is seen to fail with its check removed.
