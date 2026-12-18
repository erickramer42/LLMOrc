# Pull Request Review Flow

How a pull request becomes a board read and a GitHub review: submit, review, hand checks, re-approval, attribution, the
watch service and the rules that classify a read's findings.

## ADR-0013: Reviews of Pull Requests from the Board

Status: Superseded by ADR-0024 in its full-read cadence, ADR-0026 in how far a refutation reaches, ADR-0028 in the delta rule for the gate full read's blockers, ADR-0034 in a delta read's inputs, a third REQUEST_CHANGES and dismissals, ADR-0035 in the labeled concern hold, ADR-0036 in the checks an approval names and the follow-up rows a review lists, ADR-0054 in a full read by hand lifting the unnamed-files COMMENT, ADR-0062 in what a pass withdraws, and ADR-0095 in a re-approval across a merge of main and of a labeled pull request; the rest stands
Date: 2026-12-02

Havne's agents open topic pull requests to main, and main's ruleset can require one approving review of the last push. A
`large_diff_read` (ADR-0006) reads a change of up to 6,000 lines with every quote checked against the code. This entry
joins a pull request to a task and the checked answer to a GitHub review that follows rules, not the worker's judgment.
An approval means no blocker's quote is in the code, not that the change is correct; a note saying the diff was read is
a claim, not a proof.

**Submit and review.** Two steps, because the worker pulls work and answers later: `python -m tasks pr-submit` and `pr-review`.

- Submit reads the pull request's head and base, takes the diff from their merge base to the head, and posts a
  `large_diff_read` at the head. The question is fixed text naming the number; the title and body are the author's text
  and stay out of the task. A change over the kind's cap (6,000 changed lines, 80 files) gets a COMMENT saying so and no
  task. A closed pull request is refused.
- Review reads the head again and finds the task posted for that head; a head with no task is refused, so a review never
  describes an older push. The event comes from the checked result alone, never from a model's label: a failed task is a
  COMMENT with the failure; a standing blocker is REQUEST_CHANGES with its file, line, quote and claim; a result with no
  item and no note, or one whose note leaves a changed file unnamed (the COMMENT names the files), is a COMMENT;
  anything else is an APPROVE with each concern as a line. A blocker stands only as ADR-0035 and the blocker check below
  say. An unverified item, blocker or concern, is a follow-up row and alone never holds an approval.
- The review is posted with `commit_id` set to the reviewed head, so a later push leaves it on the older commit and the
  ruleset's "approval of the last push" holds. A head already reviewed is not posted again. The body passes the
  project's denylist first; a match posts nothing.
- A record per reviewed head under `<records>/pr_reviews/` keeps the task id, head, base, event and review id, and the
  worker that claimed the read (a stdio worker is named a local MCP client). A project's `workers` list in
  `projects.json` limits who may read: any other worker's answer posts nothing. With no list every worker counts.
- The project's repository is its `github` entry (`owner/name`).

**Identity and boundary.** Every GitHub call runs `gh api` with `GH_TOKEN` set from `LLMORC_GH_TOKEN` in that call's
environment only, so other `gh` commands keep the user's login. The token is a classic one scoped to `public_repo` (a
fine-grained token cannot reach a repository where the account is only a collaborator). With no token the step refuses.
The token is never printed or written to a record. The account only reviews: nothing here merges or pushes.
`tasks/pr_review.py` joins the network exceptions beside `eval_harness/raw_call.py` and `mcp_server/`, through `gh`
only; git stays local, and the head and base must already be in the project's clone.

**Hand checks.** Each is recorded on the review with its `HOW`, and only makes a review stricter or lifts a hold a
person has decided.

- `pr-review --confirmed N=HOW`: an unverified concern of this read counts as checked. Never a blocker. It replaces a
  COMMENT already posted at the head (the record keeps the earlier review), never an APPROVE or REQUEST_CHANGES, and
  posts nothing if the review is still a COMMENT.
