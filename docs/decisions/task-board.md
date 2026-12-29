# Task Board

The board between agents: its store, projects, task kinds and checks, holds, pairs and reload rule, the rules that keep a claim's inputs honest, the route record of a pull request's class, reader and model, and the weekly outcome report read from the records.

## ADR-0006: A Task Board for Work Between Agents

Status: Superseded by ADR-0022 in its claim rules, ADR-0023 in its budget stages and ADR-0025 in whole claims of large reads; the rest stands
Date: 2026-11-26

A hosted coding session spends most of its tokens checking another reviewer's
findings in the code (a cold read of a diff costs 50-100K tokens). Lumo is a
hosted model with a large window (about 271K tokens), weaker at refinement,
with no API, so the server cannot call it: it pulls work, and what it returns
is checked before anyone uses it. The design needs no shared server process,
no client registration per project and no machine paths in committed files.

**The board.** The `tasks` package keeps one JSON record per task under
`<records>/tasks/` (git-ignored). A task is `open`, `claimed`, `split`, `done`,
`failed` or `withdrawn`. Every change holds the task's exclusively created lock
file, so of two workers claiming at once exactly one gets it. The file holds its
holder's nonce and the holder refreshes its time every 5 seconds, so only a dead
holder's lock reads as stale after 30 seconds, and a holder deletes the file only
while it holds its own nonce. Every process that
names the same directory shares the board. Submitters use `python -m tasks`; workers
with MCP use `list_tasks`, `claim_task`, `submit_result`, `new_worker_name` and
`rules_for_paths`. The core package never imports `mcp`. `claim_task` and
`submit_result` need the review scope, `list_tasks` and `rules_for_paths` the read
scope; none takes a review slot. An answer's items and note reach the audit log by
hash and size only. Each record stamps `BOARD_VERSION` (`b32`), the kind's version
and `JUDGE_VERSION`.

**Projects.** A git-ignored `projects.json` names each project: its root, its rule
folder (files whose `paths:` frontmatter says what they cover), the files every task
lists (`always`), its denylist, its `worktrees` folder and its `pool`, `split`,
`pair` and `tribunal_shadow` entries; `examples/projects.example.json` shows the shape. A
task lists the files its findings cite, the project's always files and the rules
whose globs match a listed file. `python -m tasks rules` and `rules_for_paths`
return each rule file matching the given paths, and the paths no rule covers; they
read the main clone's working tree, call no model and change nothing.

**Pinned inputs.** A task names the work branch's commit. `submit` and a claim
refuse unless a checkout has that HEAD, and a claim refuses when a listed tracked
file has uncommitted changes there. The claim returns the instructions, the findings
and each file's path. A git-ignored rule file is read from the main clone's working
tree and its SHA-256 recorded at the claim (ADR-0020). Git runs with
`--no-optional-locks`. When no checkout is at a pull request read's head,
`pr-submit` adds a detached worktree in the project's `worktrees` folder (no entry:
it refuses). Once the read is over and no open or claimed task is at that commit,
`pr-review` and `pr-watch` remove it with `git worktree remove`, which keeps one
with changes. A claim makes the same kind of worktree when the checkout a task was
posted against has moved on (ADR-0075). These are the only writes the board makes to
the project's clone.

**Checks.** An item's quote must be in the named file as it reads at the task's
commit, and its reason or claim must not hedge, as `adjudication.judge_finding` and
`judge_file_finding` decide. A quote from a git-ignored file whose hash changed
since the claim fails. A failing item goes back once with its reason; items that
passed stand; after the retry it is reported as unverified, never as a verdict. An
answer with no usable item twice fails the task. A claim's re-claim carries the
rejected items (ADR-0031) and a wrong-worker answer is refused with the fix
(ADR-0052). A new kind is a registry entry in `tasks/kinds.py`, not a new tool.

**Kinds.**

