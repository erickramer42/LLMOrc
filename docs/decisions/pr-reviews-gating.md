# Pull Request Review Gating

When a pull request head gets a read and of what kind, what holds a review, and which findings carry from one head to the next.

## ADR-0024: Settled Heads and Rare Full Reads

Status: Superseded by ADR-0028 in how the gate full read's blockers count, ADR-0045 in the per-PR day cap and ADR-0181 in what a full read is given; the rest stands
Date: 2026-12-05
Supersedes: ADR-0013

A pull request that pushes several heads in an hour must not get a full read of each, and a delta read of a labeled
pull request must not approve it. The Thirty-Seventh Measurement (ADR-0002) registers the ship rule.

- **Settled heads.** No pool read posts, a first read included, while the head's checks are red or running, a hold
  stands, a dispatcher job or fix round runs, or a confirmed blocker is open (`pr_pool_hold`). A person's hold reads
  `held: <reason>`; a sweep's (`pr_sweep_hold`) and the rest read `skipped: no pool read: <why>`. A read still unclaimed
  is withdrawn, and one goes once all is clear (no check is clear). A later head also reads `settling: <head> ...` for
  `SETTLE_MINUTES` (15). A re-approval does not wait. A head replaced unread is logged in `pr_skipped.jsonl`.
- **Shadow reads.** A skipped head whose commit id, read as a hexadecimal number, is a multiple of `SHADOW_EVERY` (3)
  gets a `large_diff_read` of the pull request's change at that head, posted as `pr-shadow-<n>` for the pool's workers
  alone, on the light model, never reviewed or posted to GitHub. Its ledger entry has no `pr`, so it counts toward the
  pool's day cap but not a pull request's. They carry the labels the Thirty-Seventh Measurement needs.
- **Full reads.** A later read is full when no earlier reviewed read left a standing list; when the last reviewed head
  is not an ancestor of the new head, a merge follows it, or nothing changed since it; or when the changed lines from
  the last reviewed full read's head to the new head pass `FULL_LINES` (400) or half the pull request's changed lines.
  With no reviewed full read, the read is full. A pull request with the `safety` or `abi` label gets a full read of
  every new head, never a delta read, so one push costs one read.
- **The approval gate.** A delta read (one posted before the label was added) whose review would approve a `safety` or
  `abi` pull request posts a COMMENT instead ("so a read of the change since the last review does not approve it; a
  full read of the change follows"), unless a full read by hand covers the head. The gate's full read reads the whole change from its base with the first
  read's question and no earlier findings, and its answer merges into the review as a scoped full read's does
  (ADR-0013). A delta read held for files read in part takes the same full read.
- **Read size.** The review cap sizes a delta read by its own change from the last reviewed head; a delta whose change
  cannot be diffed is sized as the whole pull request, as is a full read. A gate full read over the cap is recorded as
  `full_read_error` with one COMMENT saying so, and not retried. No prompt, kind, board or judge version changes.

## ADR-0026: A Refutation Carries to Later Heads

Status: Accepted
Date: 2026-12-05
Supersedes: ADR-0013

A finding refuted once must not come back on code the push did not touch. This supersedes ADR-0013's rule that a
refutation holds only at its own head.

- **What a review keeps.** Each row of `review.refuted` keeps the refuted finding as `item` (severity, file, quote,
  claim) beside `finding` and `how`, and `by`, the re-read's task, for a re-read's drop.
- **At the same head.** A later review at the head keeps every concern an earlier re-read at that head dropped: it does
  not hold the review, and the review lists it under "Concerns a re-read refuted earlier at this head:" with how.
- **At a later head.** A new read's record takes `refuted_before`: each finding refuted at another head of the pull
  request, with that head, how, and whether by hand. A new finding is a follow-up row, never holding the review, when a
  refutation in the same file has its quote at the new head on lines the change since the refuting head does not touch
  (the frozen-code test), the new finding's quote overlaps those lines, and the finding is a concern or the refutation
  was by hand: a blocker carries only a hand refutation, since a model never drops a blocker. The row's why is
  `refuted at <sha12>, unchanged: <how>`. The other follow-up rules (outside the change, prose, documentation and
  tests) come first for a concern. A refutation whose lines changed, or git that cannot diff from its
  head, carries nothing; refutations kept before `review_rules` `r6` have no `item` and do not carry.

A wrong refutation holds until its lines change, so the hand check before `--refuted` carries more weight.

## ADR-0028: The Gate's Full Read Holds Its Blockers Anywhere in the Change

Status: Accepted
Date: 2026-12-05
Supersedes: ADR-0013, ADR-0024

The gate's full read (ADR-0024) exists to catch what delta reads missed, and the delta rule demoted exactly that: a
blocker it raised outside the delta's lines was posted as a follow-up row.

- **A gate blocker holds.** On a `safety` or `abi` pull request, a blocker the merged full read raised holds wherever
  its quote sits in the change. A blocker merged with the delta read's own (the full read's number named as `also`)
  counts as the full read's. Its quote is checked as every finding's is, and a blocker check (`check_blockers`) keeps
  it whatever the check answers.