- `--comment REASON` posts a read that would approve as a COMMENT stating the reason; it never lowers a REQUEST_CHANGES.
  A COMMENT record is no base for `pr-reapprove`.
- `--refuted N=HOW`: someone checked a rebuttal at the head by hand. It takes a blocker or concern that holds the review
  under the rules below: a new finding of a full or delta read, or an earlier finding that stands (numbered from 100, in
  the order of `earlier_findings`; side B of a first read from 200, a scoped full read's from 400). A follow-up row
  holds nothing and cannot be refuted, nor can an unverified item. One finding is not both confirmed and refuted. A
  blocker never drops on a model's answer, only by hand or `fixed`.
  - A refuted finding no longer holds the review and leaves the record's `standing`, so the next delta read does not
    carry it. The review lists it with `HOW` under its own heading; `review.refuted` keeps `N`, `HOW` and the finding as
    `item` (ADR-0026 carries it to later heads). The earlier review moves to `earlier`.
  - It replaces a COMMENT, or a REQUEST_CHANGES that only a hold posted, never an APPROVE. A refutation that lifts a
    blocker posts even when a concern keeps the review; refuted concerns alone post nothing while the posted
    REQUEST_CHANGES stands.
- `--read-in-full FILES|all --how TEXT` records that someone read the named files in full at the head and found nothing;
  a finding from such a read goes on the pull request by hand. It lifts the COMMENT of the full-read rule and of an
  unnamed-files note only when it names every file that hold covers (ADR-0054); other holds come first. It posts only
  when it makes the review an APPROVE, names the files and `HOW`, and is kept as `review.read_by_hand` through later
  reviews at the head. It freezes nothing.
- *A read's blocker waits for a hand check* (the 30th measurement put passed blockers under its 60% bar). With
  `hand_check_blockers` (true unless `projects.json` sets it false), `pr-watch` posts no review while a blocker that holds
  after the checks below has no hand check at the head: the head's `<repo>_pr<n>_<head12>.hand_check.json` (ADR-0063's
  record) keeps it held, and the line is `waiting: hand check of N blockers at <head12> (findings ...)`, the reviewer's
  move. `pr-hand-check-blocker` records one: a held finding, `--confirm` or `--refute`, a one-line reason and a quote
  found verbatim in the file at the head (the blocker's by default). A confirmed blocker holds; a refuted one posts as a
  concern; the review lists both under "Blockers checked by hand" and keeps `review.hand_checks`. A check counts only at
  its head and for the same file and quote, so a push voids it. A waiting review never becomes an approval, and a review
  with no blocker posts as before. `pr-hand-check-waiting` lists each held blocker with no check, from the action list.

**Re-approval without a read.** `pr-reapprove` approves a new head when an APPROVE is recorded at the nearest earlier
head the new head descends from (counted in commits, since posting times tie) and refuses unless that review is an
APPROVE. Each pull request without a `safety` or `abi` label needs one of:

- fix commits: every file the commits since change is a file that approval's concerns name (a hand-confirmed concern's
  file counts), and every status and check passed with at least one run. The review says the commits are taken to
  address the concerns, a file-level check, not a read of the fix. The new record keeps the concern files so a later fix
  push chains from it.
- a merge of main: the diff against the new merge base is byte-identical to the approved head's diff against its base,
  apart from files main deleted, and every check passed. The review says it is not a full read of the merged tree.

**Checks.** `pr-review --require-checks` posts an APPROVE only once every status and check run at the head passed and at
least one ran; within `--wait` it waits for pending checks and posts nothing when one failed, stays pending or none ran.
A REQUEST_CHANGES or COMMENT does not wait. The approval says every check passed and how many, and names only the
excused ones (ADR-0036).

- A check run passes only with the conclusion `success`, `neutral` or `skipped`; every other conclusion fails. No check
  run is excused by its name.