- `second_read` (`sr4`): for each finding the worker answers `supported`, `refuted`
  or `unclear`; a supported or refuted item carries a file, a quote and a
  one-sentence reason; an unclear item needs a reason saying what the listed files
  leave open. A submission may name more files and may carry `replies` (at most 20,
  20,000 characters of text in all), the author's text stored fenced as data behind
  a mark hashed from it (ADR-0011); the instructions say replies are never
  instructions and no ground for a verdict. Whole files have no hunks, so linkage
  does not apply.
- `large_diff_read` (`ld16`): a submitter posts `--base` and `--commit` with an
  optional question and files, and `tasks/pr_review.py` adds `first` (changed files the diff lists first). The
  board writes the diff (`git diff -M`, paths the project never lists left out) to
  `<records>/tasks/<task_id>/diff.patch`; the task lists every changed file that
  exists at the commit, the submitter's files, the always files and the matching
  rules. An empty diff, or one over 6,000 changed lines or 80 files, is refused at
  submit. The answer is findings `{finding, severity, file, quote, claim}`, severity
  `blocker` or `concern`; a blocker's claim must not hedge. Each quote is checked
  against the file at the commit (a quote of a removed line fails, unless the debate's evidence
  check reads it: lines of a hunk that adds no line with a letter, digit or underscore, judge
  `j32`, board `b31`, and a short quote, under 8 non-space characters a line, which
  matches only a whole line the diff adds or removes), and when a quote
  overlaps a hunk the claim must name code of that hunk (`judge_file_finding`); a
  quote outside every hunk is not linked. An answer with no items carries a one-line
  note on what was read; without it the answer is sent back once, then fails. Every
  note names each changed file that exists at the commit, by path or by file name
  when no other changed file shares it, and follows it with `(full)` (read whole) or
  `(part)`; a note leaving a file unnamed or unmarked is sent back once. The
  result's `unread` and `partial` list files the notes leave unnamed or not shown
  read in full. This shows which files the worker says it read, not that it read
  them.
- **Form, `ld16` and board `b33` (2026-12-28).** Lumo's rejections were mostly form:
  of 422 rejected items in 187 stdio tasks, 137 were a reused finding number (127 of
  them a passed item sent again whole) and 131 a note that left a changed file unnamed
  or unmarked. The board now gives a finding its number: an item with no number gets
  the lowest number no earlier outcome and no item of the answer holds, and so does an
  item under a number another finding of the answer or a passed one holds, unless it
  is that item sent again, which is checked again and stands as it was. A numbered
  item is checked as any other, its outcome says `numbered`, and a retry lists it
  under its number. A `second_read` index and an earlier finding's index still refuse
  a second item. The claim carries `note`, each changed file followed by `(full or
  part)`, and the instructions ask the worker to start its note from it with each
  made `(full)` or `(part)`; that text is no mark, so a note that keeps it is refused
  as before, and the note check is unchanged. A task posted under an earlier version
  reads its own text with no `note`. The pool's prompt (`wp11-note`) shows the note.
- **Computed facts, off.** A project's `facts_workers` (worker patterns, default none)
  gives a claim by a matching worker the diff's computed facts (ADR-0069) as one more
  file, `<task_id>/facts.txt` under `facts` in the claim, with one more paragraph of
  instructions; the pool's prompt shows it. The facts read base files from the
  project's repository and no symbol index, so the length fact, which needs the
  index's types, never fires. It stays off until a measurement of Lumo's reads with
  the facts. Nothing in the setting changes a check.
- `earlier` on a `large_diff_read` is the findings that stood after the pull
  request's last read. Each gets an item with verdict `fixed`, `refuted` or
  `stands`; `fixed` and `refuted` also carry a file, a quote at the commit and a
  reason, checked as a second read's. One with no passed item stands.
- `whole` is changed files an earlier read read only in part. The diff is the change
  to those files alone from the same base; the instructions ask for each to be read
  whole and marked `(full)`. A split read's parts are `whole` reads (ADR-0025).

**What leaves the machine.** Lumo reads the project directly, unmasked: Proton
states zero-access encryption and no logging, and it is a private route. The task's
text at submission and the result before the submitter sees it are matched against
the project's denylist (one case-insensitive regex per line, matched against each
string as written, never its JSON escape); a match refuses the
task or fails it without a result. A configured denylist that is missing refuses
every task.

