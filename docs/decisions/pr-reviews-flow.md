# Pull Request Review Flow

How a pull request becomes a board read and a GitHub review: submit, review, hand checks, re-approval, attribution, the
watch service and the rules that classify a read's findings.

## ADR-0013: Reviews of Pull Requests from the Board

Status: Superseded by ADR-0024 in its full-read cadence, ADR-0026 in how far a refutation reaches, ADR-0028 in the delta rule for the gate full read's blockers, ADR-0034 in a delta read's inputs, a third REQUEST_CHANGES and dismissals, ADR-0035 in the labeled concern hold, ADR-0036 in the checks an approval names and the follow-up rows a review lists, ADR-0054 in a full read by hand lifting the unnamed-files COMMENT, ADR-0062 in what a pass withdraws, and ADR-0095 in a re-approval across a merge of main and of a labeled pull request; the rest stands
Date: 2026-12-02

Havne's agents open topic pull requests to main, and main's ruleset can require one approving review of the last push. A
`large_diff_read` (ADR-0006) reads a change of up to 6,000 lines with every quote checked against the code. This entry
joins a pull request to a task and the checked answer to a GitHub review that follows rules, not the worker's judgment.
An approval means no blocker's quote is in the code, not that the change is correct.

**Submit and review.** Two steps, because the worker answers later: `python -m tasks pr-submit` and `pr-review`.

- Submit reads the pull request's head and base, takes the diff from their merge base to the head, and posts a
  `large_diff_read` at the head. The question is fixed text naming the number; the title and body are the author's text
  and stay out of the task. A change over the kind's cap (6,000 changed lines, 80 files) gets a COMMENT saying so and no
  task, unless the moves cut and its groups of files bring it within the cap (ADR-0102). A closed pull request is refused.
- Review reads the head again and finds the task posted for that head; a head with no task is refused, so a review never
  describes an older push. The event comes from the checked result alone, never from a model's label: a failed task is a
  COMMENT with the failure; a standing blocker is REQUEST_CHANGES with its file, line, quote and claim; a result with no
  item and no note, or one whose note leaves a changed file unnamed (the COMMENT names the files), is a COMMENT;
  anything else is an APPROVE with each concern as a line. A blocker stands only as ADR-0035 and the blocker check below
  say. An unverified item, blocker or concern, is a follow-up row and alone never holds an approval.
- The review is posted with `commit_id` set to the reviewed head, so a later push leaves it on the older commit and the
  ruleset's "approval of the last push" holds. A head already reviewed is not posted again. The body passes the
  project's denylist first; a match posts nothing.
- A record per reviewed head under `<records>/pr_reviews/` keeps the task, head, base, event, review id and the worker
  that claimed the read. A project's `workers` list in `projects.json` limits who may read: any other worker's answer
  posts nothing.