- Check runs are read page by page until a page holds fewer than 100 or `total_count` is reached; fewer listed than
  counted is an error. The head's workflow runs are listed, and within each workflow only the check runs of its newest
  run count (latest `created_at`, then highest `run_attempt`, then highest id; no `created_at` is newest), so a canceled
  duplicate never holds an older green one and a newer failure holds a green one. Within those, the newest check run of
  each app, workflow and name decides; a suite no workflow run names is never merged. A newest run that is unfinished or
  failed with no check run showing it (queued with no jobs, `startup_failure`) is one check named `workflow <name> run
  <id>`, pending or failed. Of a workflow with a `pull_request` or `pull_request_target` run, only those runs count (ADR-0118).
- `unrun_cancels` in `projects.json` lists check name prefixes. A GitHub Actions check run so named, concluded
  `cancelled`, whose job has no runner name and no steps, is excused: it counts as neither passed nor failed, and at
  least one other check must have passed.

**Attribution.** A project lists text it refuses in pull requests as `refuse_pr_text` (strings matched in any case: a
tool footer, a co-author trailer, a session link) and `refuse_pr_headings` (matched only against the body's Markdown
heading lines, so "owner" refuses a heading, not CODEOWNERS).

- Before an APPROVE and before `pr-reapprove`, the title, body and commit messages are read through gh. A match stops
  the approval and records nothing for that head; a blocker or COMMENT still posts. GitHub listing fewer commits than
  the pull request has stops it too.
- Commit messages are skipped when the repository's settings show they never reach the base: `allow_merge_commit` and
  `allow_rebase_merge` false, `squash_merge_commit_title` `PR_TITLE`, `squash_merge_commit_message` `PR_BODY` or
  `BLANK`. Unreadable settings check them. The record keeps the reason as `attribution_note`, and the pass line for an
  approval ends with it.
- `pr-watch` posts one COMMENT naming each matching line and where it is, keeps a digest in
  `<records>/pr_attribution.json`, and posts nothing more while the lines stay the same. Every pass checks again, so an
  edited title is approved on the next pass from the read already done.
- For a head whose review is an APPROVE, each pass checks again; on a match it posts one REQUEST_CHANGES naming each
  line (blocking the merge under the code-owner rule). Once clean and green it approves again from the same read. The
  record keeps the first approval as `review`, later ones in `attribution_reviews`, and the open match as
  `attribution_hold`.

**Classifying a read's findings** (`pr_rules`, `review_rules` `r16`). The verdict still comes from checked items and these rules.

- *Full and delta reads.* A first read is full; a later one is full or delta by ADR-0024. A delta read is the diff from
  the last done read's head plus the findings that stood, each answered `fixed`, `refuted` or `stands`; a `fixed` or
  `refuted` item needs a quote from the file at the new head and a reason that does not hedge, and an earlier finding
  with no passed such item stands. An earlier blocker drops only as `fixed`. A new finding holds when its quote overlaps
  a line the delta added or changed; elsewhere it is a follow-up row. A head that does not descend from the last read's
  head, or whose commits since include a merge, gets a full read. A delta read's inputs are ADR-0034's.
- *Follow-up rows.* A concern is a follow-up row when every quoted line is a comment or prose (no name
  `diff_reader.code_like` accepts and no code punctuation outside a comment), or its file is documentation, a changelog
  or a test-only file (`follow_up_paths` in `projects.json`, by default `docs/**`, `**/*.md`, `CHANGELOG*`, `tests/**`,
  `test/**`). On a `safety` or `abi` pull request a concern quoting code in a test file (`test_paths`, default
  `tests/**`, `test/**`) still holds. Rows post under their own heading (ADR-0036), never hold the review or carry into
  the next read, and go to `<records>/pr_reviews/<repo>.followups.jsonl` for hand labels (ADR-0002). Blockers are not
  reclassified. After a pull request's first posted review every concern is a row too (ADR-0092).
