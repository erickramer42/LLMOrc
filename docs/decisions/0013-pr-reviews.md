# ADR-0013: Reviews of Pull Requests from the Board

Date: 2026-12-02
Status: Accepted

## Context

Havne's agents open topic pull requests to main, and main's ruleset can
require one approving review of the last push. A `large_diff_read`
(ADR-0006, amendment of 2026-12-01) already reads a change of up to 6,000
lines with every quote checked against the code. What it lacks is a way
from a pull request to a task, and from the checked answer to a GitHub
review that follows rules, not the worker's judgment.

## Decision

- **Two steps,** because the worker pulls work and answers later:
  `python -m tasks pr-submit` and `python -m tasks pr-review`
  (`tasks/pr_review.py`).
- **Submit.** It reads the pull request's head and base, takes the diff
  from their merge base to the head (the change GitHub shows), and posts a
  `large_diff_read` at the head. The question is fixed text naming the
  pull request's number: the title and body are the author's text and
  stay out of the task. A change over the kind's cap (6,000 changed lines,
  80 files) gets a COMMENT saying so and no task. A closed pull request is
  refused.
- **Review.** It reads the pull request's head again and finds the task
  posted for that head; a head with no task is refused, so a review never
  describes an older push. The event comes from the checked result alone:

| Result | Event |
|---|---|
| The task failed | COMMENT with the failure |
| Any blocker | REQUEST_CHANGES with each blocker's file, line, quote and claim |
| No blocker, an unverified item | COMMENT: not every quote was checked |
| No item and no note | COMMENT: nothing shows the diff was read |
| Otherwise | APPROVE, with each concern as a line |

- The review is posted with `commit_id` set to the reviewed head, so a
  later push leaves it on the older commit, and the ruleset's "approval of
  the last push" holds. A head already reviewed is not posted again.
- **Identity and token.** Every GitHub call runs `gh api` with `GH_TOKEN`
  set from `LLMORC_GH_TOKEN` in that call's environment only, never the
  session's, so other `gh` commands keep the user's own login. A
  fine-grained token cannot reach a repository where its account is only
  a collaborator, so the token is a classic one scoped to `public_repo`.
  With no token the step refuses. The token is never printed or written
  to a record. The account only reviews: nothing here merges or pushes.
- **Boundary.** `tasks/pr_review.py` joins the network exceptions beside
  `eval_harness/raw_call.py` and `mcp_server/`, through `gh` only. Git
  stays local: the head and the base must already be in the project's
  clone, the head checked out in a worktree (as for any task).
- The review body passes the project's denylist before it is posted;
  a match posts nothing.
- A record per reviewed head under `<records>/pr_reviews/` keeps the task
  id, the head, the base and, once posted, the event and the review's id.
- The project's repository is a `github` entry (`owner/name`) in
  `projects.json`.

## Consequences

- An approval means the worker's read found no blocker whose quote is in
  the code. It does not mean the change is correct. Recall on pull
  requests is not measured, and the twenty-eighth measurement, Lumo's
  read of large merges, has no sample yet.
- An answer of no items with a note is approved (ADR-0011's empty-reply
  case): a diff that talks the worker into finding nothing passes. The
  note proves only that the worker said it read the diff.
- A review is only as current as the worker: until it answers, the pull
  request waits.

## Amendment (2026-12-02): unread files block an approval

With `large_diff_read` `ld2` (ADR-0006, amendment of 2026-12-02), a result
whose `unread` names any changed file gets a COMMENT naming those files,
after the unverified check and before an approval. The worker's note must
name every changed file it read, so an approval now also needs the worker
to say it read each one; that is still a claim, not a proof, and the
empty-reply risk above stands. A reviewed head's earlier review is not
changed.

## Amendment (2026-12-03): an unverified concern checked by hand

The board's checks reject some true findings: linkage cannot place a
claim about code that is missing, such as a `chmod` that was never
added (STATUS backlog #24). Each one left a pull request at COMMENT with
no blocker. `pr-review --confirmed N=HOW` now lets an unverified finding
count as checked when someone has checked it by hand at the head and
says how:

- Only a finding the worker sent as a concern. An unverified blocker
  still blocks an approval, whatever a hand check says.
- The finding must be unverified in this read, and `HOW` must be given.
- The review lists each such finding with its claim and `HOW` under its
  own heading, so the approval says which part rests on a hand check.
- It replaces a COMMENT already posted at that head (the record keeps
  the earlier review); it never replaces an APPROVE or REQUEST_CHANGES,
  and it posts nothing if the confirmations still leave a COMMENT.

The decision still comes from checked items alone: a hand check stands
in for the board's quote check on that finding, and is recorded as one.

## Amendment (2026-12-03): fix commits after an approval

A lane often fixes an approved pull request's concerns in the same pull
request, and that push dismisses the approval. A full read of each such
push repeats work the approval already did. `pr-reapprove` approves the
new head without a read when all of these hold, and refuses otherwise:

- An APPROVE is recorded at an earlier head, and the new head descends
  from it (no rebase, no merge of main).
- Every file the commits since then change is a file that approval's
  concerns name; a hand-confirmed concern's file counts.
- Every status and check run at the new head passed, and at least one
  ran.
- The pull request has no `safety` or `abi` label: those get a full read.

The review says what it rests on: the commits are taken to address the
concerns, which is a file-level check, not a read of the fix. A record
for the new head keeps the concern files, so a later fix push chains
from it on the same terms.

## Amendment (2026-12-03): a merge of main after an approval

Merging main into an approved pull request, to resolve a conflict with
another merge, dismisses the approval too. `pr-reapprove` also takes a
head that descends from the approved head when the pull request's diff
against its new merge base with main is byte-identical to the approved
head's diff against its merge base, apart from files main deleted, and
every check at the head passed. The safety and abi exclusion stands:
code merged from main can interact with the change, and CI is the only
check of that. The review says it is not a full read of the merged tree.

## Amendment (2026-12-03): a reviewer can lower an approval

The event comes from the read's severities, so a worker that files a real
defect as a concern gets the pull request approved. Two reads on
2026-12-03 did this: one concern said the change misses its own purpose.
`pr-review --comment REASON` posts such a read as a COMMENT that states
the reason. It lowers an APPROVE and leaves a REQUEST_CHANGES or COMMENT
as it is, adding the reason, so a hand check can only make a review
stricter. A COMMENT record is no base for `pr-reapprove`: the fix push
needs a full read.

## Amendment (2026-12-03): concerns hold a safety or abi approval

A pull request labeled `safety` or `abi` touches code where a concern can
be a defect a vehicle sees, and its concerns are fixed before merge. A
read of such a pull request that would approve with any concern, or with
a concern confirmed by hand, posts a COMMENT instead, naming the label.
The fix push needs a full read, as `pr-reapprove` already refuses these
labels.