- **What stays.** A concern of the full read keeps the delta rule: outside the delta's lines it is a follow-up row. A
  blocker refuted by hand at an earlier head on unchanged lines (ADR-0026) is still a follow-up row. A record with
  `frozen_from` takes no delta rule, so there a gate blocker already held. `review_rules` `r7`.

## ADR-0034: Re-reviews Read the Author's Replies, Answered Concerns Rest, and a Third Round Goes to the Owner

Status: Accepted
Date: 2026-12-05
Supersedes: ADR-0013

Each round costs a read and the author's fix or answer. A delta read judged earlier findings without the author's
answers, and a later read raised again a concern the author had answered. This supersedes ADR-0013's delta read inputs,
its REQUEST_CHANGES once a pull request has had two rounds, and which reviews dismiss an earlier REQUEST_CHANGES.

- **Replies in a delta read.** A delta read gets, beside the diff and the findings that stood, the author's replies
  since that head's first review that no re-read at that head took: pull request comments, review comments and review
  bodies by the author account. Each is fenced as data behind a mark hashed from its text, and the instructions say a
  reply is no ground for a verdict: an earlier finding still drops only on a `fixed` or `refuted` item whose quote
  passed the board's checks. Past 20 replies or 20,000 characters the newest that fit are sent; a reply matching the
    project's denylist is not sent. A full read gets none. A read with replies is not split (ADR-0025), nor is one with
  earlier findings.