- *Frozen code.* A record keeps `frozen_from`, the head of the first full read that was done and reviewed, with
  `frozen_files` (changed and marked read in full) and `frozen_partial`. A failed or withdrawn read, an over-cap change
  and a result predating the full/part marks (`large_diff_read` before `ld3`) freeze nothing. For a read with
  `frozen_from`, a concern in a frozen file whose quote sits only in lines unchanged since then is a follow-up row whose
  why starts `frozen code`; a blocker there still holds, and so does a concern in any other file and any finding in
  changed code or whose quote cannot be located. Frozen code replaces the delta rule. If git cannot diff from
  `frozen_from`, everything holds. A blocker never becomes a row by where it sits.
- *Two first readers.* A `pair` rule in `projects.json` with `"first_read": true` (no `paths` or `labels`) posts each
  pull request's first full read, made while no read at another head was done and reviewed, as a pair; a fresh read
  after a failed or withdrawn one pairs again; later reads stay single. `pr-submit --pair` pairs a full read and refuses
  a delta. The record keeps `pair_task` and `first_readers` (`wait_minutes`, default 60, `until_utc`). The review takes
  both sides' passed findings: side A's keep their numbers, side B's start at 200. Two findings in the same file whose
  quotes share a line (or one holds the other with whitespace collapsed) are one: the blocker, else side A's, with
  `sides` and `also`. A file counts as read in full, or named, when either side did. The review waits while a side is
  open or claimed until one has answered and `until_utc` passed (from the post, not the claim), then rests on the side
  that answered, says so and withdraws the other. Both failed or withdrawn is one failed or withdrawn read. A `safety`
  or `abi` pull request is never approved from one side: a COMMENT says both must answer. A push withdraws either side.
  `frozen_from` freezes a file only when both sides marked it full.
- *The pool's quote check.* Before it answers, the worker pool checks each item's quote against the file text it gave
  the model and returns those it cannot find once, naming each (prompt `wp6`).