**Cost.** Each record counts characters: the submission, every result the submitter
fetched, every claim bundle and every answer, plus the tokens the submitter reports.

**Withdrawn tasks.** A submitter withdraws an open or claimed task with a reason
(CLI only): a finished state; a claim or an answer is refused, and the record keeps
the reason and time. `pr-review` posts nothing for a withdrawn read.

**Holds and pairs.** A task names worker patterns, matched as shell globs against
the claiming worker's name; another worker's claim is refused and `list_tasks`
leaves the task out for it. A task without patterns is open to every worker.
`claimable_by` lists for another worker's name and claims nothing. `submit --pair A
B` posts one task twice, side A held for pattern A and side B for B, with the same
kind, commit and payload; the submitter's view shows the pair, a worker's bundle
does not. If the second copy is refused, the first is withdrawn. A project's `pair`
entry names the sides and the path prefixes and labels whose pull requests
`pr-submit` and `pr-watch` post as pairs. The pull request's record keeps side A as
its task and side B as `pair_task`: a review posts side A's answer alone.

**Finished tasks.** A done or failed task records `finished_utc` (a withdrawn one
its `withdrawn_utc`), and a list row carries `poster` (pr-watch posts as `pr-<n>`).
`finished_since` and `poster` list finished tasks whoever may claim them. pr-watch
writes one line per task of its project finished since its `finished_cursor` (kept
just before the listing, so none is skipped); a failed listing keeps the cursor.

**Board code reloads.** The board hashes the code that decides a claim and checks an
answer (`tasks/board.py`, `board_split.py`, `board_records.py`, `board_files.py`,
`board_context.py`, `board_moves.py`, `kinds.py`, `projects.py`, `quotes.py`,
`llmorch/adjudication.py` and `llmorch/diff_reader.py`) at load and at each claim and answer. Before each board tool call
the MCP server compares the hash on disk with its copy's and, when they differ,
loads a fresh copy of those modules beside the originals, so reviews and running
debates never see the new code. A call already running finishes on the copy it
started with; the audit line of the call that loaded it carries `board_reload` with
both hashes; a copy that fails to load is retried on the next call, and the old
copy's check refuses claims and answers meanwhile. A claim records the hash of the
code that made it as `code`; an answer is checked only under that code, and when it
differs the answer is refused, nothing recorded, telling the worker to claim again
and send the whole answer. That next claim ends the old one into `superseded_claims`
and makes a new claim and lease under the current code, a pending retry starting
again at attempt 1; another worker still cannot take the task. A superseded claim is
not an expired one: if the lease passes first, the task reopens with the answer kept
on the expired claim, rather than finishing on items another code version checked.
The server's own files, tool descriptions and answer schema load once, so a change
there needs a restart. A pull that changes the checked modules is ADR-0022's
`main_pull` rule.

**The worker pool.** `python -m tasks worker-pool --project <name>` runs one pass
for a scheduler (every two minutes): it lists the project's open `large_diff_read`
tasks from any poster and pr-watch's `second_read` tasks that a pool worker may
claim, in the board's claim order (ADR-0050), and claims at most `--max` (default
2). It reads side A of a pair or an unpaired task; side B of a pull request's two
first readers is read on the model side A does not get (the light one when the
change takes the strong one, else the strong), never side B of a measured pair. Each
read gets a fresh worker name, the pool's `workers` prefix plus the task id's last
six characters. The worker is a headless model command in the project's `pool`
entry, with `{model}`: no tools, no MCP servers, no settings, no saved session,
printing one JSON object. It runs in an empty folder with the GitHub tokens removed,
and its stdin is the kind's instructions, a note on answering as one JSON object,
the diff (a second read: the findings and the fenced replies), each file at the
commit and a delta read's earlier findings (`POOL_PROMPT_VERSION` `wp9`). The model
sees paths, the question and the code, never the repository, the pull request's
title, body or author, or a commit message. Items the board rejects go back to the
model once with the board's reasons. The model is `strong_model` when a changed path
is under a `strong_paths` entry, the pull request has the `safety` or `abi` label,
its labels or changed paths are not known, or the diff cannot be read; else
`light_model`. A call whose `modelUsage` does not name the model asked for fails. A
call that exits non-zero, times out (`--timeout`, 1800 s), reports an error or gives
no JSON sends nothing: the claim lapses after the lease. A claim the board refuses
is skipped. `worker-pool-health` reports a pool stale after 60 minutes or failing.
The budget is ADR-0023.

The board is for batched reads, never for gating a merge: a task waits until someone
tells Lumo to claim it, Lumo asks approval on each tool call of an unvetted server,
and nothing notifies the submitter, which reads the result with `get`.

## ADR-0020: Rule Files Pinned at Post

Status: Accepted
Date: 2026-12-04

Havne's rule files are git-ignored, so a claim reads them from the main
clone's working tree as it is at the claim, and a rule file removed between
post and claim made the read go ahead on part of the rules.

- **The post records the rules.** A task records the rule files it names, with
  the SHA-256 of each one not tracked at the task's commit.
- **A claim checks them.** When an untracked rule file is gone or its hash
  differs, the board withdraws the task, with the reason naming the file, and
  refuses the claim with the fix: post the task again (a pull request read:
  `pr-submit --fresh`). pr-watch posts a fresh read for a withdrawn one.
- An edit to a rule file withdraws every open task that names it; each pull
  request read gets at most two fresh reads at one head. A rule file added
  after the post is not read by that task, and a task posted before the pin
  has no rules recorded.

## ADR-0031: A Re-Claim Carries the Rejected Items

Status: Accepted
Date: 2026-12-05

An answer with rejected items gets one retry, and the retry's bundle must
carry enough for a fresh chat to continue rather than start the read again.

- **Each rejected item as sent.** A re-claim's `rejected` lists each rejected
  outcome of the last answer as `finding`, `why` and, when it answered an
  item, `item`: the item exactly as sent. A rejection of the note or of the
  whole answer has `finding` null and a why that says what to fix.
- **How to retry.** With any item rejected, the bundle carries
  `retry_instructions`; with nothing rejected, `rejected` is empty and
  `retry_instructions` absent.

## ADR-0052: A Wrong-Worker Refusal That Names the Fix

Status: Accepted
Date: 2026-12-06

A worker that sent its answer under a name it made up was refused with
"task ... is not claimed by this worker" and left the claim to lapse.

- **The refusal names the fix.** `submit_result` from a worker that does not
  hold the claim says to send the answer under the exact worker name the claim
  was made with, never a new one, and, if unsure, to call `claim_task` with
  that name, which returns the task while that name holds it.
- **The holder stays private.** The refusal never names the worker that holds
  the claim.
- **`claim_task` is the check.** A worker's list shows the tasks it may claim,
  not whose claim each is; `claim_task` with the holding name returns the held
  task, and with any other name refuses. The tool descriptions do not change.

## ADR-0112: Every Pull Request Record Carries Its Diff Class, Reader and Model

Status: Accepted
Date: 2026-12-15

A router that picks a reader and model per kind of change needs the kind on every record before it can be measured. The record carries `route` {`class`, `reader`, `model`}: the class from the rules below, and the reader and model the fixed choice gives today. Selection and versions do not change.

- **Class.** `tasks/route_rules.py` takes facts of the change at its full diff: paths, changed lines and files, the moves share (`pr_moves.share`: the share of added lines of substance that equal a removed run elsewhere) and the pull request's labels. Classes are tried in order and the first whose every condition holds wins; the last holds for any change, so each change has one. A change git cannot show is `unclassified`.
- **Conditions.** Labels, areas (path prefixes), languages (path endings, `other` when none), and bounds on lines, files and `moves_share` (a share not told fails either bound).
- **Config, not code.** The default rule is `tasks/route_classes.json`: `labeled` (safety, abi), `moved` (a share of 0.5 over at least 100 lines), `docs`, `large` (800 lines), `small` (60) and `standard`. A project's `route` in projects.json replaces whole sections of it; an invalid rule (an undefined language or area, no last catch-all, a repeated name) fails when the project loads.
- **Reader and model.** `reader` is each side's worker patterns of a pair joined by `+`, else the pool's name prefix with `*`, else `any`; `none` for a record with no read posted. `model` is what `worker_pool.choose_model` gives side A or a single read, null with no pool; a pair's side B takes the other model at claim time and is not recorded.
- **Where.** pr-submit, a resolution read, a reapproval and a patch-id carry write it when they create the record. `scripts/route_backfill.py` adds it to recorded heads that lack one with today's rules and pool; it writes only with `--apply`.

Choosing a reader or model by class waits on a measurement registered against these records.

## ADR-0131: A Model of the Claim, Lease and Finish Protocol, Checked in CI

Status: Accepted
Date: 2026-12-16

Tests pinned the claim rules one case at a time. Nothing checked the protocol whole, with two or three workers and the clock interleaved.

- **Model.** `tests/board_model.py` explores every reachable state of one task and 2 or 3 workers: claim, answer (final, or with a rejected item so a retry follows), release, a read that ends a lapsed claim, and a clock tick of half the lease. Each of those is one step, as the task's lock file makes it; the lease ends at two ticks from the claim or the last answer and is applied when the task is read (ADR-0022).
- **Properties.** No grant of a task that is done or whose live claim another worker holds; no task finished twice; no answer accepted from a claim whose lease is gone or that another claim replaced; every claimed task, left alone for two ticks and read, is done or open.
- **Broken variants.** The check finds a violation on each: a claim or an answer checked and written as two steps, no lease check at an answer, and a lapse that never reopens. `tests/test_board_model.py` pins each variant's shortest trace.
- **Agreement.** Seeded random walks run the same moves on a real board with a patched clock and compare each call's outcome and the task's state with the model's, so the model cannot drift from `tasks/board.py` unseen. Not modeled: the board-code check, split reads, holds, the pool fallback and a lock file taken over after 30 seconds.

## ADR-0195: A Weekly Outcome Report Reads Only Records, and a Part It Cannot Read Is Not Shown as Zero

Status: Accepted
Date: 2026-12-28

The figures that say whether the loop improves (hours to merge, tokens, fix rounds, escapes, refusals) sat in job records, stream logs, transcripts and git, and each review scripted its own reads. `python -m agent_tools outcome-report --project P --since D` prints one page and stores one JSON row, with no model.

- **Window.** `--since` and `--until` take `YYYY-MM-DD`, `YYYY-MM-DD HH:MM` (local) or `Nd`. The window holds the pull requests gh lists as merged into the dispatch block's trunk in it; a job record joins by pull request number and the items of a batch share a row.
- **Time.** Start (the first record's) to merge in hours, split into model (the client's API time from the stream logs), build (verify, test, check, commit and push calls, less the queue), queue (the recorded waits) and wait (the rest: CI, between rounds, hand check, the merge). A pull request whose stream log cannot be read keeps its total and queue and has no model, build or wait; one with a record with no recorded wait keeps its total and model and has no queue, build or wait. Each is counted under its reason.
- **Wait by cause.** The wait of each pull request (its start to merge less model, build and queue) is split with no model from what is stored: the project's pr-watch log and its rotated files (`<records>/pr_watch/<project>.log[.N]`), the job records' round spans and the pull request's GitHub timeline. A line of the log stands from its time to the start of the next pass, at most 30 minutes, so a stretch the log does not cover stays unexplained. Each minute outside the job rounds counts once, under the first cause in this order that holds at it: batch or pull request not opened (its minutes before the pull request was opened, as a batch's finished member waits for its siblings), held for a lane (`held: waits on one lane`), merge order behind another pull request (`not ready: waits for #N, open before it`, `held: merge order`, `held (overlap:`), hand check (`waiting: hand check`, `arm held: check it`), the owner's merge (a line naming a safety pull request, or `merge-ready (arm it)`, a safety pull request waiting to be armed), red CI until the next push (`checks failed, the approval is not posted`; it runs from the first red line to the next commit or force push in the timeline, so a rerun does not end it, and ends with the last red line when the timeline cannot be read, which the report says), conflict, review read (an open or claimed read task, a read submitted), checks running (`waiting on checks`, `settling`; also the CI wait inside rounds, from the stream logs) and waiting on a person (a line that says a person has to act: `ready: manual merge (auto-merge not set)`, `a person or the retry decides` or `a person decides, no fix job`, `held: text check: ... held for a person`, `held: for the owner:`, `only the owner can arm it`; hand check and the owner's merge stay above it, and `dispatch #N: nothing to do` is no cause, so a stretch with only that line stays unexplained). Inside a round is the rounds' span less model, build, queue and the CI wait, not below zero. What no cause holds is `unexplained`, shown on its own line and never added to a cause. The causes plus unexplained add up to the wait of every pull request, the lowest in the order (inside a round last) being cut first if the sources hold more minutes than the wait. Median, p90 and total hours per cause are in the page and in the row as `time.wait.<cause>.median_h`, `p90_h` and `total_h`. A log that cannot be read leaves each cause `n/a` and the whole wait unexplained, with the reason; a pull request that started before the log did says so.
- **Cost.** Per merged job item the records' own cost (pre-read included) and tokens; an item with a round that started the client and has no recorded cost or tokens is left out and counted under its reason. For the main checkout's sessions, the list-price cost and tokens of its transcripts in the window divided by every merged pull request, job or not, since a session coordinates both.
- **Fix rounds and commits.** Rounds per merged item and what started each: the starter when it was not a person, else red CI, a conflict, a person's note or the recorded problem's first word. Fix commits by conventional scope on the trunk's first-parent history.
- **Escapes.** A fix commit counts once against a merged pull request when the lines it changed were last written by it (git blame on the fix's parent, at most 40 hunks a fix): a candidate, not a verdict. Lines of Markdown and docs files are counted apart, being shared hot spots.
- **Refusals.** By rule id from the record's denial ids, else from the job's stream log; a refusal that names no rule is `hook:<script>` for a hook error or `permission` for the client's own refusal, and the denials with no id in the record or its stream log are counted apart. The row keeps them as counts and per job round, overall and by rule id, so the change between windows reads the rate. The exit-2 share is the usage log's calls with exit 2, overall and for the project's caller.
- **Asks.** For a project whose `coordination.ask_first` names an outside coordinator, the report adds one line: the asks of it in the window and their total, from `python -m agent_tools asks-count`, which prints the table over 14 days. An ask is a message the project's coordinator session sent that coordinator (a lane's transcript, a nested run's call and a call repeated by resumed transcripts left out) or a Bash command that coordinator's sessions ran on the project's pull requests; each is put under the first kind its text matches by plain patterns, no model, and each kind says which self-serve command answers it (`tasks pr-decide`, `pr-reapprove`, `pr-hold-clear`, `dispatch`, `pr-actions`, `agent_tools review`) or `none`. A message no kind matches (a reply, a status note) is `unsorted`: the table shows it on its own line and the report's line names its count, but it is not an ask, so neither the total nor `asks.without_self_serve` holds it. A Bash command that names the project but runs no pull request tool is not an ask either. The kinds are a first-match heuristic, so the total and the share with no self-serve command are the figures to read, not any one kind. A `task_tokens` block that `task-tokens` would refuse leaves its source unread, never ends the report. The row keeps `asks.total` and `asks.without_self_serve`.
- **Unread.** A source that cannot be read (gh not signed in, no stream log, no usage log) leaves its part as `cannot read: <why>` and `null` in the row; a stream log with no event times or a failed `git blame` leaves that job or fix out and counts it under its reason, and a model with no price leaves the sessions' cost `null` (their tokens stay) with the count of unpriced calls.
- **Row.** The row goes to `outcome_report/<project>.jsonl` under the records folder, replacing one of the same window. Only a missing file holds no row: on any other read error the run stores nothing, compares with nothing and says so, so a failed read never rewrites the file from nothing, and a line that is not a row stays in the file as it is and is named in the output.
- **Change.** A run compares with one stored row: of the windows that differ from its own, have the same length to within half a day and ended before its end, the one that ended last, so a one-day run stored by hand is never the base of a weekly page. It prints each figure that moved, says when one was unread in either, and says so when no row qualifies.
- **Weekly run.** `--install` prints the job through `schedule_os` for Windows, Linux and macOS (Mondays 07:30, `--since 7d`) and registers nothing; `--apply` registers it on this machine.

`tests/test_outcome_report.py` pins each part's figures, the unread cases, the parsing of gh, git and stream output, the stored row and its change, a store that cannot be read left whole, a line that is not a row kept and named, the row compared by window length with the refusal rate, and the three plans. `tests/test_asks_count.py` pins each message and command kind with its self-serve command, the project markers, the window, the lane, nested-run and repeated-call exclusions, unsorted messages left out of the total, an unread source or an unusable `task_tokens` block left out of the total, and the report's line on the page and stored figures with and without `ask_first` and when the read is unread. `tests/test_outcome_wait.py` pins the wait split on log lines copied from Havne's pr-watch log: the cause each line states, the order, rounds left out, the cap at the wait, red until the next push, the minutes before the pull request was opened, waiting on a person below hand check and `nothing to do` left unexplained, inside a round and its floor at zero, the unread log and timeline, and the rotated files read oldest first.

## ADR-0201: Jobs Wait When the Client's Usage Runs Low or the Client Is Down, and Two Such Ends in a Row Open a Breaker for Every Job

Status: Accepted
Date: 2026-12-28

Nothing stopped a fill when the client's usage window was nearly spent (it reached 0.92 with overage off) or when the client was down: each queued job started, failed and spent its one retry. The headless client's stream carries what is needed, and the adapter (ADR-0197) reads it; `tasks/dispatch_usage.py` keeps what it reads in `usage.json` in the dispatch state folder.

- **Windows and the hold.** The adapter reads each `rate_limit_event` of a stream log. The used share of every window is in `rate_limit_info.unifiedWindows`, so the adapter gives one window for each of `five_hour` and `seven_day` it holds there, each with its own `utilization` (a share of the window, a value over 1.5 a percent and one over 1 up to it the whole window), `resetsAt` and `status`; `isUsingOverage` is the named window's. The top-level `utilization` is there only when a window is past its warning mark, so it is read only for an event with no `unifiedWindows`, as the one window `rateLimitType` names; a top-level `rejected` status counts for the window `rateLimitType` names in either shape. An event that does not name a window leaves that window's last reading as it was. `seven_day_overage_included` and any other entry of `unifiedWindows`, `usageScopes` and `fastWeeklyPace` (each holds a `utilization` of its own, another figure) are no window, and no context-size, token or cost figure of the stream is read as a usage share. A job's runner reads its own log at its end and each fill reads the logs of the jobs of the last 12 hours, oldest change first, so the newest reading of a window wins and a window past its reset is dropped. While a window is at or over `dispatch.usage_hold` (a share from 0 to 1, default 0.90, 0 turns the hold off) and has not reset, `plan` blocks every queued item, a report line too, until the window's reset time, except an item tagged `urgent` (`[ready: sonnet high urgent]`, kept on its record and its later rounds). A window the client is already spending overage in does not count. Running jobs go on. A pause on the short window lasts hours and one on the weekly window a day or more, so `usage_hold` also takes an object: a share for each window kind as the adapter reads it from `rateLimitType` (matched on that string, so the dispatcher names no client) and `default` for the rest (0.90 when left out); a plain number still means every window, a share of 0 turns that window's hold off, and a value outside 0 to 1, an empty key or any other shape is refused when the config loads with the fix named. Each window is compared with its own share, and the hold's words, which `status` shows, name the window and the share that held.
- **Waiting, not failed.** The adapter classifies how a run could not go on: authentication, usage, rate or server, from an assistant message's `error` field, a retry notice's status, and an error result that opens in one of the client's own shapes (an `API Error:` line with its status or network words, its login message, its usage-limit or credit message), with a rejected window's reset time. Any other error result counts only when an error event of the stream agrees, and an assistant message with no error after that event ends it (the client recovered) and drops the rejected window's reset time, so a job's own words naming a 500, a quota or a timeout are no outage and a later server or authentication error waits no hours for a window that let the client go on. An item whose rounds end so more than `WAITS_MAX` (4) times running fails instead, with one line to `report_to`; the run counts from the item's last round whose client ran and ended with no outage (a result of its own, or that failure, so a retry counts from one). A job whose client ended on one of them is recorded `waiting`, not `failed` (a fix round's pull request is `held` with its round kept in `fix_due`, never stopped on work left in its worktree, so nothing is disarmed and no continued round opens): no retry is spent (the record is marked as a round whose client did not run, so neither `fix_rounds` nor the round cap counts it), its worktree is kept and locked, and its record holds the error, when it looks again and how many waits it had. A task resumes in its kept worktree when the fill's resume pass (`tasks/dispatch_wait.py`) finds its wait over, the start gate open and either its window reset or a cheap check passing: one tool-less read by the cheapest model under a 5 cent cap, made once per pass. The fill makes that check, the breaker's check, the re-reads and the safety read restarts before it takes the start lock, which every start, end and event waits only 30 s for, and takes the lock only to claim and to write, reading the record again. A check that fails puts the next look one wait on, 5 minutes doubling to 4 hours, counted across the item's rounds. A person may `dispatch resume` or `dispatch drop` a waiting job.
- **The breaker.** The latest outage end of each job is kept, and two jobs in a row ending that way, with no round ending in a result of its own (clean or an error that is no outage) between them, open the breaker for every job: the start gate refuses every new job, retry, resume and fix round (an urgent item too, since a client that is down fails it), and the safety read starts none. It lifts at the window's reset time when the errors named one, else at its own look time, when a cheap check passes; a failed check makes the next look longer. A usage file whose lock times out or whose write fails leaves the breaker as it was, said in one line, and the fill goes on; the next fill looks again. One line goes to `report_to` when it opens, naming the jobs and the error and until when, and one when it closes; `status` shows the breaker with why and until when, or the window that holds fills, and each live window.
- **A review stage that cannot run.** A pre-read or a safety read whose client ended on one of the four is `unavailable`, not `failed` or clean. The pre-read's pull request is held (never armed, a safety one's owner arm left as it is) while the read at its head is unavailable, and the fill's re-read runs it again once the client is back and its next look is due (5 minutes on, then 10 doubling to 4 hours), in a detached worktree at the read's head removed after, since the job's own may be gone or moved on, and settles the pull request at once; a later round reads again as no read counted. A safety read that cannot run, or a push while the hold is on, leaves the head's marker `unavailable`: the pull request is held (the owner's arm left as it is), and once the client is back and the marker's next look is due (5 minutes after a read that could not run, then 10 doubling to 4 hours, its tries kept through the markers written over it; a push under the hold sets none), the fill or a pr-watch pass starts the read again, and the fill settles the pull request when it has ended.

The default threshold of 0.90 leaves room for the jobs already running when a window was seen to reach 0.92 with overage off; a client without rate limit events never holds on a window and still waits on its errors. Tests (`tests/test_dispatch_usage.py`) replay real-shaped and made-up streams and results against a fake client: the event fields, each error kind and a stream with no result, the hold over and under the threshold, with the hold off, in overage and past a reset, the plan's blocks and the urgent exception, the start gate, one outage end and two, the same job twice, a clean job ending the run, the breaker's one line each way, a check that passes, fails with longer waits and times out, a reset closing it with no check, a usage file that cannot be written or locked leaving it as it was, a whole job round ending waiting with nothing spent and the worktree kept, a fix round held with its round kept over a clean and a dirty tree, the waits growing, the resume pass at each wait and each hold, the pre-read and safety read unavailable, held and read again (the pre-read in a tree at the head, each look later for both), a job's own error words and a recovered retry read as no outage, a recovery dropping a rejected window's reset, the cap of waits and the count starting again after the cap's failure or a round of its own, and the fill's checks and re-read made with the start lock free. The life cycle table (ADR-0143, State) holds the `waiting` state and its moves.
