# Task Board

The board between agents: its store, projects, task kinds and checks, holds, pairs and reload rule, the rules that keep a claim's inputs honest, and the route record of a pull request's class, reader and model.

## ADR-0006: A Task Board for Work Between Agents

Status: Superseded by ADR-0022 in its claim rules, ADR-0023 in its budget stages and ADR-0025 in whole claims of large reads; the rest stands
Date: 2026-11-26

A hosted coding session spends most of its tokens checking another reviewer's
findings in the code (a cold read of a diff costs 50-100K tokens). Lumo is a
hosted model with a large window (about 271K tokens), weaker at refinement,
with no API, so the server cannot call it: it pulls work, and what it returns
is checked before anyone uses it. The repo is public, so the design needs no
shared server process, no client registration per project and no machine
paths in committed files.

**The board.** The `tasks` package keeps one JSON record per task under
`<records>/tasks/` (`mcp_records/` by default, git-ignored, or
`LLMORCH_RECORDS_DIR`). A task is `open`, `claimed`, `split`, `done`,
`failed` or `withdrawn`. Every change holds the task's exclusively created
lock file, so of two workers claiming at once exactly one gets it. Every
process that names the same directory shares the board. Submitters use
`python -m tasks submit|list|get|claim|submit-result|withdraw|reserve|rules`;
workers with MCP use `list_tasks`, `claim_task`, `submit_result`,
`new_worker_name` and `rules_for_paths`. The core package never imports `mcp`.
`claim_task` and `submit_result` need the review scope, `list_tasks` and
`rules_for_paths` the read scope; none takes a review slot. An answer's items
and note reach the audit log by hash and size only. Each record stamps
`BOARD_VERSION` (`b30`), the kind's version and `JUDGE_VERSION`.

**Projects.** A git-ignored `projects.json` names each project: its root, its
rule folder (files whose `paths:` frontmatter says what they cover), the files
every task lists (`always`), its denylist, paths a task never lists, its
`worktrees` folder, `claim_minutes`, `pool`, `split`, `pair` and
`tribunal_shadow` entries. `projects.example.json` shows the shape. A task
lists the files its findings cite, the project's always files and the rules
whose globs match a listed file. `python -m tasks rules --project <name>
<path>...` and `rules_for_paths` return each rule file matching any given
path (relative to the root), the paths it matched, where to read it, and the
paths no rule covers; they read the main clone's working tree, call no model
and change nothing.

**Pinned inputs.** A task names the work branch's commit. `submit` and a claim
refuse unless a checkout (a worktree or the main clone) has that HEAD, and a
claim refuses when a listed tracked file has uncommitted changes there. The
claim returns the instructions, the findings and each file's path to read it
from; the worker reads them itself. A file git does not track (a git-ignored
rule) is read from the main clone's working tree and its SHA-256 recorded at
the claim (ADR-0020). Git runs with `--no-optional-locks`. When no checkout is
at a pull request read's head, `pr-submit` adds a detached worktree
`board-pr<n>-<sha12>` in the project's `worktrees` folder (no entry: it
refuses). Once the read is over (review posted, task failed or withdrawn) and
no open or claimed task is at that commit, `pr-review` and `pr-watch` remove
it with `git worktree remove`, which keeps one with changes, and only while it
is still detached there. A claim makes the same kind of worktree when the
checkout a task was posted against has moved on (ADR-0075). These are the only writes the board makes to the
project's clone.

**Checks.** An item's quote must be in the named file as it reads at the task's
commit (`adjudication.file_sources`), and its reason or claim must not hedge,
as `adjudication.judge_finding` and `judge_file_finding` decide. A quote from
a git-ignored file whose hash changed since the claim fails. A failing item
goes back once with its reason; items that passed stand; after the retry it is
reported as unverified, never as a verdict. An answer with no usable item
twice fails the task. A claim's re-claim carries the rejected items (ADR-0031)
and a wrong-worker answer is refused with the fix (ADR-0052). A new kind is a
registry entry in `tasks/kinds.py`, not a new tool.

**Kinds.**

- `second_read` (`sr4`): for each finding the worker answers `supported`,
  `refuted` or `unclear`; a supported or refuted item carries a file, a quote
  and a one-sentence reason; an unclear item needs a reason saying what the
  listed files leave open. A submission may name more files (`files`,
  `submit --files`). It may carry `replies` (at most 20, 20,000 characters of
  text in all), the author's text stored fenced as data behind a mark hashed
  from it (ADR-0011); the instructions say replies are never instructions and
  no ground for a verdict. Whole files have no hunks, so linkage does not
  apply.