- *Blocker checks.* With `"check_blockers": true` in the project's `pool` entry, `pr-watch` posts, once a read is done
  and before its review, a `second_read` per new blocker that holds (and per blocker a scoped full read adds): the
  claim, file, quote, the read's other changed files the claim names, and a question saying a reviewer raised it, held
  for the pool's workers at the read's commit as `pr-<n>`, on the pool's other model (strong for a light model's
  blocker, light otherwise, light for a stdio client). Rows go to `<records>/worker_pool/<name>.checks.jsonl`
  (`check_version` `bc1`); the record keeps `checks`. A blocker holds only when its check answers `supported` with a
  quote that passed. `refuted`, `unclear` or no verdict (failed, withdrawn, unverified, unanswered, never posted) keeps
  it as a concern, carried and refutable, and no verdict also forbids an approval: a COMMENT saying so unless
  `--refuted` or `--confirmed` names it. The review waits as for a pair (60 minutes by default), then withdraws open
  checks. The review lists each under "Blockers checked by a second model". Only new blockers are checked. Checks count
  toward the pool's spend; past the day cap a strong check waits and may give no verdict. `python -m tasks verify
  --project <name> <task_id> ... [--caller verify]` replays the check for blockers of done reads in a worktree at a
  commit no checkout is at (`board-verify-<sha12>`), skipping those the caller already checked.
- *A re-read on the author's reply.* When the review at the head is a COMMENT or REQUEST_CHANGES from a done read with
  no standing blocker and at least one holding concern, and the author account has posted a reply (pull request comment,
  review comment or review body) after the head's first review that no earlier re-read took, `pr-watch` posts a
  `second_read` (`sr4`) of those concerns with every new reply, fenced as data behind a mark hashed from its text; a
  reply set over 20 replies or 20,000 characters gets none. At most two re-reads run per head; after that the action
  list gives the reply to the reviewer. A read in part of a `safety` or `abi` pull request gets none. A concern drops
  only when the re-read's item for it passed the board's checks with verdict `refuted`; `supported`, `unclear` or
  unverified keeps it. No blocker is sent. The review posts at the head whatever the outcome, listing each dropped
  concern and each that stands; drops are `review.refuted` with `by` naming the re-read, and go to
  `<records>/pr_reviews/<repo>.refutations.jsonl` for hand checks (ADR-0002). A re-read that fails or is withdrawn posts
  nothing and counts toward the two. A reply never decides anything; only a checked quote does.
- *A read in part queues its own full read.* When the head's review is the COMMENT of the full-read rule and the read
  marks how each file was read, the next pass posts one `large_diff_read` (`ld5` and later) of the change to the files
  read in part alone, from the read's own base, each listed `whole`; the record keeps it as `full_read`. One per head: a
  failed or withdrawn one is not posted again, and a result without marks gets none. While open, the step is `waiting:
  full read <task>` and the move is the worker's; the pool claims it on the strong model for a `safety` or `abi` pull
  request. Once answered, the review posts again with its findings (numbered from 400) merged, holding as any finding
  does, and a file counts as read in full when either read it so. With every file full and nothing else holding, it
  approves once checks pass; a file the full read also marks `(part)` leaves the COMMENT naming only those, and the move
  goes to the reviewer for `--read-in-full`. A push withdraws an open full read, and so does a review that no longer
  holds for files in part. It freezes nothing.
- *Fresh reads.* `pr-submit --fresh` replaces a read at the head that failed or was withdrawn before any review was
  posted, or that is done but cannot approve for a reason the read's answer decides (a blocker's check gave no
  verdict, a quote not checked, a changed file left unnamed, no sign the diff was read: `pr_review.unanswered`; a
  label hold is not one). The record keeps each replaced read in `earlier_reads` with the reason. A head takes two at
  most; `pr-watch` submits them (`submitted: read <task>, replacing <task> (failed)`, or `(done, not approvable)`).
  Only after two does a failed or unanswered read post its COMMENT, and a withdrawn one stays stopped. A claim that
  expires with no answer reopens (ADR-0022) rather than failing.
- *A COMMENT over a standing block.* When the head's review is a COMMENT (not an escalated one, ADR-0034) and an
  earlier REQUEST_CHANGES of the account that no record shows dismissed still blocks the merge, the pass sends the
  project's notify inbox one line, once per head (`<records>/pr_watch/<project>.noted.json`): `#N <head8> | a COMMENT
  stands at this head and the REQUEST_CHANGES at <head8> still blocks the merge`. A failed send is tried again next pass.

**Dismissing a stale block** (`tasks/pr_dismiss.py`, ADR-0034 limits which reviews). On each pass over a reviewed head
whose review is not a REQUEST_CHANGES and rests on a done read at that head naming every changed file as read, the pass
dismisses each REQUEST_CHANGES the records hold (a record's review or one it replaced) posted before the head's review
and still CHANGES_REQUESTED on GitHub by the account that posted the head's review, with `PUT
.../pulls/{n}/reviews/{id}/dismissals` and the message "Superseded by review N (EVENT) at <head>, a later review that
found no blocker standing." It posts no review, so a dismissal never approves. A failed read, a re-approval with no read
and a read leaving a file unnamed dismiss nothing, nor does an `attribution_reviews` block. The record keeps
`dismissed`; the pass line ends `(dismissed N, M)` or `(dismissal failed: ...)`, retried next pass (GitHub may refuse
one on a protected branch). The step runs on the pass after the post.

**The watch.** `pr-watch --project <name> [--once]` takes the next safe step per open pull request and prints one line
each; without `--once` it repeats every `--every` seconds. It skips drafts unless `--drafts`, and the pull requests held
in `<records>/pr_holds.json` (git-ignored, each with a reason, kept by `pr-hold`). Steps: a head with no record gets its
open reads at older heads withdrawn (held or draft included, ADR-0062), then `pr-reapprove` when it qualifies and every
check passed, else `pr-submit` (once settled, ADR-0024); a finished read gets `pr-review --require-checks` once each
blocker has its hand check; an open read, pending checks, an unfetched head or an already-reviewed head gets a line and
nothing else. It never posts an APPROVE on a failed, pending or missing check, a failed or unanswered read, and never
fetches. Each pass then lists the project's open tasks oldest first as `waiting:` lines and `last_pass.waiting_reads`
in the health file (task, pull request from a `pr-<n>` poster, poster, head, pair side, held-for patterns); a failed
listing is a pass error.

**The service.** `pr-watch-service --project <name>` runs one pass and exits, for the operating system's scheduler every
five minutes. A pass fetches the open pull requests' heads and bases the clone lacks by commit id over https with no
credentials (a public repository; a private one fails each pass), then runs `pr-watch`.

- One pass at a time: an operating-system lock on `<records>/pr_watch/<name>.lock`; a pass that finds it held exits 0.
- `<name>.log` takes each pass's lines (rotated at 1 MB, five kept) and `<name>.health.json` the last pass's times,
  result (`ok`, `error`, `token_missing`, `token_rejected`), actions and errors, the last good pass, the failed passes
  in a row, and the token's expiry (`github-authentication-token-expiration`). The token is read from `LLMORC_GH_TOKEN`,
  on Windows also from the stored user or machine environment; every written line replaces it and anything shaped like
  a GitHub token with `[token]`.
- `pr-watch-health --project <name>` prints the health file and exits 1, naming each problem: no good pass, the last
  good pass older than 20 minutes, three failed in a row, the token missing or rejected (HTTP 401, or 403 other than a
  rate limit), the token expiring within seven days, or a red action item. On Windows `scripts/pr_watch_alert.ps1` shows
  these as a desktop notification. Havne's merges need this machine and a valid token; break-glass covers an outage.
- A pass writes `running` (process id, start) into the health file as it takes the lock and `step_at` as each step's
  lines reach the log (ADR-0106); its final health drops it and a crash leaves it. `pr-watch-health` prints `pass`
  as ok; running (the process lives and logged a step, or started, within `--silent-minutes`, 20: no stale-pass
  problem, a problem past `--running-minutes`, 90); silent (it lives and has not); or stalled (no live process, no
  pass finished within `--stale-minutes`). A stall or a silent pass gets `schtasks /End`, then `/Run`, on the
  project's `watch_task` (unset, or off Windows: reported only) once, keyed by the last finished pass or the silent
  pass's start in `<name>.stall.json`, with a `stall: ` log line and one to `notify.inbox_file`. The process id is read, never signaled.

**The action list.** Each pass rewrites `<name>.actions.json`: one item per open pull request (head, whose move, what it
needs, the pass's line, since when), then one per open pull request read (ADR-0021). Moves: `author` (answer a COMMENT
or REQUEST_CHANGES, fix failed checks, remove refused text, mark a draft ready), `worker` (claim and answer a read),
`reviewer` (a hold, a failed read, an unfetched head, an unknown line), `owner` (merge an approved head with no
auto-merge set, ADR-0034, or decide labeled concerns, ADR-0035), `checks` (also an approved head with auto-merge set).
Since is when the head and move were first seen together or the answered review was posted; a pass that reaches no pull
request, or errors for one, keeps the earlier item. An item turns red at an author's move 60 minutes old (a draft's
included), a reviewer's move 60 minutes old while no read of that pull request is open (a hold older than an hour shows
red), or a read unclaimed 10 minutes (a split part's red_after is the lease its read may idle before the pool takes it,
ADR-0096: no part claimed or answered); the pass that sees it turn logs one `red: ` line (`last_pass.turned_red`), once
per item and since. `pr-actions` prints it offline and says when it is over 20 minutes old.

**Pushing to a session.** A project's `notify` entry names `{"inbox_file": <path>}`. A session's SessionStart hook runs
`python -m tasks pr-notify-inbox --project <name> [--to <path>]`, saving its `CLAUDE_CODE_MESSAGING_SOCKET` and
`CLAUDE_CODE_MESSAGING_TOKEN` there (mode 600 on POSIX; on Windows under the owner's profile). After each pass,
`pr-watch-service` sends every pull request item at move `author` not sent before, over one connection to that socket (a
named pipe on Windows, a Unix socket elsewhere): `{"type":"auth","token":...}`, then one
`{"type":"user","message":{"role":"user","content":...}}` per item, content `#<n> <head8> | <need> | <pass line>`,
received as a message from another session. An item's key (pull request, head, need) is kept in `<name>.notified.json`
while it stays on the list, so each goes once. A missing file or closed pipe sends nothing, keeps the items and logs
one `notify: ` line per change of reason (`notify_unsent`); neither it nor a malformed `notify` entry is a pass error.
Each sent item logs `notified: ` (`last_pass.notified`). The socket is local IPC, so `tasks/pr_notify.py` is not a
network exception. The protocol is undocumented past the auth line; a test pins the bytes against the agent CLI's
format. Each pull request at the owner's move (approved or re-approved, every check at the head green) is also sent
once as `#<n> <head8> | merge-ready: approved and green | <pass line>`.

