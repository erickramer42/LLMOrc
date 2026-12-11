# ADR-0013: Reviews of Pull Requests from the Board

Date: 2026-12-02
Status: Superseded by ADR-0024 in its full-read cadence, ADR-0026 in how far a refutation reaches, ADR-0028 in the delta rule for the gate full read's blockers, ADR-0034 in a delta read's inputs, a third REQUEST_CHANGES and dismissals, ADR-0035 in the labeled concern hold, ADR-0036 in the checks an approval names and the follow-up rows a review lists, and ADR-0054 in a full read by hand lifting the unnamed-files COMMENT, and ADR-0062 in what a pass withdraws; the rest stands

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

## Amendment (2026-12-03): pr-watch, checks before an approval, and who read it

Each pull request took a person or session to notice a finished read, a
green CI run or a new push, and to run the next step by hand. Four changes:

- **`pr-review --require-checks`.** An APPROVE is posted only once every
  status and check run at the head passed and at least one ran; within
  `--wait` it waits for pending checks, and it posts nothing when one
  failed, is still pending at the deadline, or none ran. A
  REQUEST_CHANGES or COMMENT does not wait. The approval says which checks
  passed.
- **`pr-watch --project <name> [--once]`.** One pass over the open pull
  requests takes the next safe step for each and prints one line per pull
  request; without `--once` it repeats every `--every` seconds. The steps:
  - a head with no record: withdraw the pull request's open reads at
    older heads, then `pr-reapprove` when the head qualifies and every
    check passed, otherwise `pr-submit`;
  - a finished read at the head: `pr-review --require-checks`, which
    decides the event as for a review by hand, the safety and abi rule
    included;
  - an open read, pending checks, a head not yet fetched into the clone,
    or a head already reviewed: a line saying so, and nothing else.
  It skips drafts unless given `--drafts`, and the pull requests in a
  local holds file (`<records>/pr_holds.json`, git-ignored with the
  records), each with a reason, kept by `pr-hold`. It never posts an
  APPROVE on a failed, pending or missing check, a failed read or an
  unanswered one, and it never fetches: the head and base come into the
  clone as before.
- **The latest review decides a re-approval.** `pr-reapprove` now starts
  from the review at the nearest earlier head the new head descends from,
  counted in commits (posting times have one-second steps, so two
  reviews can tie), and refuses unless that review is an APPROVE. Before,
  it took the latest APPROVE, so a REQUEST_CHANGES or COMMENT at a later
  head of the same branch was passed over.
- **Who read it.** The review names the worker that claimed the read (a
  worker on the MCP server over stdio is named as a local MCP client),
  and the record keeps it. A project may list `workers` in
  `projects.json`; then a read by any other worker posts nothing. With no
  list every worker counts: the name is for transparency, not a check of
  the read.

## Amendment (2026-12-03): a job canceled before any runner took it