- **Answered concerns rest.** When a read posts at a new head, each reply is matched to the review it answers: the
  latest review at another head whose head's first review came before the reply. A reply answers a concern that stood
  after that review when one paragraph or list item of it holds a reference `path:N` or `path:N-M` naming the concern
  (its file, lines overlapping its quote at that head) and at least one other reference citing evidence: lines a file at
  that head holds, with at least 8 characters that are not spaces. The record keeps each as `answered_before`. A new
  concern whose quote overlaps an answered concern's lines is a follow-up row while the change since that head touches
  neither the concern's lines nor any cited line, with why `answered at <sha12>, unchanged: reply <id> cites
  <path:N-M>`. A cited line not found at the new head, or git that cannot diff, carries nothing. The other follow-up
  rules come first. Blockers are left out: a reply is the author's text, and a blocker drops only by a fix or a hand
  check.
- **A third round goes to the owner.** A pull request's REQUEST_CHANGES rounds are its other heads whose latest review
  is a REQUEST_CHANGES, posted after its latest APPROVE and its latest escalation. When a review would request changes
  and the pull request has two such rounds (`MAX_ROUNDS`), or its head already had an escalation, the review is a
    COMMENT instead: its first lines name the heads where changes were requested and say the items go to the owner, and
  then list the blockers and concerns as a REQUEST_CHANGES would. pr-watch places no hold, and rounds count afresh from
  the escalation, so a pull request gets at most two rounds of requested changes before each COMMENT. An escalated
  COMMENT dismisses no earlier REQUEST_CHANGES, since its blockers may stand.
- **The owner's one stop is the merge.** When the head has the reviewer account's APPROVE, every check passed and
  GitHub's `auto_merge` on the pull request is empty, the action list gives that item to `owner` (merge it) and the
  notify push sends it once per head as `merge-ready`. An approved head with auto-merge set, or with a check not
  passed, is on `checks` and sends nothing. When the pass's arm on approval was refused (`not armed`, `not merged`),
  pr-watch reads the pull request again first: one GitHub reads merged or closed then gets no `merge-ready`, since the
  pass's open list can be older than the merge; one whose state cannot be read still does.

The match is textual: a reply that names a concern by no line answers nothing. A COMMENT does not approve and earlier
REQUEST_CHANGES stay, so the merge stays blocked. `review_rules` `r8`; `large_diff_read` `ld8` carries the paragraph on
replies and the pool's prompt `wp6` their header.

## ADR-0035: Only a Blocker Requests Changes on a Safety or ABI Pull Request; Its Concerns Go to the Owner

Status: Accepted; its concerns for the owner superseded by ADR-0092 (amended 2026-12-26): they are follow-ups
Date: 2026-12-05
Supersedes: ADR-0013

A concern is a risk to check, not a shown defect: it needs no cause, and its claim may hedge. A standing concern on a
`safety` or `abi` pull request used to post REQUEST_CHANGES, costing a round for a risk no one had shown. This
supersedes ADR-0013's concern hold for labeled pull requests and its REQUEST_CHANGES for a labeled concern.

- **Only a blocker requests changes.** On any pull request a review requests changes only for a blocker that stands at
  the head: its quote and its cause are code at the head, its claim names both and does not hedge, and the second
  model's check supports it where the pool checks blockers. A blocker whose check refutes it is a concern.
- **Concerns go to the owner.** A read of a `safety` or `abi` pull request that would approve with a concern standing,
  or one confirmed by hand, posts a COMMENT saying the pull request is labeled, no blocker stands at the head, so no
  changes are requested, and its concerns go to the owner, who decides them; it lists them as before. The action list
  gives that COMMENT the `owner` move, and pr-watch places no hold.
- **What stays.** The full-read rule comes first: a read with one of two first readers missing, a delta read with no
  full read merged in, or a changed file read in part gets its own COMMENT and full read before any concern reaches the
  owner. A full read by hand that leaves concerns standing is still refused. An author's reply to the owner's COMMENT
  gets a re-read of its concerns, and a re-read that refutes them all approves. Refutations by hand, the strong model
  for these reads and the third-round escalation (ADR-0034) stand. A COMMENT never approves. `review_rules` `r9`.

## ADR-0036: A Review Lists Only What Is New

Status: Accepted
Date: 2026-12-05
Supersedes: ADR-0013

Approvals named every check though they post only once all passed, and reviews repeated follow-ups already listed.

- **The checks line names only what did not pass.** An approval, and a re-approval, says every check at the head passed
  and how many; it names only checks that did not pass and are excused: those canceled before a runner took them under
  the project's `unrun_cancels`, and `advisory_checks` ones the branch rules do not require, each with its conclusion
  (ADR-0231). A failed or pending check never reaches a posted review otherwise.
- **Follow-ups list only what is new.** A review lists the follow-up rows that the pull request's last posted review of
  a read did not keep; a row is the same when its file and quote are. Rows that review kept are counted in one line
  with a link to it. A first review lists every row.
- **What stays.** The record and the follow-up rows file keep every follow-up row of the read, so the hand labels of the
  Thirty-Third Measurement (ADR-0002) see the same rows. Blockers, concerns, the blockers' checks and the earlier
  findings dropped are listed in full. `review_rules` `r10`.

## ADR-0054: A Full Read by Hand Lifts the COMMENT on Files a Note Left Unnamed

Status: Accepted
Date: 2026-12-06
Supersedes: ADR-0013

A read whose note does not name every changed file gets a COMMENT, "The answer does not name these changed files as
read", on any pull request, and only a new push or read lifted it. This supersedes the part of ADR-0013's
`--read-in-full` that limits it to the full-read rule's COMMENT on a labeled pull request.

- **The lift.** A full read by hand that names every changed file the note left unnamed (`all` names them all) lifts
  that COMMENT on any pull request. One that leaves an unnamed file out lifts nothing and is refused, naming the files.
- **What stays.** A blocker still requests changes; on a labeled pull request a concern is a follow-up, as on any
  (ADR-0092), and the full-read rule still asks for every file read in part to be named. A named file outside the read's
  diff, or no `HOW`, is refused. A hand read posts only when the review becomes an approval; one that lifts neither this
  COMMENT nor a labeled hold is refused and posts nothing. It stays on the review for later reviews at the head.

The hand read is a claim by whoever ran it: the review names the files and how they were read. `review_rules` `r11`.

## ADR-0087: A Project That Forbids Comments Never Gets a Read That Asks for One

Status: Accepted
Date: 2026-12-13

A read asked for a comment on a new row of a Havne header, where Havne's comment check refuses any added comment that
is not a directive or a one-line trap. A finding like that cannot be acted on and costs the author a round.

- **The setting.** A project's `profile.json` may say `"comments": "forbidden"` (the Havne profile does). Any other
  value, a missing key or an unreadable file leaves comments allowed, so the guard never fires on a profile it cannot
  read.
- **The guard.** With the setting on, a new finding of either severity whose claim asks for an added comment or
  docstring, or says one is missing, is a follow-up row with the reason "it asks for a comment the project forbids":
  never a blocker, a concern or a request for changes. A claim about a comment that is wrong, stale or refused by the
  comment check holds as before, and so does every finding when the setting is off.
- **The instructions.** A task posted for such a project ends its `second_read` and `large_diff_read` instructions with
  a line saying the project forbids comments and evidence goes in the pull request body or an ADR, never a code comment.
  The kinds move to `sr4` and `ld10`; the board keeps `sr3` and `ld9` for reads in flight. `review_rules` `r12`.

## ADR-0092: No Concern Holds a Review; Every Concern Is a Follow-Up

Status: Accepted; amended 2026-12-26: from the first review on
Date: 2026-12-14

Each push got a fresh read that found concerns in code the author already answered, so held concerns made a review a
COMMENT, or on a `safety` or `abi` pull request a hold for the owner, round after round, with no blocker.

- **The rule.** Every concern at every head is a follow-up row, "a concern does not hold a review", posted under
  "Follow-ups (these do not hold this review):" (ADR-0036): a new or repeated one, a blocker a check, a hosted check or
  a hand check kept as a concern, and an unverified one confirmed by hand. Another follow-up rule's reason stays.
- **No owner hold.** ADR-0035's owner COMMENT no longer posts: a `safety` or `abi` read with no blocker approves once
  the full-read rule passes, and an author's reply re-reads nothing (ADR-0013). An earlier owner COMMENT (`for_owner`)
  is decided again from the same read once every check passed (`pr_reread`): no read is redone, one review posts.
- **The roadmap.** With the project's `review_followups` on, a merge writes the merged head's rows (ADR-0143) and each
  row posted at another head whose quote is still at the merge commit, so a concern a later read was silent on lands.
- **What stays.** Every round reads the whole pull request; blockers, unverified quotes, the full-read rule, rounds
  and size limits are unchanged. Records are not rewritten. Rules stay `r19`: carried `r19` concerns are follow-ups.

`review_rules` `r13`.

## ADR-0093: Full Reads Accumulate Coverage, and Files Left Unread Get a Follow-Up Read Before the Review Posts

Status: Accepted
Date: 2026-12-14

On a 74-file pull request, four full reads over four pushes each left 13 to 17 of the same files (the last in path
order) unnamed or in part, and no posted review said so: a blocker's REQUEST_CHANGES and an escalated COMMENT replace
the reason that names unread files. A finding in those files surfaced only at the fifth head.

- **Order.** A full read's payload carries `first`: the changed files no earlier read of the pull request read in full,
  or that a push changed since, in diff order. The board writes the diff with those files ahead of the rest (a part
  split follows that order too), so each push's read covers what the last ones left.
- **Follow-up read.** A done full read that left files unread (and on a `safety` or `abi` pull request in part) gets one
  read limited to those files before its review posts, reusing the full-read machinery; pr-watch waits for it. A file
  read in full by either counts as read. A failed or refused follow-up read posts nothing more: the review posts from
  the first read.
- **The body.** A review whose read still has changed files not named as read says so, listing them (at most 20), unless
  its reason already does, a blocker's or escalated COMMENT's included. `ld11` (board `ld10`), `review_rules` `r14`.

## ADR-0108: A Signed Comment Approves One Head

Status: Accepted
Date: 2026-12-15

A pull request comment approves a head only when its signature verifies against ADR-0063's pinned key, never by login.

- **The comment.** `python scripts/sign_approval.py` prints the body: the line `approve <repo>#<n> <head>` and its
  `ssh-keygen -Y sign -n orchestrator-approve` signature. The key's text lives in `tasks/pr_owner_approval.py`.