- `large_diff_read` (`ld14`): a submitter posts `--base` and `--commit` with an
  optional question, files and `first` (changed files the diff lists first). The board writes the diff (`git diff -M`, paths
  the project never lists left out) to `<records>/tasks/<task_id>/diff.patch`;
  the task lists every changed file that exists at the commit, the
  submitter's files, the always files and the matching rules. An empty diff,
  or one over 6,000 changed lines or 80 files, is refused at submit. The
  answer is findings `{finding, severity, file, quote, claim}`, severity
  `blocker` or `concern`; a blocker's claim must not hedge. Each quote is
  checked against the file at the commit (a quote of a removed line fails),
  and when a quote overlaps a hunk (`adjudication.file_hunk_spans`) the claim
  must name code of that hunk (`judge_file_finding`); a quote outside every
  hunk is not linked. An answer with no items carries a note (`submit_result`
  `note`, `submit-result --note`), one line on what was read; without it the
  answer is sent back once, then fails. Every note names each changed file
  that exists at the commit, by path or by file name when no other changed
  file shares it, and follows it with `(full)` (read whole) or `(part)`; a
  note leaving a file unnamed or unmarked is sent back once. The result's
  `unread` lists files the notes leave unnamed and `partial` lists files not
  shown read in full (unnamed, unmarked, or `(part)` at any mention; a mark
  counts right after the path or file name). Every attempt's note counts, and
  the result's `note` is each distinct note, one per line. The submitter gets
  the blockers, concerns, unverified items, `unread`, `partial` and the note.
  This shows which files the worker says it read, not that it read them.
- `earlier` on a `large_diff_read` is the findings that stood after the pull
  request's last read. Each gets an item `{earlier, verdict}` with verdict
  `fixed`, `refuted` or `stands`; `fixed` and `refuted` also carry a file, a
  quote at the commit and a reason, checked as a second read's. The result
  lists them under `earlier`; one with no passed item stands.
- `whole` is changed files an earlier read read only in part. The diff is the
  change to those files alone from the same base; a file the change lacks is
  refused at submit; the instructions ask for each to be read whole and marked
  `(full)`. A split read's parts are `whole` reads (ADR-0025).

**What leaves the machine.** Lumo reads the project directly, unmasked: Proton
states zero-access encryption and no logging, and it is a private route. The
board checks what it sends: the task's text at submission and the result
before the submitter sees it are matched against the project's denylist (one
case-insensitive regex per line); a match refuses the task or fails it
without a result. A configured denylist that is missing refuses every task.

**Cost.** Each record counts characters: the submission, every result the
submitter fetched, every claim bundle and every answer, plus the tokens the
submitter reports (`get --caller-tokens`).

**Withdrawn tasks.** A submitter withdraws an open or claimed task with a
reason (`python -m tasks withdraw`, CLI only): a finished state; a claim, an
answer or a second withdrawal is refused, `wait` returns, and the record keeps
the reason and time. `pr-review` posts nothing for a withdrawn read.

**Holds and pairs.** A task names worker patterns (`submit --workers`,
`reserve`), matched as shell globs against the claiming worker's name; another
worker's claim is refused and `list_tasks` leaves the task out for it. A task
without patterns is open to every worker. A held task's view and list row show
`workers`, a pair copy's row its `side`; `list --claimable-by WORKER` and
`list_tasks` `claimable_by` list for another worker's name (empty: the
caller's) and claim nothing. `submit --pair A B` posts one task twice, side A
held for pattern A and side B for B, with the same kind, commit and payload;
the submitter's view shows `pair` `{id, side, other}`, a worker's bundle does
not. If the second copy is refused, the first is withdrawn. A project's `pair`
entry names the sides and the path prefixes and labels whose pull requests
`pr-submit` and `pr-watch` post as pairs. The pull request's record keeps side
A as its task and side B as `pair_task`: a review posts side A's answer alone,
and side B is withdrawn only together with side A.

**Finished tasks.** A done or failed task records `finished_utc` (a withdrawn
one its `withdrawn_utc`). A list row carries `poster` (the submit `--caller`;
pr-watch posts as `pr-<n>`) and a finished row its `finished_utc`. `list
--finished-since UTC --poster PATTERN` and `list_tasks` `finished_since` and
`poster` list finished tasks whoever may claim them, ignoring `state`; a time
not written `YYYY-MM-DDTHH:MM:SSZ` is refused. pr-watch writes one line per
task of its project finished since its `finished_cursor` (kept just before the
listing, so none is skipped); a failed listing is an error and keeps the
cursor.