**CI results to the waiting session** (`tasks/pr_ci.py`, through `pr_github.GitHub`).

- `<name>.ci_waiters.jsonl` holds `{"session": <inbox file path>, "branch", "sha", "run_id"?, "registered_utc"}`;
  `python -m tasks ci-wait` appends it under the CI lock (up to 30 seconds for a running pass) right after the push.
- `python -m tasks ci-watch --project <name>`, run every minute by a scheduled task and skipped while webhook events cover it (ADR-0085), is one pass under `<name>.ci.lock`,
  then main's pass (ADR-0082). With no waiter the first asks GitHub nothing; else per waited branch it requests `actions/runs?branch=<branch>&per_page=100`
  with `If-None-Match` set to the last ETag, kept with its runs in `<name>.ci_runs.json` (a 304 reuses them). A waiter's
  runs are the newest of each workflow at its commit, or its `run_id` alone. Once each has completed it sends `CI <run
  ids> <branch>@<sha12>: green` or `: red: <failed jobs>` (`run <id> <conclusion>` for a failed run with no failed job),
  and the waiter leaves, so each result goes once; a failed run whose jobs were all canceled is told once as not judged and waited on (stale after 12 hours), red as `jobs canceled twice` when a rerun's attempt does the same. A red whose failed jobs are all infra is first rerun as ADR-0082
  says (`reran` in `<name>.ci_runs.json`); the waiter stays, and a red result reads `: red after one infra rerun: <jobs>`.