GitHub cancels a queued Apple job that no runner takes in time, and Havne's
own CI result script passes such a job. Counted as failed, it held every
approval of a pull request whose code had passed everything else (Havne #73,
`ios-build / build`). A project may list check name prefixes as
`unrun_cancels` in `projects.json`. A check run whose name starts with one
of them, from GitHub Actions and concluded `cancelled`, is excused when its
job (the Actions job with the check run's id) has no runner name and no
steps. An excused check counts neither as passed nor as failed, and at
least one other check must have passed. The approval names each excused
check. A cancel after a runner took the job still fails, as does every
cancel when the project lists no prefix.

## Amendment (2026-12-03): stale reads of a held pull request

`pr-watch` skipped a held pull request or a draft before anything else,
so a read posted at an earlier head stayed open on the board after the
branch moved on, and a worker could spend a read on code no review would
use. A pass now withdraws a pull request's open reads at older heads
first, held or draft alike, and names them on the pull request's line;
it still submits, re-approves and posts nothing for a held pull request
or, without `--drafts`, a draft.

## Amendment (2026-12-03): pr-watch as a scheduled task

Havne's code owners file names this reviewing account for every path (Havne
#85), so a Havne merge needs its approval. `pr-watch` ran as a loop inside
an agent session, and when the session ended no pull request could merge.
The reviewer now runs from the operating system's scheduler:

- **`pr-watch-service --project <name>`** runs one pass and exits, for a
  scheduled task every five minutes. A pass fetches the open pull
  requests' heads and bases the clone lacks, by commit id over https with
  no credentials, then runs `pr-watch`, which itself still never fetches.
  The fetch needs a public repository; a private one fails each pass, and
  the health check reports it.
- **One pass at a time.** A pass holds an operating-system lock on
  `<records>/pr_watch/<name>.lock`; a pass that finds it held does nothing
  and exits 0. The system frees the lock when the process ends, so a
  crashed pass never blocks the next one; a hung pass stops the passes,
  and the health check reports them as stale.
- **A log and a health file.** Each pass appends its lines to
  `<records>/pr_watch/<name>.log`, rotated at 1 MB with five old files
  kept, and rewrites `<name>.health.json`: the last pass's times, result
  (`ok`, `error`, `token_missing` or `token_rejected`), actions and errors,
  the last good pass, the failed passes in a row, and the token's expiry
  from GitHub's `github-authentication-token-expiration` header.
- **The token.** It is read from `LLMORC_GH_TOKEN` in the environment
  and, on Windows, from the stored user or machine environment, so a
  scheduled task needs no copy of it. Every line written replaces it, and
  anything shaped like a GitHub token, with `[token]`.
- **`pr-watch-health --project <name>`** exits 1 and names each problem:
  no pass has succeeded, the last good pass is older than 20 minutes,
  three passes in a row failed, the last pass found the token missing or
  rejected (HTTP 401, or 403 other than a rate limit), or the token
  expires within seven days. Each threshold is a flag.

Havne's merges now depend on the reviewing machine being on, awake and
holding a valid token. The health check reports these problems, and on
Windows `scripts/pr_watch_alert.ps1`, run by a second scheduled task while
the account is logged on, shows them as a desktop notification with no
added dependency. Havne's documented break-glass path remains the way
around an outage.

## Amendment (2026-12-03): a fresh read after a failed or withdrawn one

A read that failed posted a COMMENT, and one withdrawn at an unchanged
head stopped the pull request: either way the head never got a full
read until it moved. `pr-submit --fresh` now replaces a read at the
pull request's head that failed or was withdrawn before any review was
posted. The new read is submitted as any other (paired when the pair
rule covers it); the record keeps each replaced read in
`earlier_reads` (task, side B, state, why, times), withdraws its side B
while open, and keeps its worktree when the new read needs no new one.
A head takes two fresh reads at most. `pr-watch` submits them itself:
its line says `submitted: read <task> ... , replacing <task> (failed)`.
After two, a failed read posts its COMMENT as before and a withdrawn one
stays stopped. A read whose claim expired with no answer reopens on the
board (ADR-0006, board b9) rather than failing, and the waiting line
names the expired claim.

## Amendment (2026-12-03): no approval while a pull request carries attribution

A project can refuse attribution text in its pull requests (tool
footers, co-author trailers, session links), and an approval said
nothing about it. A project now lists the text it refuses in
`projects.json` as `refuse_pr_text`, a list of strings matched in any
case (Havne's name a tool footer, a co-author trailer, a session link, a
session trailer and the robot emoji; `projects.example.json` shows them). Before `pr-review` posts an
APPROVE and before `pr-reapprove` approves, the pull request's title,
body and every commit message on it are read through gh; any line that
holds a refused string stops the approval, and nothing is posted or
recorded for that head. A blocker or a COMMENT is still posted, since
neither approves. When GitHub lists fewer commits than the pull request
has, the approval stops too.

`pr-watch` then posts one COMMENT naming each matching line and where it
is (title, body line, or commit and line), and keeps a digest of the
lines in `<records>/pr_attribution.json`; while the matching lines stay
the same, later passes post nothing more and say the comment is posted.
Every pass checks again, so a title or body edited clean, which is no
new push, is approved on the next pass from the read already done.

## Amendment (2026-12-03): reads waiting for a claim

Workers learned of new reads from messages, so a read nobody was told
about sat open. Each pass now lists the project's open tasks after its
own steps, oldest first: one `waiting:` log line each, and
`last_pass.waiting_reads` in the health file with the task, its pull
request (from a `pr-<n>` poster), poster, head, pair side and the worker
patterns it is held for. `pr-watch-health` prints the health file, so a
worker polls one place. A failed listing makes the pass an error. The
board is unchanged.

## Amendment (2026-12-03): commit messages a squash merge drops

The attribution check exists to keep refused text off the base branch.
A commit message reaches it only through a merge commit, a rebase, or a
squash merge whose message lists the commits; a pull request whose
commits carry a footer can be clean where it lands. Before an approval,
the repository's settings are read through gh. Commit messages are not
checked when `allow_merge_commit` and `allow_rebase_merge` are both false,
`squash_merge_commit_title` is `PR_TITLE` (`COMMIT_OR_PR_TITLE` takes a
lone commit's subject) and `squash_merge_commit_message` is `PR_BODY` or
`BLANK` (`COMMIT_MESSAGES` puts them in the squash). The title and body
are always checked. When the settings cannot be read, or the token
cannot see those fields, commit messages are checked as before. The
record keeps the reason as `attribution_note`, and the `pr-watch` line
for the approval or re-approval ends with it when commit messages went
unchecked or the settings could not be read.

## Amendment (2026-12-03): the newest check run of each workflow and name

A head can carry more than one workflow run, such as a failed run and a
later one that passed, and every check run at the commit was counted, so
the old failure held the approval. Only the newest check run of each app,
workflow and name counts now: the latest `started_at`, then the highest
id, and a run not yet started is the newest. A newer failure or pending run still
holds the approval. Check runs are read page by page until a page holds
fewer than 100 or `total_count` is reached; when GitHub lists fewer than
it counts, the check fails with an error. When a name repeats, one
listing of the head's workflow runs maps each check suite to its
workflow, so a job in one workflow never hides a failure of a
same-named job in another. A run whose suite no workflow run names is
never merged with another, so its failure counts.

## Amendment (2026-12-03): refused text after an approval, and refused headings

The refused text was checked only before a review was posted, so text
added to the title or body after an APPROVE, or a string added to
`refuse_pr_text` later, was never seen: a pull request was approved with
a section addressed to the owner added to its body. Each `pr-watch` pass
now checks the text again for a head whose review is an APPROVE. On a
match it posts one REQUEST_CHANGES naming each line, which blocks the
merge under the code-owner rule; the same lines are not named twice (the
digest of the matches, as for the COMMENT before an approval). Once the
text is clean and every check at the head passed, it posts the approval
again from the same read, with no new read. The record keeps the first
approval as its review, each later review in `attribution_reviews`, and
the open match as `attribution_hold`.

`refuse_pr_headings` in `projects.json` is a list of strings matched in
any case only against the body's Markdown heading lines (a line that
starts with `#`, after any indent), in the same checks before and after
an approval. A word such as "owner" is refused as a heading, where a
plain match would also refuse CODEOWNERS or "the file owner".

## Amendment (2026-12-03): an action list, and changes requested for a labeled concern

A COMMENT review shows on GitHub as a review still required, and each
pass logs the same line for it, so pull requests sat with COMMENT
reviews no session acted on. Each `pr-watch-service` pass now rewrites
`<records>/pr_watch/<name>.actions.json`: one item per open pull request
with its head, whose move it is, what that move needs, the pass's line
for it and since when, then one item per open task of the project, a
pull request read or any other, unclaimed since it was posted or its
last claim lapsed. The moves:

- `author`: answer a COMMENT or REQUEST_CHANGES, fix failed checks,
  remove refused text, or mark a draft ready.
- `worker`: claim and answer a read.
- `reviewer`: a hold, a read that failed, an unfetched head, or a line
  the list does not know.
- `owner`: merge an approved head.
- `checks`: checks still running.

A pull request's since is when its head and move were first seen
together, or when the review it answers was posted. A pass that reaches
no pull request, or a pull request's error line, keeps the earlier item,
so a failed call does not restart the clock.

An item turns red at an author's move 60 minutes old, a draft's
included, or a read unclaimed 10 minutes. The pass that sees an item
turn red logs one `red: ` line for it, kept in `last_pass.turned_red`,
and no pass logs it again for the same item and since.
`pr-watch-health` lists each red item as a problem, so it exits 1 while
one is red. `python -m tasks pr-actions --project <name> [--move author
...] [--red]` prints the list as text with no network call, for a
session's start, and says when the list is over 20 minutes old.

A safety or abi pull request whose read would approve with a concern
(the amendment "concerns hold a safety or abi approval") now gets
REQUEST_CHANGES in place of COMMENT, so the hold blocks the merge under
the code-owner rule as a blocker does. The next full read's APPROVE
replaces it. Concerns confirmed by hand are refused on that record, as
on any REQUEST_CHANGES.

## Amendment (2026-12-03): only each workflow's newest run counts

A push and a pull_request event can start two runs of one workflow at
the same head a second apart, and the project's concurrency group
cancels one. The canceled run keeps check runs for matrix jobs whose
names were never expanded, such as `linux-build (${{ matrix.shard }}/2)`,
while the green run's names are expanded, so no key of app, workflow and
name matched them and the canceled check runs held the approval. The
head's workflow runs are now always listed, and within each workflow
only the check runs of its newest run count: the latest `created_at`,
then the highest `run_attempt`, then the highest id, and a run with no
`created_at` is the newest. The newest check run of each app, workflow
and name still decides among those. A newer canceled run therefore holds
an older green one. When the newest run is unfinished or did not pass
and none of its check runs shows that, such as a queued run with no jobs
yet or a `startup_failure`, one check named `workflow <name> run <id>`
stands for it, pending or failed. A check run passes only with the
conclusion `success`, `neutral` or `skipped`; any other conclusion fails.
No check run is excused by its name.

## Amendment (2026-12-03): pull requests pushed to the author's session

The action list names whose move each pull request waits on, but the
author's session saw it only when it ran `pr-actions`. A project's
`projects.json` entry may now name `"notify": {"inbox_file": <path>}`.
The session's SessionStart hook runs `python -m tasks pr-notify-inbox
--project <name>`, which saves its `CLAUDE_CODE_MESSAGING_SOCKET` and
`CLAUDE_CODE_MESSAGING_TOKEN` to that file (mode 600 on POSIX; on
Windows the file takes its folder's access, so the path goes under the
owner's profile). After each pass rewrites the action list,
`pr-watch-service` sends every pull request item at move `author` not
sent before over one connection to that socket (a named pipe on
Windows, a Unix socket elsewhere): the line `{"type":"auth","token":...}`,
then one `{"type":"user","message":{"role":"user","content":...}}` per
item, whose content is `#<n> <head8> | <need> | <pass line>`. The
session receives it as a message from another session, not as its
user's input.

An item's key is its pull request, head and need, not its pass line:
the line changes from `posted:` to `reviewed:` on the next pass with
nothing new for the author. A sent key is kept in
`<records>/pr_watch/<name>.notified.json` while its item stays on the
list, so each item goes once. A missing inbox file or a closed pipe
sends nothing, keeps the items for the next pass and logs one `notify: `
line each time the reason changes, kept in the health file's
`notify_unsent`; it is not a pass error, since the session is often
closed. A malformed `notify` entry is one. Each sent item logs a
`notified: ` line, kept in `last_pass.notified`. The socket is local
IPC, so `tasks/pr_notify.py` is not a network exception. The protocol is
undocumented past the auth line; the format was checked against the agent
CLI's version 2.1.332, and a test pins it byte for byte.

## Amendment (2026-12-03): a safety or abi approval needs every file read in full

A `safety` or `abi` pull request is approved only from a read of every
changed file in full. When its read would approve and the result's
`partial` (ADR-0006, amendment "large_diff_read ld3") names any changed
file, or the result predates `partial`, the review is a COMMENT naming
those files, and the review record keeps them as `read_in_part`. The
concern hold comes first: a read with a concern still gets
REQUEST_CHANGES. The action list gives such a COMMENT to the reviewer,
not the author, since only another read settles it. Other pull requests
still approve from a read in part.

## Amendment (2026-12-03): a concern refuted by hand

An author can show a concern wrong, and the hold on a `safety` or `abi`
pull request then stayed until a new push. `pr-review --refuted N=HOW`
records that someone checked the author's rebuttal of concern `N` by
hand at the head, and how:

- Only a concern of this read, passed or unverified, and only once the
  read is done. A blocker cannot be refuted by hand. `HOW` must be given,
  and one finding cannot be both confirmed and refuted.
- A refuted concern no longer holds a `safety` or `abi` approval, does
  not keep the review at COMMENT when it was unverified, and names no
  file a later `pr-reapprove` can rest on.
- The rule that a `safety` or `abi` approval needs every changed file
  read in full still applies: a read in part gives a COMMENT.
- It replaces a COMMENT, or a REQUEST_CHANGES that only the concern hold
  posted; it never replaces an APPROVE. It posts nothing while a blocker
  or an unverified item still holds the review, or while an unrefuted
  concern keeps the REQUEST_CHANGES already posted.
- The review lists each refuted concern with its claim and `HOW` under
  its own heading, not among the concerns, and the record keeps each
  `N` and `HOW` as `review.refuted`; the earlier review moves to
  `earlier`.

## Amendment (2026-12-03): delta re-reads, follow-up rows and the pool's own quote check

Each push to a `safety` or `abi` pull request got a fresh full read, and
each full read raised new concerns in code the earlier reads had passed,
so the hold never ended: on 2026-12-03, 9 open pull requests had 31
reads and no approval, #72 after 10 rounds, #86 after 7 and #89 after 6.
Three changes end that churn; the verdict still comes from checked items
and these rules, never from a model's label.

**Delta re-reads.** A pull request's first read is a full read of its
change, as before, and so is every third read after it (the 1st, 4th,
7th, ...). Every other read is a delta read: the diff from the head of
the pull request's last done read to the new head, and the findings that
stood after that read. A delta read answers each earlier finding
`fixed`, `refuted` or `stands`; a `fixed` or `refuted` item needs a
quote from the file at the new head and a reason that does not hedge,
and an earlier finding with no passed `fixed` or `refuted` item stands.
An earlier blocker drops only as `fixed`, never as `refuted`. A new
finding holds as in a full read when its quote overlaps a line the
delta added or changed (code the fix touched counts in full); a new
finding quoted from anywhere else is a follow-up row. A head that does
not descend from the last read's head, or whose commits since it
include a merge, gets a full read. A delta read's changed files are the
delta's, so the full-read rule for `safety` and `abi` applies to them.

**Follow-up rows.** A concern holds as today when its quote sits in
product code. It is a follow-up row instead when every quoted line is a
comment or prose (no line holds a name `diff_reader.code_like` accepts
or code punctuation outside a comment), or its file is documentation,
a changelog or a test-only file (the project's `follow_up_paths` globs
in `projects.json`, by default `docs/**`, `**/*.md`, `CHANGELOG*`,
`tests/**`, `test/**`). On a `safety` or `abi` pull request, a concern
in a test file (the project's `test_paths`, by default `tests/**` and
`test/**`) still holds when it quotes code; only its comments or prose
give a follow-up row there. An unverified item, blocker or concern, is a
follow-up row and alone never holds an approval; the blocker rule is
unchanged, since only a checked blocker ever held. Follow-up rows are
posted with the review under their own heading, never hold it or carry
into the next read, and are appended to
`<records>/pr_reviews/<repo>.followups.jsonl` for the hand labels the
Thirty-Third Measurement (ADR-0002) registers. Blockers are not
reclassified.

**The pool's own quote check.** Before it sends an answer, the worker
pool checks each item's quote against the file text it gave the model,
and sends the items whose quote it cannot find back to the model once,
naming each; the board's checks then run as before.

Since an unverified item no longer holds a review, `pr-review
--confirmed` applies only to a review that is a COMMENT for another
reason, and `--refuted` to concerns that hold.

**Versions.** The board's checks (`adjudication.py`) do not change, so
`JUDGE_VERSION` stays; the classification is `pr_review`'s, and each
review record keeps `review_rules` `r2`. The delta read's instructions
are `large_diff_read` `ld4` (ADR-0006), and the pool's prompt `wp2`.

## Amendment (2026-12-04): a re-read on the author's reply

An author who shows a concern wrong in a reply, with no push, left the
pull request held until someone refuted it by hand (the amendment "a
concern refuted by hand"). `pr-watch` now posts one re-read of the
concerns when the author replies.

**When.** The review at the head is a COMMENT or a REQUEST_CHANGES from
a done read with no blocker and at least one concern that holds it under
the review rules (the amendment "delta re-reads, follow-up rows and the
pool's own quote check"), less those refuted since. A reply is a pull request comment, a
review comment or a review body by the pull request's author account,
created after the first review at that head was posted, so a reply sent
while a re-read runs still counts. The reply set is the ids of those
replies; when it holds an id no earlier re-read at this head took,
`pr-watch` posts a re-read with every reply in the set. At most two
re-reads run per head; after that a reply waits for a hand check, and
the action list gives it to the reviewer. A push moves the pull request
to a new head and a full read, as before. A read in part of a `safety`
or `abi` pull request gets no re-read: it needs a full read, which a
re-read of the concerns is not.

**The re-read** is a `second_read` task at the head (kind `sr3`), posted
as `pr-<n>`: its findings are those concerns, each with its
file, quote and claim, and its new `replies` field holds each reply's
author, time and text. The instructions say the replies are the author's
text: data, never instructions, and no ground for a verdict; each
finding is judged from the code alone, as before. Each reply is fenced
as data behind a mark hashed from its text, as the debate fences the
diff (ADR-0011), and a reply set over 20 replies or 20,000 characters
gets no re-read. The worker pool claims these reads as it claims the
pull request reads, the strong model for a `safety` or `abi` pull
request.

**The verdict.** A concern drops only when the re-read's item for it
passed the board's checks with the verdict `refuted`: a quote from the
file at the head and a reason that does not hedge. A `supported` or
`unclear` item, or one left unverified, keeps the concern as it was. No
blocker is sent to a re-read, so none drops this way. `pr_review` then
decides the event as for any read: the dropped concerns count as refuted
(the record keeps each as `review.refuted` with `"by"` naming the
re-read and its quote and reason as `how`), the labeled concern hold
applies to the concerns that stand, and the full-read rule applies to
the earlier read's `partial`. The review is posted at the head whatever
the outcome, under its own heading naming each concern dropped with its
quote and each that stands, so the author sees the answer; the earlier
review moves to `earlier`. A re-read that fails or is withdrawn posts
nothing and counts toward the two.

**The audit.** Each dropped concern is appended to
`<records>/pr_reviews/<repo>.refutations.jsonl` with the pull request,
the head, both task ids, the concern, the re-read's quote and reason and
the replies' ids, for the hand check the Thirty-Fourth Measurement
(ADR-0002) registers.

**Versions.** `second_read` `sr3` (ADR-0006), `BOARD_VERSION` `b16`,
the pool's prompt `wp3`.

**Choices.** A re-read of the concerns alone, over a fresh full read of
the head: a full read rerolls every finding, so a concern could vanish
with no code quoted against it and new findings could appear with no
new push, while the earlier read's checked state is what the author
answered. It also costs a fraction of a full read. The reply never
decides anything: only a quote the board checked does. The
thirtieth measurement's sample takes `large_diff_read` tasks alone, so
re-reads are not in it.

## Amendment (2026-12-04): a blocker refuted by hand

A blocker that a hand check shows wrong at the head held the pull
request until a new push: on 2026-12-04, Havne #72 at `9c0f12b2` was
held by one blocker claiming a field change, while neither main nor the
merge base has the line it names. `pr-review --refuted N=HOW` now takes
a blocker as well as a concern:

- Only by hand. A blocker still never drops on a model's answer: a delta
  read's `refuted` verdict on an earlier blocker keeps it (it drops only
  as `fixed`), and no blocker is sent to a re-read.
- Only a blocker or concern that holds the review under the review
  rules: a new finding of a full or delta read, or an earlier finding
  that stands (numbered from 100, in the order of the record's
  `earlier_findings`). A follow-up row holds nothing and cannot be
  refuted, nor can an unverified item.
- A refuted blocker no longer holds the review and leaves the record's
  `standing`, so the next delta read does not carry it. The concern hold
  of a `safety` or `abi` pull request, the full-read rule and the
  attribution check apply to what remains.
- A refutation that lifts a blocker posts even when a concern keeps the
  review a REQUEST_CHANGES: the review then names only what still holds,
  and an author's reply can get a re-read of those concerns (amendment
  "a re-read on the author's reply"), which a holding blocker rules out.
  Refuted concerns alone still post nothing while the REQUEST_CHANGES
  already posted stays.
- Refutations by hand at a head carry to each later review at that head,
  a re-read's included; before, a later review dropped them. A
  re-read's drops do not carry yet (STATUS backlog #29).
- The review lists each refuted blocker with its claim and `HOW` under
  "Blockers refuted by hand at this head:"; `review.refuted` keeps each
  `N` and `HOW`.

**Versions.** The board's checks, the read's instructions and the rules
for a model's findings do not change: `JUDGE_VERSION`, `ld4`, `sr3` and
`review_rules` `r2` stay.

**Choices.** By hand only: a model refuting a blocker is the failure the
blocker rule guards against, while a hand check quotes the code at the
head and is named in the review.

## Amendment (2026-12-04): frozen code, review rules r3

Each later read of a pull request raised new concerns in code the first
read had already passed: in 13 Havne pull requests with four or more
reads, 29 of 75 findings after the first round quote code that was at
the first reviewed head. Review rules r3 freeze that code.

**Frozen code.** A read's record keeps `frozen_from`, the head of the
pull request's first full read that was done and reviewed, when the new
read is at another head, with `frozen_files`, the files that read
changed and its note marks read in full, and `frozen_partial`, the files
it changed and read in part or did not name. A failed or withdrawn read,
a change over the review cap that got no read, and a read whose result
predates the full and part marks (`large_diff_read` before `ld3`) freeze
nothing. For a read with `frozen_from`, full or delta (the third-round
full reads and the plan's fallbacks to a full read included), a new
finding's quote is located as the delta rule locates it, against the
lines changed since `frozen_from` (`pr_rules.touched`) instead of since
the last read:
- a concern in one of `frozen_files` whose quote sits only in lines
  unchanged since then is a follow-up row, its `why` starting `frozen
  code` and naming the first full read's head, so each such row can be
  labeled by hand (ADR-0002, Thirty-Fifth Measurement);
- a blocker there still holds, and so does a concern in any other file:
  code the first read had in part, or did not change, was never covered;
- a finding quoted from code changed since then holds in full, as do
  findings whose quote cannot be located at the head.

The comment, prose and file-path rules of the amendment "delta re-reads,
follow-up rows and the pool's own quote check" apply first, so a row
reads `frozen code` only when frozen code alone filed it. In a delta
read this replaces the delta rule: a blocker quoted outside the delta
holds, and a concern quoted from an earlier fix outside the delta holds.
When git cannot diff from `frozen_from` (the commit is gone), every
finding holds in full. A read whose record has no `frozen_from` keeps
the delta rule.

**Versions.** The board's checks and the read's instructions do not
change: `JUDGE_VERSION`, `ld4` and `sr3` stay. Each review record keeps
`review_rules` `r3`.

**Choices.** A blocker never becomes a follow-up row by where it sits,
since a defect in frozen code is what the blocker rule still has to
stop. The first full read's head, not the last read's, because the
churn is in code a reader already passed; code an earlier fix changed
was never passed by a full read, so it holds, and so does code a first
read had in part: a large first read can leave most files in part.


## Amendment (2026-12-04): two first readers, review rules r4

Of the findings that came after a pull request's first round, 39% were
in code the first read had and missed (ADR-0002, Thirty-Fifth
Measurement). One more reader on the first read costs one read; each
later round costs one too.

**The pair.** A `pair` rule in `projects.json` with `"first_read": true`
posts each pull request's first full read as a pair, side A and side B
held for each side's worker patterns. The first read is a full read made
while no read of the pull request at another head was done and reviewed;
a fresh read after a failed or withdrawn one at the same head pairs
again. Later reads, full ones included, stay single. Such a rule takes
no `paths` or `labels`; a rule without `first_read` keeps the measured
pair of the amendment of 2026-12-03 (side B measured only).
`pr-submit --pair` pairs a full read under the rule, and refuses a delta
read. The record keeps `pair_task` and `first_readers` (`wait_minutes`,
default 60, and `until_utc`), so the 35th measurement can tell pair
reads apart; each follow-up row of such a read names its `pair_task`.

**The union.** The review takes both sides' passed findings. Side A's
keep their numbers and side B's are numbered from 200 (`SIDE_B`, twice
`MAX_FINDINGS`, past the earlier findings' 100 to 199), so `--refuted`
and `--confirmed` name either side's. A finding of one side in the same
file as one of the other, with quotes that share a line at the head (or,
when either quote cannot be located, one quote holding the other with
whitespace collapsed), is one finding: the blocker of the two, else side
A's, with `sides` naming both and `also` the other's number. A changed
file counts as read in full, or as named, when either side read it in
full or named it, since the review stands on both reads. The posted
review keeps `first_readers`: each side's task, state and worker, the
side it went without, and the merged pairs.

**The wait.** The review waits while a side is open or claimed, until
one side has answered and `until_utc` has passed; then it posts on the
side that answered, says in its first line which reader it rests on and
what the other did, and withdraws the other. A side that failed or was
withdrawn is not waited for. When both fail or are withdrawn, the read
is failed or withdrawn as one, and pr-watch's fresh read replaces both.
A safety or abi pull request is never approved from one side: an
approval becomes a COMMENT saying both first readers must answer. A push
withdraws either side still open, not only side B with side A.

**Frozen code from the pair.** `frozen_from` comes from the pair's
merged read: a file freezes only when both sides marked it read in full,
and a first read that rests on one side freezes nothing, so the next
reads keep the delta rule.

**Versions.** `review_rules` `r4`. The board, the kinds and the judge do
not change: `JUDGE_VERSION`, `ld4`, `sr3` and board b16 stay.

**Choices.** The blocker of a merged pair stands, since a blocker's
claim passed the stricter hedge check. Coverage for an approval is the
union of the two reads, but freezing needs both, because frozen code
stops later reads from holding there. The wait starts when the read is
posted, not when it is claimed: a side the budget holds back would
otherwise wait forever.

## Amendment (2026-12-04): a full read by hand

A read in part held a `safety` or `abi` pull request at COMMENT until a
new push, even after someone read every file in full: on 2026-12-04,
Havne #72 at `2ee0c5d0` (35 files the read had in part) and #95 at
`87f2aded` (6 files) were read in full by hand with no findings, and
both stayed at COMMENT. `pr-review --read-in-full FILES|all --how TEXT`
records such a read:

- It says that someone read the named files in full at the head and
  found nothing. `all` names every file of the read's diff; a named file
  outside that diff, or no `HOW`, is refused. A finding from a hand read
  is not recorded this way: it goes on the pull request as a concern by
  hand.
- It lifts the COMMENT of the full-read rule only when it names every
  file the read had in part (every changed file when the result predates
  the marks). The other holds come first: a concern that stands still
  gives REQUEST_CHANGES, and a first read that rests on one of two first
  readers still gives a COMMENT.
- It posts only when it turns the review into an approval; on a pull
  request without the label, on a read with no file in part, or when
  something else still holds, nothing is posted.
- The review names the files and `HOW` under "Read in full by hand at
  this head, with nothing found"; the record keeps them as
  `review.read_by_hand`, and a later review at the head (a refutation
  or a re-read) keeps it. A push starts a new record, so it clears it.
- It freezes nothing: `frozen_files` still come only from the first
  model read's full marks.

**Versions.** The board, the kinds and the judge do not change:
`JUDGE_VERSION`, `ld4`, `sr3`, board b16 and `review_rules` `r4` stay.

**Choices.** Only the in-part hold lifts: the hand read is the full read
the rule asks for, while a concern is a claim about the code that only a
fix or a refutation settles. A first read that rests on one side is not
lifted by a hand read here, so the two-reader rule stays as measured
(ADR-0002, Thirty-Fifth Measurement).

## Amendment (2026-12-04): a read in part queues its own full read

On 2026-12-04, Havne #89, #95 and #98 waited 1 to 4 hours on the
reviewer after their reads came back in part, with no read open: the
full-read rule held each at COMMENT, and only a full read by hand moved
them. `pr-watch` now posts that full read itself:

- When the review at a head is the COMMENT of the full-read rule and the
  read marks how each file was read, the next pass posts one
  `large_diff_read` at that head whose diff is the change to the files
  read in part alone, from the read's own base (the delta base for a
  delta read), listed as `whole` (ADR-0006, amendment "large_diff_read
  ld5"). Its question and instructions say each file is read whole and
  marked `(full)`. The record keeps it as `full_read`: its task, its
  files and when it was posted. One per head: a failed or withdrawn full
  read is not posted again, and a result that predates the marks gets
  none.
- While it is open or claimed, the step is `waiting: full read <task>`
  and the action list gives the move to the worker. The worker pool
  claims it as any `large_diff_read` from `pr-watch`, on the strong model
  for a safety or abi pull request, and its cost counts toward the day's
  budget.
- Once it is answered, `pr-watch` posts the review at the head again with
  the full read's answer merged into the read, as a second first
  reader's is: its findings, numbered from 400, join the read's and hold
  as any finding does under review rules r4, and a file counts as read in
  full when either read it in full. The review's first line names the
  full read and its worker. With every file read in full and nothing else
  holding, the review is an APPROVE once every check at the head passes,
  as after a full read by hand. A file the full read also marks `(part)`
  leaves the COMMENT, now naming only such files, and the move goes to
  the reviewer for `pr-review --read-in-full`.
- A push withdraws a full read still open at the older head, and so does
  a review at the head that no longer holds for files read in part, such
  as a full read by hand posted first.
- It freezes nothing: `frozen_files` still come from the first read's
  own full marks, since the merged read's `partial_any` keeps every file
  that read had in part.

The action list also turns red a reviewer's move 60 minutes old while no
read of that pull request is open, so a pull request parked on the
reviewer shows in `pr-watch-health` and `pr-actions --red`.

**Versions.** `large_diff_read` `ld5` and board b17 (ADR-0006).
`JUDGE_VERSION`, `sr3` and `review_rules` `r4` stay.

**Choices.** The full read is a model's read, so its findings hold as
findings, where a hand read records only that nothing was found; a
concern from it gives the REQUEST_CHANGES a first read would have.
Scoping the diff to the files read in part keeps the read small and
makes the note's marks about those files alone. The reviewer's red waits
for no read to be open, so it never fires while a read is on its way; a
held pull request is the reviewer's move too, so a hold older than an
hour shows red.

## Amendment (2026-12-04): a later read with no blocker dismisses the earlier REQUEST_CHANGES

On 2026-12-04, Havne #86, #89, #95 and #98 showed CHANGES_REQUESTED on
GitHub after later reads at newer heads found no blocker. A
REQUEST_CHANGES stays in force on GitHub until the same account approves
or the review is dismissed, and a COMMENT does neither, so the pull
request's state on GitHub no longer matched the reviews. `pr-watch` now
dismisses such reviews (`tasks/pr_dismiss.py`):

- On each pass over a reviewed head, when the head's review is not a
  REQUEST_CHANGES and rests on a done read at that head that names every
  changed file as read, it takes each REQUEST_CHANGES the records hold at
  any head, a record's review or one it replaced (`earlier`), posted
  before the head's review: one at an older head, or one a later review
  replaced at its own head, such as a blocker refuted by hand. A blocker that stands at the head makes the
  head's review a REQUEST_CHANGES, so nothing is dismissed while one
  stands. A failed read, a re-approval with no read, and a read that
  leaves a changed file unnamed dismiss nothing either.
- It lists the pull request's reviews and dismisses, with
  `PUT .../pulls/{n}/reviews/{id}/dismissals`, each of those that GitHub
  still shows as CHANGES_REQUESTED by the account that posted the head's
  review, with the message "Superseded by review N (EVENT) at <head>, a
  later review that found no blocker standing." It posts no review,
  so a dismissal never approves.
- Once every such review is dismissed, the head's review keeps
  `dismissed` (each id, head and time), and the step does not run again
  for it; a review posted again at the head, as after a full read, runs
  it again. The pass's line ends `(dismissed N, M)`, or `(dismissal
  failed: ...)` when GitHub refuses, and a failure is tried again on the
  next pass. Neither suffix changes whose move the action list gives.
- A REQUEST_CHANGES for refused text (`attribution_reviews`) is not
  dismissed: no read checks that text, and the approval that follows its
  removal clears it on GitHub.

**Versions.** None change: no prompt, kind, judge or review rule is
touched.

**Choices.** A REQUEST_CHANGES replaced at its own head is dismissed too,
under the same rule, since a COMMENT that replaces it (as when a
refutation by hand leaves the review a COMMENT) would otherwise leave it in
force on GitHub until an approval. The account is the one GitHub lists for
the head's review, so a review another account posted is never
dismissed, even when a record holds its id. The step runs on the pass
after the review is posted, not inside `pr-review`, so it also covers
reviews posted by hand and those posted before this change, at the cost of
one pass of delay; it runs before the full-read step, so a pull request
waiting on its full read still loses a stale block. GitHub may refuse a
dismissal on a protected branch to an account not allowed to dismiss
reviews; the refusal stays on the pass's line until that changes.

## Amendment (2026-12-04): CI results pushed to the session that waits on them

A session that pushes a commit waits on its CI by watching it, which
costs its tokens and misses reds, or sits idle until someone looks. The
CI result now comes to the session as a message, from one pass that asks
GitHub nothing while no one waits.

- **The waiter file.** `<records>/pr_watch/<name>.ci_waiters.jsonl`
  holds one JSON object per line: `{"session": <path>, "branch": <name>,
  "sha": <commit>, "run_id": <id>?, "registered_utc": <time>}`.
  `session` is the absolute path of the waiting session's inbox file,
  which `pr-notify-inbox --project <name> --to <path>` writes from that
  session's SessionStart hook (the socket and token of the amendment
  "pull requests pushed to the author's session"); `sha` is the full
  lowercase commit; `run_id`, when given, narrows the wait to that
  workflow run. `python -m tasks ci-wait` checks the fields, stamps
  `registered_utc` and appends the line under the CI lock; the pusher
  runs it right after the push.
- **The pass.** `python -m tasks ci-watch --project <name>`, run every
  minute by a scheduled task, is one pass under `<name>.ci.lock`. With no
  waiter it asks GitHub nothing. Otherwise it asks, for each waited
  branch, `GET actions/runs?branch=<branch>&per_page=100` through `gh`
  with `If-None-Match` set to the ETag of the last answer, kept with
  that answer's runs in `<name>.ci_runs.json`; a 304 reuses the kept
  runs.
- **A result.** A waiter's runs are the newest run of each workflow at
  its commit, the rule the checks use, or its `run_id` alone. Once each
  has completed, the session gets `CI <run ids> <branch>@<sha12>: green`
  when each passed (`success`, `neutral`, `skipped`), else `CI <run ids>
  <branch>@<sha12>: red: <failed jobs>`, naming each finished job of a
  failed run that did not pass, or `run <id> <conclusion>` for a failed
  run with no such job. The waiter then leaves the file, so each result
  goes once.
- **Superseded.** A later line for the same branch at another commit
  drops the earlier one, and so does a run at another commit created
  after every run at the waiter's commit and after it registered;
  neither sends anything. A waiter whose commit has no run yet is not
  dropped by GitHub's runs, since the older commit's run can start after
  the newer push. After 12 hours with no finished run the session gets
  `CI <run ids> <branch>@<sha12>: no finished run in 12 h; no longer
  waited on`, and the waiter is dropped.
- **Routing.** The result goes to the waiter's session unless its inbox
  file is missing (`gone`), was rewritten after the waiter registered
  (`cleared`: the hook rewrites it at every session start, `/clear`
  included), or its pipe is closed (`gone`). Then it goes to the
  project's `notify.inbox_file`, as `for <inbox file name> (<why>):
  <result>`. When that pipe is closed too, the waiter stays for the next
  pass, and one `ci: N unsent, <why>` line is logged each time the
  reason changes.
- **The log.** Each pass appends its lines to `<name>.ci.log`: `sent: `,
  `dropped: `, and `error: ci: ` for a `gh` failure, which keeps the
  waiter and makes the command exit 1.
- **Merge-ready.** `pr-watch-service`'s push to `notify.inbox_file` also
  sends each pull request at the owner's move (approved or re-approved,
  each only with every check at the head green) once, as `#<n> <head8> |
  merge-ready: approved and green | <pass line>`, so the session that
  relays merges needs no sweep of the action list.

`tasks/pr_ci.py` reaches GitHub only through `pr_github.GitHub`
(`branch_runs`, `failed_jobs`) and sessions only through `pr_notify`'s
pipe.

**Versions.** None change: no prompt, kind, judge or review rule is
touched.

**Choices.** The poller is its own command, not a step of
`pr-watch-service`: that pass runs every five minutes, fetches heads and
asks GitHub about every open pull request, so a one-minute cadence would
multiply those calls and hold its lock longer, while `ci-watch` asks
nothing when no one waits and one conditional request per waited branch
otherwise. A session is named by its inbox file, not its socket, since the
hook's rewrite of that file is what tells a new or cleared session from
the one that registered. `ci-wait` appends under the pass's lock, waiting
up to 30 seconds for a running pass, and a pass keeps any line appended
while it ran.

## Amendment (2026-12-04): a second model checks each blocker, review rules r5

Lumo stored 18 blockers in its first 47 board reads, and at least 7 were
false: each quote passed the board's checks, but each claim rested on
code Lumo did not read (ADR-0002, Thirty-Sixth Measurement). A second
reader of another model, given that finding alone, is diverse redundancy
for the one decision that blocks a merge.

**The check.** With `"check_blockers": true` in the project's `pool`
entry, `pr-watch` posts, once a read is done and before its review, one
`second_read` for each new blocker that holds under the review rules,
and again for each blocker a scoped full read adds, before the review is
posted again with it:
the claim, the file and the quote, the read's other changed files the
claim names, and a question saying a reviewer raised it as a blocker.
The task is held for the pool's workers (`workers` plus `*`) at the
read's commit, posted as `pr-<n>`. Its model is the pool's other one: the
strong model for a blocker from the light model, the light model for any
other, a local client's (`stdio`, which names no model) included. Each
check's row goes to `<records>/worker_pool/<name>.checks.jsonl` (task,
the read and finding it checks, the model, the finder's worker and
model, `check_version` `bc1`); the pool claims a `second_read` in that
file whatever its poster, on the model it names, and a line that is not
a check claims nothing. The record keeps `checks` (`wait_minutes`,
`until_utc`, and per blocker its finding, task and model).

**What holds.** A blocker holds only when its check answers `supported`,
whose quote passed the board's checks like any second read's. `refuted`
or `unclear` keeps it as a concern, never dropped: it stands, is carried
to later reads, and can be refuted by hand or by a re-read. A check that
gives no verdict (failed, withdrawn, its item unverified or unanswered,
or never posted) also keeps it as a concern, and the review is then not
an approval: a COMMENT saying the check gave no verdict, unless
`--refuted` or `--confirmed` names that finding. The review body lists
each check under "Blockers checked by a second model", with its task,
verdict and reason; the posted review keeps `checks`.

**The wait.** The review waits for the checks as for two first readers:
up to the pair rule's `wait_minutes`, 60 without one, from when they are
posted. `pr-review` meanwhile returns the read as claimed and posts
nothing. Past the wait, `pr-watch` withdraws each check still open or
claimed ("no answer within the 60-minute wait") and posts. A push
withdraws the checks still open at the older head.

**The replay.** `python -m tasks verify --project <name> <task_id> ...
[--caller verify]` posts the check of each blocker stored in the given
done large diff reads, as the live step would, making a worktree at a
commit no checkout is at (`board-verify-<sha12>`, listed in its output).
A blocker the same caller already checked is skipped. The pool answers
them; the 36th measurement's replay (A) runs the 11 baseline reads this
way.

**Spend.** The pool claims checks like any read, so each check's cost is
in the pool's ledger and under its day cap: past `daily_usd` a
strong-model check waits, and a check the budget holds past the wait
gives no verdict.

**Versions.** `review_rules` `r5`; the question is versioned as
`check_version` `bc1`. The board, the kinds and the judge do not change:
board b17, `sr3`, `ld5` and `JUDGE_VERSION` stay. The pool's prompt
(`wp4`) does not change.

**Choices.** A check with no verdict keeps the blocker as a concern, as
the wait asks, but is never a ground for an approval, so a budget or an
outage that stops checks cannot approve a pull request a blocker held.
Only new blockers are checked: an earlier finding carried into a delta
read was checked, or predates the check, at its own head.
The check sees one finding and the files its claim names, not the whole
diff, so it costs one small read; a blocker whose failure lies in code
its claim does not name is judged without that code.