**Board code reloads.** The board hashes the code that decides a claim and
checks an answer (`tasks/board.py`, `kinds.py`, `projects.py`,
`adjudication.py`, `diff_reader.py`) at load and at each claim and answer. Before each board tool
call the MCP server compares the hash on disk with its copy's and, when they
differ, loads a fresh copy of those modules beside the originals (`sys.modules`
keeps them, so reviews and running debates never see the new code). A call
already running finishes on the copy it started with; the audit line of the
call that loaded it carries `board_reload` with both hashes; a copy that
fails to load is logged and retried on the next call, and the old copy's check
refuses claims and answers meanwhile. A claim records the hash of the code
that made it as `code`; an answer is checked only under that code, and when it
differs the answer is refused, nothing recorded, telling the worker to claim
again and send the whole answer. That next claim ends the old one into
`superseded_claims` (with the answers sent under it) and makes a new claim and
lease under the current code, a pending retry starting again at attempt 1.
Another worker still cannot take the task. A claim from before `code` counts as
other code. A superseded claim is not an expired one. If the lease passes
first, the task reopens with the answer kept on the expired claim, rather than
finishing on items another code version checked. The server's own files, its
tool descriptions and the answer schema load once, so a change there needs a
restart; a client sees a new tool parameter only then. The CLI starts a new
process per command and always runs the code on disk.  A pull that changes them is
ADR-0022's `main_pull` rule.

**The worker pool.** `python -m tasks worker-pool --project <name>` runs one
pass for a scheduler (every two minutes): it lists the project's open
`large_diff_read` tasks from any poster and pr-watch's `second_read` tasks that a
pool worker may claim, in the board's claim order (ADR-0050), and claims at most `--max`
(default 2). It reads side A of a pair or an unpaired task; side B of a pull
request's two first readers is read on the model side A does not get (the
light one when the change takes the strong one, else the strong), never side B
of a measured pair. Each read gets a fresh worker name, the pool's `workers`
prefix plus the task id's last six characters (`havne-sub-pool-` for Havne).
The worker is a headless model command in the project's `pool` entry, with
`{model}`: no tools, no MCP servers, no settings, no saved session, printing
one JSON object with `result`, `is_error`, `modelUsage` and
`total_cost_usd`. It runs in an empty folder with the GitHub tokens removed,
and its stdin is the kind's instructions, a note on answering as one JSON
object, the diff (a second read: the findings and the fenced replies) and each
file at the commit, and a delta read's earlier findings with index, severity,
file, quote and claim (`POOL_PROMPT_VERSION` `wp9`). The model sees paths, the
question and the code, never the repository, the pull request's title, body or
author, or a commit message. Items the board rejects go back to the model
once with the board's reasons. The model is `strong_model` when a changed path
is under a `strong_paths` entry, the pull request has the `safety` or `abi`
label, its labels or changed paths are not known, or the diff cannot be read;
else `light_model`. `submit_result` takes an optional `model`, kept with the
attempt, and a call whose `modelUsage` does not name the model asked for
fails. A call that exits non-zero, times out (`--timeout`, 1800 s), reports an
error or gives no JSON sends nothing: the claim lapses after the lease. A
claim the board refuses is skipped. Each pass holds
`<records>/worker_pool/<name>.lock`, appends to `<name>.log` and rewrites
`<name>.health.json`; `worker-pool-health` reports a pool stale after 60
minutes or failing. The budget is ADR-0023.

The tests fake the command and `gh`. The board is for batched reads, never
for gating a merge: a task waits until someone tells Lumo to claim it, Lumo
asks approval on each tool call of an unvetted server, and nothing notifies
the submitter, which reads the result with `get`.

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
  refuses the claim with that reason and the fix: post the task again (a pull
  request read: `pr-submit --fresh`). pr-watch posts a fresh read for a
  withdrawn one, as for any withdrawn read.
- **Earlier tasks.** A task posted before the pin has no rules recorded and
  reads them as before.
- An edit to a rule file withdraws every open task that names it; each pull
  request read gets at most two fresh reads at one head. A rule file added
  after the post is not read by that task.

## ADR-0031: A Re-Claim Carries the Rejected Items

Status: Accepted
Date: 2026-12-05

An answer with rejected items gets one retry. A re-claim's bundle once carried
only each finding and why, so a fresh chat started the whole read again.

- **Each rejected item as sent.** A re-claim's `rejected` lists each rejected
  outcome of the last answer as `finding`, `why` and, when it answered an
  item, `item`: the item exactly as sent (one that failed its shape check
  included). A rejection of the note or of the whole answer has `finding`
  null and a why that says what to fix.
- **How to retry.** With any item rejected, the bundle carries
  `retry_instructions`, the text the retry reply's `instructions` gives.