- **The check.** Each pass, `pr-watch` reads the comments of the project's `owner` and the pull request's author, runs
  `ssh-keygen -Y verify -n orchestrator-approve` on each against the pinned key, then checks that the signed line names
  this repository, this pull request and the current head. The first that passes is recorded as
  `<repo>_pr<n>_<head12>.owner_approval.json`, and the pass line says so once.
- **Fail closed.** A wrong key or namespace, an edited line, another repository, pull request or commit, a head that
  moved since signing, an `ssh-keygen` that is missing or fails, and a comment with no signature block record nothing.
  One approval per head: a later comment changes no record, and a new head needs a new signature.
- **Armed auto-merge.** The owner arming auto-merge on a head the read left a COMMENT at (a `safety` or `abi` hold
  included) is the same approval for that one head: `pr-watch` posts an APPROVE at it and records it as above, with
  `via` set to `auto-merge`, when all four hold: GitHub's `auto_merge.enabled_by` is the project's `owner`; no blocker
  stands (no REQUEST_CHANGES, escalation, refused-text hold or blocker among the record's standing items, and the read
  is done); every check at the head passed; and the pull request's head, read again just before the post, is still
  that head and still armed by the owner. Otherwise nothing posts and the pass line names the condition. A post whose
  record then failed to save is found among the account's reviews at the head on the next pass and recorded, never
  posted twice. A pass says nothing with no `owner`, no arming or no review at the head yet; nor reads a model's label.