- A later line for the same branch at another commit drops the earlier, and so does a run at another commit created
  after every run at the waiter's commit and after it registered; neither sends. A commit with no run yet is not dropped
  by GitHub's runs. After 12 hours with no finished run the session gets `CI <run ids> <branch>@<sha12>: no finished run
  in 12 h; no longer waited on`.
- The result goes to the waiter's session unless its inbox file is missing (`gone`), was rewritten after the waiter
  registered (`cleared`, as a session start or `/clear` does) or its pipe is closed (`gone`); then to the inbox of the lane
  holding the branch (ADR-0134), else the project's `notify.inbox_file` as `for <inbox file name> (<why>): <result>`. If that pipe is closed too, the waiter stays and one
  `ci: N unsent, <why>` line is logged per change of reason. `<name>.ci.log` takes `sent: `, `dropped: ` and `error: ci:
  ` (a `gh` failure keeps the waiter and exits 1). Each result its own session took is also copied to the project's
  inbox, and a copy no pipe takes is retried (ADR-0082).
- The poller is its own command: the five-minute service pass asks about every pull request, so one a minute there multiplies calls.

**Versions.** `review_rules` `r16`; blocker checks `bc1`; `second_read` `sr4`; `large_diff_read` `ld14` (ADR-0117, ADR-0137; the board keeps
earlier instructions for reads in flight); the pool's prompt `wp9`. No rule here changes `JUDGE_VERSION`.