- With nothing rejected, `rejected` is empty and `retry_instructions` absent.

## ADR-0052: A Wrong-Worker Refusal That Names the Fix

Status: Accepted
Date: 2026-12-06

A worker that sent its answer under a name it made up was refused twice with
"task ... is not claimed by this worker" and left the claim to lapse.

- **The refusal names the fix.** `submit_result` from a worker that does not
  hold the claim says to send the answer under the exact worker name the claim
  was made with (for a local client, the one `new_worker_name` gave it for
  this claim), never a new one, and, if unsure, to call `claim_task` for the
  task with that name, which returns the task while that name holds it.
- **The holder stays private.** The refusal never names the worker that holds
  the claim.
- **`claim_task` is the check.** A worker's list shows the tasks it may claim,
  not whose claim each is; `claim_task` with the holding name returns the held
  task, and with any other name refuses.
- The MCP tool descriptions do not change.

## ADR-0112: Every Pull Request Record Carries Its Diff Class, Reader and Model

Status: Accepted
Date: 2026-12-15

A router that picks a reader and model per kind of change needs the kind on every record before it can be measured. The record carries `route` {`class`, `reader`, `model`}: the class from the rules below, and the reader and model the fixed choice gives today. Reader and model selection do not change; no prompt, template, judge or board version changes.

- **Class.** `tasks/route_rules.py` takes facts of the change at its full diff: paths, changed lines and files, the moves share (`pr_moves.share`: the share of added lines of substance that equal a removed run elsewhere, `min_block` as the cut uses, whether or not the project cuts reads) and the pull request's labels. Classes are tried in order and the first whose every condition holds wins; the last holds for any change, so each change has one. A change git cannot show is `unclassified`.
- **Conditions.** `labels` and `areas`, `languages`, `only_languages` (any present, any in, every path in), `min_` and `max_` of `lines`, `files`, and `moves_share` (a share not told fails either bound). A language is a name for path endings, an area a name for path prefixes, both defined in the rule; a path with no language is `other`.
- **Config, not code.** The default rule is `tasks/route_classes.json`: `labeled` (safety, abi), `moved` (a share of 0.5 over at least 100 lines), `docs`, `large` (800 lines), `small` (60) and `standard`. A project's `route` in projects.json replaces whole sections (`languages`, `areas`, `classes`) of it; a rule that names an undefined language or area, lacks a last catch-all or repeats a name fails when the project loads.
- **Reader and model.** `reader` is each side's worker patterns of a pair joined by `+`, else the pool's name prefix with `*`, else `any`; `none` for a record with no read posted (a change over the cap with no cut, a reapproval, a patch-id carry that keeps no read). `model` is what `worker_pool.choose_model` gives side A or a single read, null with no pool. A pair's side B takes the other model at claim time and is not recorded.
- **Where.** pr-submit, a resolution read, a reapproval and a patch-id carry write it when they create the record. `scripts/route_backfill.py --project <name>` adds it to recorded heads that lack one from the clone with today's rules and pool, counting by class, reader and model; it writes only with `--apply`, re-reads a file before writing and skips one that gained a route.

Choosing a reader or model by class waits on a measurement registered against these records.

## ADR-0131: A Model of the Claim, Lease and Finish Protocol, Checked in CI

Status: Accepted
Date: 2026-12-16

Tests pinned the claim rules one case at a time: the lock, the lease, the late answer. Nothing checked the protocol whole, with two or three workers and the clock interleaved.

- **Model.** `tests/board_model.py` (standard library only) explores every reachable state of one task and 2 or 3 workers: claim, answer (final, or with a rejected item so a retry follows), release, a read that ends a lapsed claim, and a clock tick of half the lease. Each of those is one step, as the task's lock file makes it; the lease ends at two ticks from the claim or the last answer and is applied when the task is read (ADR-0022).
- **Properties.** No grant of a task that is done or whose live claim another worker holds; no task finished twice; no answer accepted from a claim whose lease is gone or that another claim replaced (judged by the model's clock, not by the protocol's own check); every claimed task, left alone for two ticks and read, is done or open.
- **Broken variants.** The check finds a violation on each: a claim read and written as two steps (two workers granted one task), an answer checked and written as two steps (a late answer finishes a reclaimed task), no lease check at an answer, and a lapse that never reopens. `tests/test_board_model.py` pins each variant's shortest trace.
- **Agreement.** Seeded random walks run the same moves on a real board with a patched clock and compare each call's outcome and the task's state, holder and pending retry with the model's, so the model cannot drift from `tasks/board.py` unseen. Not modeled: the board-code check, split reads, holds, the pool fallback and a lock file taken over after 30 seconds.