- **Nothing else moves.** The standing rule, the hand check and `approve_at_green.py` read no record yet (ADR-0063).

The tests sign with a throwaway keypair, and each refusal, signed or armed, is seen to fail with its check removed.

## ADR-0175: Only Must-Fix Review Items Hold an APPROVE; Concerns Are Listed

Status: Accepted
Date: 2026-12-25

- **The gate.** No APPROVE posts (a read's, a carried one, one posted again after refused text, an owner-armed one) while
  at the head a review thread is not resolved, a posted review's blocker holds or is stale (`agent_tools review`,
  decided and cleared items left out), a hand check left a blocker open, or a dispatcher job runs on the pull request.
  The review posts as a COMMENT naming them, its approval body kept, and also when these cannot be read.
- **Concerns are listed, not held.** A concern at the head (a standing one, or an earlier one a later full read was
  silent on, ADR-0092) neither withholds nor withdraws an APPROVE. The approval names each concern its own text does not
  carry, under "Concerns open at this head (they do not hold this approval):". A concern is a judgment and a blocker
  must be demonstrable (ADR-0002); of Havne's last 60 merged pull requests, 17 (28%) would have waited, nearly all on
  pool concerns.
- **Later items.** A must-fix item open after a gated APPROVE dismisses it with a COMMENT naming the items, or a
  REQUEST_CHANGES when the dismissal fails. An APPROVE posted before the gate stands; the next head is gated.
- **Closing.** Once no must-fix item is open and every check passed, the APPROVE posts from the same read. An item
  closes when a later read drops it, its quote leaves the file, a re-read, hand check, `pr-decide` or `pr-hold-clear`
  settles it. From review rules r13 a later read silent on a concern leaves it open (ADR-0092). No version changes.

## ADR-0231: A Project Names Its Advisory Checks, and a Required Check Is Never Excused

Status: Accepted
Date: 2027-01-01

- **The list.** `advisory_checks` in `projects.json` lists check name prefixes (default empty; `""` refused). A failed,
  canceled or pending check so named counts as neither failed nor pending for the pool read and each approval
  (`tasks/pr_head_checks.py`), so a dead warn-mode mutation shard no longer holds a pull request.
- **Fail closed.** A check the base branch's rulesets (`rules/branches/<base>`) or protection (`branches/<base>`)
  require, read each time, is never excused; a failed or unclear read, or no base, excuses nothing; an empty list
  asks nothing. The checks line names each excused check and its conclusion (ADR-0036). `unrun_cancels`, the armed
  approval, `approve_at_green.py` and the ready and settle steps are unchanged. No version changes.