**Identity and boundary.** Every GitHub call runs `gh api` with `GH_TOKEN` set from `LLMORC_GH_TOKEN` in that call's
environment only, so other `gh` commands keep the user's login. The token is a classic one scoped to `public_repo` (a
fine-grained token cannot reach a repository where the account is only a collaborator), never printed or written to a
record; with no token the step refuses. In the dispatcher and pr-watch the account only reviews: nothing it signs opens,
pushes, readies, arms or merges, and pr-watch takes a pull request out of draft and removes a label under the user's own
login (a label's answer comment stays the account's, as review text). The dispatcher never gives `gh` or a job's agent
that token (`LLMORC_GH_TOKEN` is dropped from their environments, and `GH_TOKEN` or `GITHUB_TOKEN` when either holds the
value of that variable or of the stored one; its own process drops it before a prepare or docs command), so job pull requests are opened, edited, armed
and closed under the user's own login. Inside a job no token is read from the stored user environment, `ci-wait --block`
runs as the user's login, and the job's built-in deny rules refuse a command naming the token's variable (one grep inside
the worktree passes), a read of the user registry, `env -i`, `gh pr review`, a `gh api` write on a pull request's reviews
or one built from variables, a web request carrying `gh auth token`, and any touch of the action record. Because GitHub
names the user's login for those actions, the dispatcher records each arm, disarm, open, edit, label and close, and
pr-watch each ready, with the pull request, head and time, under a lock, in `own-actions.jsonl` in the dispatcher's
state folder (`tasks/dispatch_acts.py`), which begins with one begin line. An arm or disarm and its read-back run under
a lock per pull request beside the record, so two dispatcher processes cannot interleave on one pull request; a lock not
taken within 30 seconds means no arm, reported. An arm is recorded before `gh` runs; after `gh` the dispatcher reads GitHub's arm time back onto a confirm line naming the arm. When `gh` fails or times out, the
read-back decides: no arm on GitHub is recorded void, an arm is confirmed, and a failed read leaves the arm live and
unconfirmed. A stale read-back leaves its arm unconfirmed: an arm time more than five minutes before the arm's line, or
one an earlier arm was confirmed at with a disarm between the two confirm lines. An unknown read names its reason:
the record is too young, a live arm has no confirmed time, the void window, or a confirmed arm may still stand. Reading an arm as a person's needs positive, consistent
evidence, and any gap reads as unknown: an arm time equal to a confirmed one is the dispatcher's, so it posts no
owner-armed approval and a safety pull request it arms is disarmed; an arm is unknown with no arm time from GitHub,
within five minutes of when the record began or before it, after any live arm with no confirmed time, within five
minutes of a void arm with none (from its arm line or its void line), with an arm time unlike that of a confirmed arm
with no disarm or void after its confirm line (a disarm written while the arm call ran does not end it), or with a confirm that names no recorded arm, a void one or a second time. So an owner
who disarms a standing dispatcher arm in the web page and arms it again reads as unknown, which fails closed. An arm by hand within five minutes of a failed dispatcher arm is unknown,
not the owner's; only an arm time unlike every confirmed one, with every arm accounted for and every confirmed arm
disarmed, is the owner's. A ready event within five minutes of a recorded ready is not a person's. A missing record, a record whose
first line is not its only begin line, or a line that is not a record (malformed, not UTF-8, or with an id that is not
the record's) and may be the pull request's refuses that pull request's owner-armed approval and leaves its end check
unverified; other pull requests read on. Jobs can write the record, so the owner-armed approval rests on it. A dispatch runner whose code predates
the record arms with no record line, and that arm reads as the owner's once the record is five minutes old, so the
record's code is merged only while no dispatch runner is in flight and the project's dispatch block holds `arm: hold`. A known gap: the Havne lanes' coordination deny rules still have a lane arm with
`GH_TOKEN=$LLMORC_GH_TOKEN gh pr merge --auto`, the one place the account arms; that file is Havne's to change. `tasks/pr_review.py`
joins the network exceptions through `gh` only; the head and base must already be in the project's clone.

**Hand checks.** Each is recorded on the review with its `HOW`, and only makes a review stricter or lifts a hold a
person has decided.

- `pr-review --confirmed N=HOW`: an unverified concern of this read counts as checked. Never a blocker. It replaces a
  COMMENT already posted at the head, never an APPROVE or REQUEST_CHANGES, and posts nothing if the review is still a
  COMMENT.
- `--comment REASON` posts a read that would approve as a COMMENT stating the reason, never lowering a
  REQUEST_CHANGES; a COMMENT record is no base for `pr-reapprove`.
- `--refuted N=HOW`: someone checked a rebuttal at the head by hand. It takes a blocker or concern that holds the review
  under the rules below: a new finding of a full or delta read, or an earlier finding that stands (numbered from 100;
  side B of a first read from 200, a scoped full read's from 400). A follow-up row holds nothing and cannot be refuted,
  nor can an unverified item. One finding is not both confirmed and refuted. A blocker never drops on a model's answer,
  only by hand or `fixed`.
  - A refuted finding no longer holds the review and leaves the record's `standing`, so the next delta read does not
    carry it. The review lists it with `HOW` under its own heading; `review.refuted` keeps `N`, `HOW` and the finding as
    `item` (ADR-0026 carries it to later heads).
  - It replaces a COMMENT, or a REQUEST_CHANGES that only a hold posted, never an APPROVE. A refutation that lifts a
    blocker posts even when a concern keeps the review; refuted concerns alone post nothing while the posted
    REQUEST_CHANGES stands.
- `--read-in-full FILES|all --how TEXT` records that someone read the named files in full at the head and found nothing;
  a finding from such a read goes on the pull request by hand. It lifts the COMMENT of the full-read rule and of an
  unnamed-files note only when it names every file that hold covers (ADR-0054); other holds come first. It posts only
  when it makes the review an APPROVE, and freezes nothing.
- *A read's blocker waits for a hand check* (the 30th measurement put passed blockers under its 60% bar). With
  `hand_check_blockers` (true unless `projects.json` sets it false), `pr-watch` posts no review while a blocker that
  holds after the checks below has no hand check at the head (ADR-0063's record keeps it held): the line is `waiting:
  hand check of N blockers at <head12> (findings ...)`, the reviewer's move. `pr-hand-check-blocker` records one: a held
  finding, `--confirm` or `--refute`, a one-line reason and a quote found verbatim in the file at the head (the
  blocker's by default); it prints the row it wrote and the findings still unchecked. A confirmed blocker holds; a refuted one posts as a concern; the review lists both under
  "Blockers checked by hand". A check counts only at its head and for the same file and quote, so a push voids it. A
  waiting review never becomes an approval, and a review with no blocker posts as before. `pr-hand-check-waiting` lists
  each held blocker with no check.

**Re-approval without a read.** `pr-reapprove` approves a new head when an APPROVE is recorded at the nearest earlier
head the new head descends from and refuses unless that review is an APPROVE. Each pull request without a `safety` or
`abi` label needs one of:

- fix commits: every file the commits since change is a file that approval's concerns name (a hand-confirmed concern's
  file counts), and every status and check passed with at least one run. The review says the commits are taken to
  address the concerns, a file-level check, not a read of the fix. The new record keeps the concern files, so a later
  fix push chains from it.
- a merge of main: the diff against the new merge base is byte-identical to the approved head's diff against its base,
  apart from files main deleted, and every check passed. The review says it is not a full read of the merged tree.

**Checks.** `pr-review --require-checks` posts an APPROVE only once every status and check run at the head passed and at
least one ran; within `--wait` it waits for pending checks and posts nothing when one failed, stays pending or none ran.
A REQUEST_CHANGES or COMMENT does not wait. The approval says how many checks passed and names only the excused ones
(ADR-0036).

- A check run passes only with the conclusion `success`, `neutral` or `skipped`; no check run is excused by its name.
- Within each workflow only the check runs of its newest run count, so a canceled duplicate never holds an older green
  one and a newer failure holds a green one; within those, the newest check run of each app, workflow and name decides.
  A newest run that is unfinished or failed with no check run showing it (queued with no jobs, `startup_failure`) is
  one check named `workflow <name> run <id>`, pending or failed. Of a workflow with a `pull_request` or
  `pull_request_target` run, only those runs count (ADR-0118).
- `unrun_cancels` in `projects.json` lists check name prefixes. A check run so named, concluded `cancelled`, whose job
  has no runner name and no steps, is excused: it counts as neither passed nor failed, and at least one other check
  must have passed.

**Attribution.** A project lists text it refuses in pull requests as `refuse_pr_text` (strings matched in any case: a
tool footer, a co-author trailer, a session link) and `refuse_pr_headings` (matched only against the body's Markdown
heading lines).

- Before an APPROVE and before `pr-reapprove`, the title, body and commit messages are read through gh. A match stops
  the approval and records nothing for that head; a blocker or COMMENT still posts. GitHub listing fewer commits than
  the pull request has stops it too. Commit messages are skipped when the repository's settings show they never reach
  the base (merge and rebase merges off, squash title and message taken from the pull request); unreadable settings
  check them. The record keeps the reason as `attribution_note`.
- `pr-watch` posts one COMMENT naming each matching line and where it is, and posts nothing more while the lines stay
  the same. Every pass checks again, so an edited title is approved on the next pass from the read already done.
- For a head whose review is an APPROVE, each pass checks again; on a match it posts one REQUEST_CHANGES naming each
  line (blocking the merge under the code-owner rule). Once clean and green it approves again from the same read; the
  record keeps later approvals in `attribution_reviews`.

**Classifying a read's findings** (`pr_rules`, `review_rules` `r16`). The verdict still comes from checked items and these rules.

- *Full and delta reads.* A first read is full; a later one is full or delta by ADR-0024. A delta read is the diff from
  the last done read's head plus the findings that stood, each answered `fixed`, `refuted` or `stands`; a `fixed` or
  `refuted` item needs a quote from the file at the new head and a reason that does not hedge, else the finding stands.
  An earlier blocker drops only as `fixed`. A new finding holds when its quote overlaps a line the delta added or
  changed; elsewhere it is a follow-up row. A head that does not descend from the last read's head, or whose commits
  since include a merge, gets a full read. A delta read's inputs are ADR-0034's.
- *Follow-up rows.* A concern is a follow-up row when every quoted line is a comment or prose (no name
  `diff_reader.code_like` accepts and no code punctuation outside a comment), or its file is documentation, a changelog
  or a test-only file (`follow_up_paths` in `projects.json`). On a `safety` or `abi` pull request a concern quoting code
  in a test file (`test_paths`) still holds. Rows post under their own heading (ADR-0036), never hold the review or
  carry into the next read, and go to `<records>/pr_reviews/<repo>.followups.jsonl` for hand labels (ADR-0002).
  Blockers are not reclassified. After a pull request's first posted review every concern is a row too (ADR-0092).
- *Frozen code.* A record keeps `frozen_from`, the head of the first full read that was done and reviewed. A failed
  or withdrawn read, an over-cap change and a result predating the full/part marks (`large_diff_read` before `ld3`)
  freeze nothing. A read with `frozen_from` takes no delta rule: a concern quoting only lines unchanged since then
  stays a concern, as does every finding the other rules leave. M-35 labeled 30 such follow-up rows by hand against
  the code at each head and 7 held, so demoting them lost real concerns (`r17` reverts the demotion; the `frozen
  code` why no longer exists). The delta rule is not restored for these reads.
- *Two first readers.* A `pair` rule in `projects.json` with `"first_read": true` (no `paths` or `labels`) posts each
  pull request's first full read, made while no read at another head was done and reviewed, as a pair; a fresh read
  after a failed or withdrawn one pairs again; later reads stay single. `pr-submit --pair` pairs a full read and refuses
  a delta. The review takes both sides' passed findings: side A's keep their numbers, side B's start at 200. Two
  findings in the same file whose quotes share a line are one: the blocker, else side A's. A file counts as read in
  full, or named, when either side did. The review waits while a side is open or claimed until one has answered and
  `until_utc` (`wait_minutes`, default 60, from the post) passed, then rests on the side that answered, says so and
  withdraws the other; both failed or withdrawn is one failed or withdrawn read. A `safety` or `abi` pull request is
  never approved from one side: a COMMENT says both must
  answer. A push withdraws either side. `frozen_from` is set only from a read both sides answered.
- *The pool's quote check* returns once each item whose quote is not in the file text the model got (prompt `wp6`).
- *Blocker checks.* With `"check_blockers": true` in the project's `pool` entry, `pr-watch` posts, once a read is done
  and before its review, a `second_read` per new blocker that holds (and per blocker a scoped full read adds): the
  claim, file, quote, the read's other changed files the claim names, and a question saying a reviewer raised it, held
  for the pool's workers on the pool's other model (strong for a light model's blocker, light otherwise, light for a
  stdio client). Rows go to `<records>/worker_pool/<name>.checks.jsonl` (`check_version` `bc1`); the record keeps
  `checks`. A blocker holds only when its check answers `supported` with a quote that passed. `refuted`, `unclear` or no
  verdict (failed, withdrawn, unverified, unanswered, never posted) keeps it as a concern, carried and refutable, and no
  verdict also forbids an approval: a COMMENT saying so unless `--refuted` or `--confirmed` names it. The review waits
  as for a pair, then withdraws open checks, and lists each under "Blockers checked by a second model". Only new
  blockers are checked; checks count toward the pool's spend, and past the day cap a strong check may give no verdict.
- *A re-read on the author's reply.* When the review at the head is a COMMENT or REQUEST_CHANGES from a done read with
  no standing blocker and at least one holding concern, and the author account has posted a reply after the head's
  first review that no earlier re-read took, `pr-watch` posts a `second_read` (`sr4`) of those concerns with every new
  reply, fenced as data; a reply set over 20 replies or 20,000 characters gets none. At most two re-reads run per head,
  then the reviewer gets the reply. A read in part of a `safety` or `abi` pull request gets none. A concern drops only when the re-read's item for it passed the board's checks with verdict `refuted`;
  `supported`, `unclear` or unverified keeps it. No blocker is sent. The review posts at the head whatever the outcome,
  listing each dropped concern and each that stands; drops are `review.refuted` with `by` naming the re-read, and go to
  `<records>/pr_reviews/<repo>.refutations.jsonl` for hand checks (ADR-0002). A re-read that fails or is withdrawn posts
  nothing and counts toward the two. Only a checked quote decides.
- *A read in part queues its own full read.* When the head's review is the COMMENT of the full-read rule and the read
  marks how each file was read, the next pass posts one `large_diff_read` (`ld5` and later) of the change to the files
  read in part alone, from the read's own base; the record keeps it as `full_read`. One per head: a failed or withdrawn
  one is not posted again, and a result without marks gets none. The pool claims it on the strong model for a `safety`
  or `abi` pull request. Once answered, the review posts again with its findings (numbered from 400) merged, and a file
  counts as read in full when either read it so. With every file full and nothing else holding, it approves once checks
  pass; a file the full read also marks `(part)` leaves the COMMENT naming only those, and the move goes to the
  reviewer for `--read-in-full`. A push withdraws an open full read, and so does a review that no longer holds for
  files in part. It freezes nothing.
- *Fresh reads.* `pr-submit --fresh` replaces a read at the head that failed or was withdrawn before any review was
  posted, or that is done but cannot approve for a reason the read's answer decides (a blocker's check gave no
  verdict, a quote not checked, a changed file left unnamed, no sign the diff was read; a label hold is not one). A head
  takes two at most; `pr-watch` submits them. Only after two does a failed or unanswered read post its COMMENT, and a
  withdrawn one stays stopped. A claim that expires with no answer reopens (ADR-0022) rather than failing.
- *A COMMENT over a standing block.* When the head's review is a COMMENT (not an escalated one, ADR-0034) and an
  earlier REQUEST_CHANGES of the account that no record shows dismissed still blocks the merge, the pass sends the
  project's notify inbox one line, once per head: `#N <head8> | a COMMENT stands at this head and the REQUEST_CHANGES
  at <head8> still blocks the merge`. A failed send is retried.

**Dismissing a stale block** (`tasks/pr_dismiss.py`, ADR-0034 limits which reviews). On each pass over a reviewed head
whose review is not a REQUEST_CHANGES and rests on a done read at that head naming every changed file as read, the pass
dismisses each REQUEST_CHANGES the records hold posted before the head's review and still CHANGES_REQUESTED on GitHub
by the same account, with the message "Superseded by review N (EVENT) at <head>, a later review that found no blocker
standing." A dismissal never approves. A failed read, a re-approval with no read and a read leaving a file unnamed
dismiss nothing, nor does a read that, after its checks, hand checks and kept refutations, still holds a blocker or a
blocker whose second-model check gave no verdict (kept as a concern, never cleared), nor does an `attribution_reviews` block. A failed dismissal is retried next pass.
That read is weighed under the safety or abi labels the record holds and those the posted review read under, so a
label added after the read keeps the blockers it holds.

**The watch.** `pr-watch --project <name> [--once]` takes the next safe step per open pull request and prints one line
each. It skips drafts unless `--drafts`, and the pull requests held with `pr-hold`. Steps: a head with no record gets its
open reads at older heads withdrawn (held or draft included, ADR-0062), then `pr-reapprove` when it qualifies and every
check passed, else `pr-submit` (once settled, ADR-0024); a finished read gets `pr-review --require-checks` once each
blocker has its hand check; an open read, pending checks, an unfetched head or an already-reviewed head gets a line and
nothing else. It never posts an APPROVE on a failed, pending or missing check, a failed or unanswered read, and never
fetches. Each pass then lists the project's open tasks oldest first as `waiting:` lines; a failed listing is a pass
error.

**The service.** `pr-watch-service --project <name>` runs one pass and exits, for the operating system's scheduler every
five minutes. A pass fetches the open pull requests' heads and bases the clone lacks by commit id over https with no
credentials (a public repository; a private one fails each pass), then runs `pr-watch`. One pass runs at a time under an
operating-system lock; a pass that finds it held exits 0.

- `<name>.log` takes each pass's lines and `<name>.health.json` the last pass's result and the token's expiry. The
  token is read from `LLMORC_GH_TOKEN`, on Windows also from the stored environment; every written line replaces it and
  anything shaped like a GitHub token with `[token]`.
- `pr-watch-health --project <name>` prints the health file and exits 1, naming each problem: no good pass, the last
  good pass older than 20 minutes, three failed in a row, the token missing, rejected or expiring within seven days, or
  a red action item; on Windows `scripts/pr_watch_alert.ps1` shows them as a notification. Havne's merges need this
  machine and a valid token; break-glass covers an outage.
- A pass writes `running` and `step_at` into the health file (ADR-0106); a crash leaves them. A pass is running (the
  process lives and logged a step, or started, within `--silent-minutes`, 20; a problem past `--running-minutes`, 90),
  silent (it lives and has not) or stalled (no live process, no pass finished within `--stale-minutes`). A stall or a
  silent pass gets `schtasks /End`, then `/Run`, on the project's `watch_task` (reported only when unset or off
  Windows) once, with a `stall: ` log line and one to `notify.inbox_file`. The process id is never signaled.

**The action list.** Each pass rewrites `<name>.actions.json`: one item per open pull request (head, whose move, what it
needs, since when), then one per open pull request read (ADR-0021). Moves: `author` (answer a COMMENT
or REQUEST_CHANGES, fix failed checks, remove refused text, mark a draft ready), `worker` (claim and answer a read),
`reviewer` (a hold, a failed read, an unfetched head, an unknown line), `owner` (merge an approved head with no
auto-merge set, ADR-0034, or decide labeled concerns, ADR-0035), `checks` (also an approved head with auto-merge set).
An item turns red at an author's or reviewer's move 60 minutes old (a reviewer's only while no read of that pull
request is open) or a read unclaimed 10 minutes (a split part's lease, ADR-0096); the pass that sees it turn logs one
`red: ` line, once per item and since.

**Pushing to a session.** A project's `notify` entry names `{"inbox_file": <path>}`, written by `python -m tasks
pr-notify-inbox` from a session's start hook with its `CLAUDE_CODE_MESSAGING_SOCKET` and `CLAUDE_CODE_MESSAGING_TOKEN`.
After each pass, `pr-watch-service` sends each pull request item at move `author` once, over one connection to that
socket (a named pipe on Windows, a Unix socket elsewhere): an auth line, then one user message per item, `#<n> <head8> |
<need> | <pass line>`. A missing file or closed pipe sends nothing and keeps the items; it is no pass error. The socket
is local IPC, not a network exception; the protocol is undocumented past the auth line, and a test pins the bytes
against the agent CLI's format. A pull request at the owner's move (approved or re-approved, every check green) is also
sent once as `#<n> <head8> | merge-ready: approved and green | <pass line>`. A pull request that left the open list since the last pass and merged is told once, keyed by number and merge sha, as `merged: #<n> at <sha8>` to the project's inbox, with a copy to the session registered on its branch (`tasks/pr_merged.py`; the first pass with no saved open list tells nothing).

**CI results to the waiting session** (`tasks/pr_ci.py`, through `pr_github.GitHub`).

- `python -m tasks ci-wait` records a waiter (session inbox file, branch, sha, optional run id) right after the push.
  `ci-watch --project <name>`, run every minute by a scheduled task and skipped while webhook events cover it
  (ADR-0085), is one pass under a lock, then main's pass (ADR-0082). With no waiter it asks GitHub nothing; a waiter's
  runs are the newest of each workflow at its commit, or its `run_id` alone. Once each has completed it sends
  `CI <run ids> <branch>@<sha12>: green` or `: red: <failed jobs>` (`run <id> <conclusion>` for a failed run with no
  failed job), and the waiter leaves, so each result goes once. A failed run whose jobs were all canceled is told once
  as not judged and waited on (stale after 12 hours), red as `jobs canceled twice` when a rerun's attempt does the
  same. A red whose failed jobs are all infra is first rerun as ADR-0082 says; the waiter stays, and a red result reads
  `: red after one infra rerun: <jobs>`.
- A later line for the same branch at another commit drops the earlier, as does a run at another commit created after
  the waiter registered. After 12 hours with no finished run the session gets `CI <run ids> <branch>@<sha12>: no
  finished run in 12 h; no longer waited on`.
- The result goes to the waiter's session unless its inbox file is missing, was rewritten after the waiter registered
  (a session start or `/clear`) or its pipe is closed; then to the inbox of the lane holding the branch (ADR-0134),
  else the project's `notify.inbox_file` as `for <inbox file name> (<why>): <result>`. If that pipe is closed too, the
  waiter stays. A `gh` failure keeps the waiter and exits 1. Each result its own session took is also copied to the
  project's inbox, and a copy no pipe takes is retried (ADR-0082).

**Versions.** `review_rules` `r16`; blocker checks `bc1`; `second_read` `sr4`; `large_diff_read` `ld15` (ADR-0117,
ADR-0137; the board keeps earlier instructions for reads in flight); the pool's prompt `wp9`. No rule here changes
`JUDGE_VERSION`.

## ADR-0165: A Coordinator Clears a Review Hold It Refuted by Hand, at One Head

Status: Accepted
Date: 2026-12-22

A posted review's item can hold a pull request after a hand check shows the claim wrong. `pr-hand-check-blocker` refuses it, because that command takes only a blocker pr-watch holds for a hand check (ADR-0013), and `pr-decide` is the owner's lasting rule (ADR-0158), so the coordinator had no way to clear it short of the owner.

- **The command.** `python -m tasks pr-hold-clear --project <p> --pr <n> --item <n> --reason "<one line>" --quote "<text>" [--file <path>]` takes an item by its number in `agent_tools review`. It must hold at the pull request's head. The quote must be found verbatim in the file at that head, the item's own file by default.
- **The record.** `<records>/pr_cleared/<repo>_pr<n>.json` keeps the item's file and quote, the head it was read at, the reason, the refuting quote and file, and the time. The item reads as `cleared`; every consumer that counts holds (`agent_tools review`, the brief, a dispatcher job's held items) skips it.
- **One head.** The row applies only while the head equals the recorded one. A new head reads the item as holding again, with no command, so a fix that touches the file is checked afresh.
- **Not the owner's rule.** Nothing is written to the project's decided rules and nothing is posted to GitHub. `pr-decide` stays the owner's command.
- **Not a watcher blocker.** An item of severity blocker is refused with a pointer to `pr-hand-check-blocker`; only the holds pr-watch did not post as blockers clear this way.
- **Safety stays the owner's.** A pull request carrying the project's `coordination.safety_label`, or changing a file that matches its `safety_globs` (the test dispatch uses), is refused, and a pull request that cannot be read clears nothing, so this command never makes a safety pull request mergeable; the loop lands the others and leaves those to the owner.
- **Versions.** No prompt, judge or evidence check changes; `PROMPT_VERSION` and `JUDGE_VERSION` stay.

## Shadow Copies in Health and Their Age

Follows the shadow copies of [ADR-0056](pr-reviews.md). The health digest lists shadow copies apart from the
reads (count, oldest, the stdio route's hourly cap state) and never warns for one or names the pool
fix: a copy is no stale read the pool may take. An open copy older than the project's
`shadow_minutes` (default 360) is withdrawn by pr-watch with its age as the reason, so a route held
at its cap cannot queue copies without end; a claimed copy stays with its reader.