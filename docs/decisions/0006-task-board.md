# ADR-0006: A Task Board for Work Between Agents

Date: 2026-11-26
Status: Superseded by ADR-0022 in its claim rules, ADR-0023 in its budget stages and ADR-0025 in whole claims of large reads; the rest stands

## Context

Havne's coding sessions run on a paid hosted model, and checking another
reviewer's findings in the code is where one of them spends the most
tokens: a read-only cold read of a diff costs it roughly 50-100K tokens.
Lumo is a hosted model with a large window (about 271K tokens), weaker
than the paid model at refinement, and already an MCP client
of this server (docs/mcp-clients.md). It reads the projects folder through
its own file access, and no Lumo API is available (Proton's roadmap of
2026-10-15 announces one with no date). So the server cannot call Lumo; Lumo
has to pull work, and what it returns has to be checked before anyone uses
it.

The repo is public, so the design has to work for anyone who clones it: no
shared server process, no client registration per project, no paths of one
machine in committed files.

## Decision

### The board

The `tasks` package keeps one JSON record per task under
`<records>/tasks/` (`mcp_records/` by default, git-ignored, or
`LLMORCH_RECORDS_DIR`). A task is `open`, `claimed`, `done` or `failed`.
Every change to a record holds the task's lock file, created exclusively,
so of two workers claiming at once exactly one gets the task (pinned by a
test). Every process that names the same directory shares the board.

It has two front ends over the same store. Submitters use the command line,
`python -m tasks submit|list|get|claim|submit-result`, so a session with a
shell needs no MCP registration and carries no tool descriptions. Workers
with MCP use three server tools: `list_tasks`, `claim_task` and
`submit_result`. The core package never imports `mcp` (pinned by a test).

### Projects

A git-ignored `projects.json` names each project: its root, its rule
folder (files whose `paths:` frontmatter says which sources they cover),
the files every task lists, its denylist, and paths a task never lists.
`projects.example.json` shows the shape. A task lists the files its
findings cite, the project's always-listed files, and the rules whose globs
match a cited file.

### Pinned inputs

A task names the work branch's commit. A claim finds the checkout (a
worktree or the main clone) whose HEAD is that commit and refuses when none
is, or when a listed tracked file has uncommitted changes there. The claim
returns, in one result, the instructions, the findings and each file's path
to read it from; Lumo reads them itself. A file git does not track (such as
a git-ignored rule) is read from the main clone's working tree, and its
SHA-256 is recorded at the claim. Git runs with `--no-optional-locks`, so
the board never rewrites the index of a tree other sessions build in.

### The checks

The first kind is `second_read` (version `sr1`): for each finding the
worker answers `supported`, `refuted` or `unclear`, and a supported or
refuted item carries a file, a quote and a one-sentence reason. Each such
item is judged by `adjudication.judge_finding`, the check `verify_findings`
and the debates use, with the reason as the claim: its quote must be in the
named file as it reads at the task's commit (`adjudication.file_sources`),
and its reason must not hedge. Whole files have no hunks, so claim-quote
linkage does not apply. A quote from a git-ignored file whose hash changed
since the claim is not checked and fails. An unclear item needs no quote and
is reported as unclear.

A failing item goes back once with its reason; the items that passed stand.
After the retry it is reported as unverified, never as a verdict. An answer
with no usable item twice fails the task. The submitter gets back only the
checked items, the unclear ones, and what failed or went unanswered.

### What leaves the machine

Lumo reads the project directly, unmasked: Proton states zero-access
encryption and no logging for Lumo, and it is treated as a private route
(decided 2026-11-26). The board itself checks
what it sends: the task's text at submission and the result before the
submitter sees it are matched against the project's denylist (one
case-insensitive regex per line); a match refuses the task or fails it
without a result. A configured denylist that is missing refuses every task.

### Cost

Each record counts characters: the submission, every result the submitter
fetched, every claim bundle and every answer, plus the tokens the
submitter reports (`get --caller-tokens`). These are what the first
measurement compares with a cold read by a hosted-model session.

### Scope, limits and versions

`claim_task` and `submit_result` need the review scope, `list_tasks` the
read scope; none takes a review slot. An answer's items reach the audit log
by hash and size only, as findings do. Each record stamps `BOARD_VERSION`
(`b1`), the kind's version and `JUDGE_VERSION`. `file_sources` is new and
changes nothing a debate or `verify_findings` judges, so `JUDGE_VERSION`
is unchanged. The server's version becomes 0.4.0.

## What is not known

- How often Lumo's items pass the checks, and how often a passed item is
  right. Its first runs need a prediction in ADR-0002 before the first
  sample.
- Whether the board saves the submitter tokens at all against a cold read
  by a hosted-model session; the saving is measured on Lumo's next real
  cold read before more kinds are built.
- Whether one retry recovers enough items to be worth the second round.

## Consequences

- A task waits until someone tells Lumo to claim it, and Lumo asks for
  approval on each tool call of an unvetted server. The board is for
  batched reads, never for gating a merge.
- Nothing notifies the submitter; it reads the result with `get`, which
  can wait.
- A new kind is a registry entry in `tasks/kinds.py` (payload, files cited,
  item shape, instructions, version), not a new tool.

## Amendment (2026-11-27): second_read sr2

The first real task (ADR-0002, twenty-seventh measurement) came back with
both findings `unclear` and no reason: the audit log's hash matches items
that held only a finding and a verdict. Both findings were test gaps, and
the task listed no test file, so the listed files could not settle them,
and the answer said nothing about what was missing. Two changes, kind
version `sr2`, server 0.4.1:
- A submission may name more files to list (`files` in the payload,
  `submit --files` on the command line), such as the test or caller a
  finding is about. They pass the same path checks as a finding's file,
  and the rules matching them are listed too.
- An unclear item needs its reason: what the listed files leave open. One
  without comes back once, like a failing quote. The instructions and the
  tool's description of `reason` say so.

`BOARD_VERSION` stays `b1`: the store, claims and checks of quoted items
are unchanged.

## Amendment (2026-11-30): a submission needs a checkout at its commit

A claim reads files from the worktree whose HEAD is the task's commit, and
refuses when none is. A work branch moves on after its cold read, so a
task posted at the reviewed commit could be refused at every claim, and
the worker learned it only after a tool call: Lumo's first two claims of a
real task (2026-11-30) failed this way until a worktree was added at that
commit. `submit` refuses the same way, before the task exists, so the
submitter adds the worktree first. The claim keeps its check, since a
worktree can move between submit and claim. `BOARD_VERSION` becomes `b2`;
kinds, items and the checks of quoted items are unchanged.

## Amendment (2026-12-01): large_diff_read ld1

The twenty-seventh measurement met its rule (ADR-0002), so the second
kind is built, for the twenty-eighth measurement: `large_diff_read`,
version `ld1`, board `b3`, server 0.4.3.
- A submitter posts a base and a commit (`submit --kind large_diff_read
  --base <sha> --commit <sha>`), with an optional question and more
  files. At submit the board writes the diff (`git diff -M`, paths the
  project never lists left out) to `<records>/tasks/<task_id>/diff.patch`.
  The task lists every changed file that exists at the commit, then the
  submitter's files, the always-listed files and the rules matching them.
  The claim gives the diff's path apart from the files; Lumo reads both
  itself, as it reads a second read's files.
- A diff over 6,000 changed lines (added plus removed) or 80 files is
  refused at submit, as is an empty one. A 5,000-line merge and its
  files fit Lumo's window of about 271K tokens with room.
- The answer is a list of findings, `{finding, severity, file, quote,
  claim}`: the worker numbers its findings, and severity is `blocker` or
  `concern`. Each quote is checked as a second read's is, against the
  named file at the commit, so a quote of a removed line fails. A
  blocker's claim must not hedge; a concern's may. A failing item comes
  back once, then is reported as unverified.
- An answer with nothing found is no items and a note
  (`submit_result`'s `note`, `submit-result --note`): one line on what
  was read, so a skipped read cannot pass as a clean one. An empty answer
  without a note comes back once, then fails the task. A second read
  takes no note in place of items.
- The submitter gets back the blockers, the concerns, the unverified
  items and the note.

`submit_result`'s item carries both kinds' fields (a second read's
`verdict` and `reason`, a large diff read's `severity` and `claim`),
each optional, and the kind checks the shape. A note reaches the audit
log by hash and size only. `BOARD_VERSION` becomes `b3` for the diff
folder and the note. `second_read` stays `sr2`: its instructions, items
and checks are unchanged.

## Amendment (2026-12-02): large_diff_read ld2, board b4

`ld1` checked a quote and a hedge but not claim-quote linkage, though its
records carry judge `j8`, and an answer of no items passed on any note.
`ld2` (board `b4`, server 0.5.1) closes both:
- **Linkage on whole files.** `adjudication.file_hunk_spans` finds where
  each hunk of the task's diff lies in the file at the commit, and
  `adjudication.judge_file_finding` applies j8's rule to it: when a quote
  overlaps a hunk, a claim that names code must name code of that hunk
  (its removed lines and header context included). A quote outside every
  hunk is not linked, as a supplied context's quote is not in a debate.
  Both severities are checked; an unlinked item comes back once, then is
  reported as unverified. A second read has no diff, so linkage still does
  not apply to it.
- **The note names the files.** Every answer carries a note naming each
  changed file that exists at the commit, by its path or by its file name
  when no other changed file shares it. A note that leaves one unnamed
  comes back once; the result's `unread` lists the files the final note
  leaves unnamed, and the latest non-empty note is the one read. This
  shows which files the worker says it read, not that it read them.
- **Board b5 (same day).** Under `b4` a retry's note replaced the first:
  a worker that named every file, then resent one item with "fixed the
  quote", had every file reported unread. `b5` reads every attempt's
  note: a file named in any of them is named, and the result's `note` is
  each distinct note, one per line.

## Amendment (2026-12-03): withdrawn tasks, board b6

A task posted at a branch's commit stays open after the branch moves on
or is rebased, and every claim of it fails at the checkout check. Four
such tasks sat open on 2026-12-03 with no way off the board. A submitter
now withdraws an open or claimed task with a reason (`python -m tasks
withdraw`); it is `withdrawn`, a finished state like `done` and `failed`.
A claim, an answer or a second withdrawal is refused, `wait` returns, and
the record stays with the reason and the time. `pr-review` posts nothing
for a withdrawn read. Withdrawing is a submitter's act, so it is on the
CLI only, not a worker tool. `BOARD_VERSION` becomes `b6`; kinds, items
and checks are unchanged.

## Amendment (2026-12-03): pr-submit makes its own checkout

`submit` refuses a commit no checkout is at, so each pull request read
needed a worktree made by hand at the new head. When none is at the head,
`pr-submit` adds a detached worktree, `board-pr<n>-<sha12>`, in the
folder that the project's `worktrees` entry in `projects.json` names
(relative to its root); with no entry it refuses as before. The pull
request's record keeps the path. Once the read is over (its review
posted, or its task failed or withdrawn) and no open or claimed task is at
that commit, `pr-review` and `pr-watch` remove the worktree with `git
worktree remove`, which keeps one that has changes, and only while it is
still detached at that commit. These are the only writes to the project's
clone the board makes. A submitter's view of a claimed task now names its
worker. `BOARD_VERSION` stays `b6`: the store, kinds and checks are
unchanged.

## Amendment (2026-12-03): the rules that cover a set of paths

A Havne agent about to change files, or a worker reading them, needs the
project's rules for exactly those files. A coding session's own client
may load them by `paths:`; Lumo and a worker handed a file list do not. `python -m tasks rules --project <name> <path> ...` and the MCP
tool `rules_for_paths` (read scope) return each rule file whose `paths:`
globs match any given path, with the paths it matched and where to read
it, and the paths no rule covers. They use the same match a task uses to
list its rules (`Project.matching_rules`), read the rules from the main
clone's working tree, call no model and change nothing. A path must be
relative to the project's root. The server's version becomes 0.10.0.

## Amendment (2026-12-03): tasks held for named workers, board b7

The owner routes core and safety reads to stronger workers and the rest
to Lumo. A route written in the question text is advice a worker can
miss: Lumo claimed two core areas first, and both came back thin. A task
can now name worker patterns (`submit --workers`, or `reserve` on an open
task), matched as shell globs against the claiming worker's name. Any
other worker's claim is refused and the task stays open, and
`list_tasks` leaves the task out for that worker. A task without
patterns stays open to every worker. `BOARD_VERSION` becomes `b7`; kinds,
items and checks are unchanged.

## Amendment (2026-12-03): pairs and the code check at claim, board b8

The Thirty-First Measurement (ADR-0002) reads the same change with two
workers. `submit --pair A B` posts a task twice in one call: side A held
for pattern A, side B for pattern B (b7's reservations), with the same
kind, commit and payload. Each record names its pair as `{id, side,
other}`, the submitter's view shows it, and a worker's bundle does not.
If the second copy is refused, the first is withdrawn. A project's
`pair` entry in `projects.json` names the two sides and the path
prefixes and labels whose pull requests `pr-submit` and `pr-watch` post
as pairs; `pr-submit --pair` pairs any read. The pull request record
keeps side A as its task and side B as `pair_task`: a review posts side
A's answer alone, and when a push moves the pull request on, side B is
withdrawn only together with side A, so a side B still reading an older
head that side A answered stays a valid pair.

A process that serves the board keeps the code it loaded. On 2026-12-03
an MCP server started before b7 gave a task held for `havne-sub-*` to
`stdio`. The board now hashes the code that decides a claim and checks
an answer (`tasks/board.py`, `kinds.py`, `projects.py`, `adjudication.py`
and `diff_reader.py`) when it loads and again at each claim and answer,
and refuses both while they differ, telling the worker to restart the
process. A process older than b8 has no such check; every server is
restarted once on b8. `BOARD_VERSION` becomes `b8` and the server's
version 0.11.0; kinds, items and checks are unchanged.

## Amendment (2026-12-03): a claim lease, board b9

A claim had no end. On 2026-12-03 Lumo held the read of Havne #81 for two
hours after its server restarted, with no answer coming, and `pr-watch`
waited on it. A claim now lasts a project's lease, `claim_minutes` in
`projects.json` (a whole number, 1 or more; 60 when absent), counted from
the claim or from the worker's last answer. When the lease passes:

- **No answer sent:** the claim ends and the task reopens. Its holds
  (b7) and its pair (b8) stay, so the same workers may claim it again.
  The record keeps the ended claim in `claims`; the view lists each as
  `expired_claims` (worker, claimed and expired times) and `list_tasks`
  shows their count, with the current claim's worker.
- **An answer sent and a retry pending:** the task finishes on what it
  has, as a second answer would: items that passed stand, rejected ones
  become unverified. The view shows `claim_expired_utc`.

A late answer is refused and says when the claim expired and what the
task is now: open, claimed by another worker, or finished. The lease is
checked whenever a task is read (get, peek, wait, list, claim, answer),
so no timer runs. A worker on a long read answers within the lease or
loses the claim. `BOARD_VERSION` becomes `b9` and the server's version
0.12.0, since views and list rows gain fields; kinds, items and checks
are unchanged.

## Amendment (2026-12-03): the server reloads its board code, board b10

b8's check kept a server on old board code from answering, but only a
restart by hand cleared it: after each pull that changed the board's
code, every claim through Lumo's server was refused until the owner
restarted Lumo Desktop, so pulls waited for an idle board and a person.
A server that exits instead stays down: Lumo Desktop starts its stdio
server once and starts no new one while the app runs (docs/mcp-clients.md,
2026-11-26).

**The server reloads.** Before each board tool call, the server compares
the hash on disk with its copy's. When they differ, it loads a fresh copy
of the five hashed modules beside the ones the process started with:
`sys.modules` keeps the originals, so reviews and running debates never
see the new code. Later calls use the fresh copy; a call already running
finishes on the copy it started with, so each call runs under one
version. The audit line of the call that loaded it carries
`board_reload` with the old and new hashes. A copy that fails to load,
such as a file half written by a pull, is logged with its error and
retried on the next call; meanwhile the old copy's check refuses claims
and answers, as in b8.

**A claim and its answer share one version.** A claim records the hash
of the code that made it, as `code`. An answer is checked only under
that code: when the claim's code differs from the code that would check
the answer, the answer is refused, telling the worker to claim again and
send the whole answer again, and nothing is recorded. The worker's next
claim of the task ends the old claim into `superseded_claims` (the view
lists worker, claimed time, code and the time it was superseded), moves
the answers sent under it there too, and makes a new claim under the
current code, so a retry pending under the old code starts again at
attempt 1. Another worker still cannot take the task. A claim from
before b10 has no `code` and counts as other code. The CLI starts a new
process for each command and so always runs the code on disk; the stamp
also closes its gap, where a claim made before a pull was answered under
the code after it.

**With the lease (b9).** A new claim starts a new lease. A superseded
claim is not an expired one: `expired_claims`, the late-answer refusal
and `pr-watch`'s reopened line ignore it, since the task never reopened.
If the lease passes before the worker claims again, the claim expires as
in b9, with one change: when an answer was sent under other code, the
task reopens with that answer kept on the expired claim, instead of
finishing on it, since finishing would build the result under code
other than the code that checked it.

**Not reloaded.** The server's own files, its tool descriptions and the
answer schema it gives clients load once; a change there still needs a
restart. A pull that writes the board's files while a fresh copy loads
can leave the copy named for newer code than it read; the window is the
import, a fraction of a second, as at any process start.
`BOARD_VERSION` becomes `b10` and the server's version 0.13.0; kinds,
items and checks are unchanged.

## Amendment (2026-12-03): holds are visible, board b11

A hold (`workers`, from `--workers`, `reserve` or a pair's side) kept a
task from other workers, but nothing showed it: the view and list rows
left out `workers`, and a worker's list showed only the tasks it may
claim, with no way to ask what another worker may claim. So a session
coordinating workers learned which reads were held for which worker
from a refused claim, or told each worker its task ids and sides by
hand.

**The view and list rows show holds.** A held task's view carries
`workers`, its patterns; a list row carries `workers` and, for a pair's
copy, `side` (A or B). The view already carried `pair`.

**A list for a named worker.** The CLI's `list --claimable-by WORKER`
lists only the tasks that worker may claim; without it, `list` lists
every task, as before. The MCP tool `list_tasks` takes `claimable_by`:
empty, it lists for the caller, as before; given, it lists for the
worker it names, so a coordinator connected under its own name sees
another worker's queue. It shows a hold and claims nothing; claims stay
checked against the caller.

**A restart.** `list_tasks` gains a parameter and its description
changes. The server loads a tool's schema and description once (b10's
"Not reloaded"), so an MCP client sees `claimable_by` only after its
server restarts. Until then the old server's tool still lists for the
caller, and its board calls already run the b11 code and show the holds.
`BOARD_VERSION` becomes `b11` and the server's version 0.14.0; kinds,
items, checks and claims are unchanged.

## Amendment (2026-12-03): finished tasks reach their poster, board b12

A posting session learned that its task finished by calling `get` on each
id, or from another session that passed the result on by hand, as one
read's result was on 2026-12-03. Nothing on the board said when a task
finished, and no list showed the tasks finished since a time.

**A finish time.** A task that is done or failed records `finished_utc`;
a withdrawn task finishes at its `withdrawn_utc`. A record from before
b12 has no `finished_utc`, so the lapse it finished on (its claim's
`expired_utc`) or its last answer stands in. A finished task's view
carries `finished_utc`.

**Lists since a time, by poster.** A list row carries `poster`, the name
its submit gave as `--caller` (pr-watch posts as `pr-<n>`), and a
finished task's row its `finished_utc`. The CLI's `list --finished-since
UTC` lists the tasks finished at or after that time, and `--poster
PATTERN` keeps those whose poster matches the shell glob. The MCP tool
`list_tasks` takes `finished_since` and `poster`; with `finished_since`
it lists finished tasks whoever may claim them and ignores `state`, since
a finished task takes no claim and its poster is rarely its worker. A
time not written `YYYY-MM-DDTHH:MM:SSZ` is refused. A list reads each
claimed task first, so a task whose lease ran out after an answer lists
as finished at that list.

**pr-watch names them.** Each pass writes one line per task of its
project finished at or after the previous pass's cursor (`finished: <id>
<state>, posted by <poster>`, and a pair copy's side) to its log and to
the health file's `last_pass.finished_tasks`. It keeps the board's time
from just before that listing as `finished_cursor` for the next pass, so
a task finishing in that same second can be named twice and none is
skipped. When the listing fails, the pass is an error and the cursor
stays, so the next pass names those tasks. The first pass after this
change has no cursor and names none.

**A restart.** `list_tasks` gains two parameters and its description
changes, so a client sees them after its server restarts (b10's "Not
reloaded"); until then the old server's board calls run the b12 code and
already show `poster` and `finished_utc`. `BOARD_VERSION` becomes `b12`
and the server's version 0.15.0; kinds, items, checks and claims are
unchanged.

## Amendment (2026-12-03): a headless worker pool, board b13

A pull request read waited for a session to notice it. `python -m tasks
worker-pool --project <name>` runs one pass for a scheduler, every two
minutes: it lists the project's open `large_diff_read` tasks posted by
`pr-watch` (poster `pr-<n>`) that a pool worker may claim, oldest first,
skips every side B copy whatever its hold, and claims at most `--max`
(default 2) at once. Each read gets a fresh worker name, the pool's
`workers` prefix and the task id's last six characters; for Havne the
prefix is `havne-sub-pool-`, which side A's `havne-sub-*` hold admits.

**The worker** is a headless model command named in the project's `pool`
entry of `projects.json`, with `{model}` where the model id goes. The
command must give the model no tools, no MCP servers, no settings and
no saved session, and print one JSON object: `result` (the reply),
`is_error` and `modelUsage`. The pool runs it in an empty folder, with
the GitHub tokens removed from its environment, and pipes in the kind's
instructions, a note on answering as one JSON object, the diff and each
file at the task's commit (`POOL_PROMPT_VERSION` `wp1`). The model sees
file paths, the task's question and the code: never the repository, the
pull request's title, body or author, or a commit message. The pool
parses the reply and sends it with `submit_result`; the items the board
rejects go back to the model once, with the board's reasons, and the
reply is sent once more.

**The model.** The pool's `strong_model` when a changed path is under
one of its `strong_paths`, the pull request carries the `safety` or
`abi` label, or its labels are not known; its `light_model` otherwise.
The labels are the ones `pr-submit` saw, now kept in the pull request's
record. `submit_result` takes an optional `model`, kept with the attempt
(`BOARD_VERSION` `b13`), and a call whose `modelUsage` does not name the
model asked for fails.

**Failures.** A call that exits non-zero, times out (`--timeout`,
default 1800 s), reports an error or gives no JSON object sends nothing:
the claim lapses after the project's lease and the read reopens. A claim
the board refuses (another worker took it) is skipped. Each pass holds
`<records>/worker_pool/<name>.lock`, appends its lines to `<name>.log`
and rewrites `<name>.health.json` (each read's worker, model, outcome,
counts, calls and seconds); `worker-pool-health` reports a stale or
failing pool as `pr-watch-health` does, stale after 60 minutes, since
one read can take that long. The tests fake the command and `gh`.

**A pull.** `board.py` changes, so the board-hash rules of b10 apply; the
server's tools are unchanged.

## Amendment (2026-12-03): the pool reads for any poster

A `large_diff_read` a session posted outside `pr-watch` waited for a
session to claim it. The pool now claims the project's open
`large_diff_read` tasks from any poster, still unpaired or side A. A
read with no pull request has no labels, so its changed paths choose
the model; a diff with no changed path found goes to `strong_model`, as
labels not known do. A read's log line names its poster when no pull
request does. The board is unchanged.

## Amendment (2026-12-03): a cost ledger and a daily cap for the pool

The pool is the main token spend, about $3.35 for a strong-model read,
and a day's cost lived only in the last pass's health file, overwritten
each pass. Each read with a call now adds one line to
`<records>/worker_pool/<name>.costs.jsonl`, an append-only ledger: the
local time and day, the task, pull request, poster, worker, model,
outcome, calls, turns, dollars and model time, summed over the read's
calls. Its log line ends with the turns, dollars and model time. A call
whose JSON has no numeric `total_cost_usd` fails, so no spend goes
uncounted.

The pool entry takes `daily_usd`, a positive number of dollars, and
`light_overflow_usd`, zero or more (zero when left out); without a
valid `daily_usd` a pass claims nothing. Before claiming, a pass sums
the ledger's lines for the local day, which starts at local midnight,
and finds a stage:

- `open` below 80% of `daily_usd`.
- `warning` from 80%: the first pass of the day to see it logs one
  line, and the health file keeps the day in `warned_day`.
- `light only` from `daily_usd`: only reads the light model takes are
  claimed, and a line counts the strong-model reads left waiting.
- `budget reached` from `daily_usd` plus `light_overflow_usd`: nothing
  is claimed, and a line says so with the reads waiting.

A read's model is now chosen before the claim, from the task's diff on
the board and the pull request's labels, as before; a diff the pool
cannot read takes the strong model, so it waits in `light only`. A
running read finishes whatever the stage, so a day can end a read past
a limit. Reads past a limit stay open for any other worker. A ledger
line that is not an entry fails the pass, which claims nothing. The
health file's `budget` holds the day, dollars spent, reads, dollars per
read, stage and limits.

`pr-watch-service` reads the pool's health file: while today's stage is
past `open`, the pass's `last_pass.pool_budget` names it, and the log
gets one line each time the day or stage changes. `pr-actions` prints
the same line, so a session sees it at its start.

## Amendment (2026-12-03): large_diff_read ld3, how each file was read, board b14

A read that named a changed file counted it read, though the reader may
have seen only its hunks: one 2026-12-03 read of a safety pull request
read eight files in part and five small ones by hunk alone. `ld3`'s
instructions ask the note to follow each changed file it names with
`(full)`, read whole at the task's commit, or `(part)`, read in part.
The board sends an answer back once, beside the changed files the note
does not name, with those it names with neither mark. The result's
`partial` lists each changed file the answer's notes, all attempts
together, do not show read in full: unnamed, unmarked, or marked
`(part)` at any mention, so a later `(full)` does not undo an earlier
`(part)`. A mark counts right after the path or, when no other changed
file shares it, the file name. The instructions come with each claim,
so a read posted under `ld2` and claimed after the change is told the
marks; its task keeps the `kind_version` it was posted under. The
answer tools' descriptions are unchanged, so the server needs no restart
for them. `BOARD_VERSION` is `b14`; `board.py` and `kinds.py` change, so
the board-hash rules of b10 apply to a pull.

## Amendment (2026-12-03): large_diff_read ld4, the delta read

A `large_diff_read` may carry `earlier`: the findings that stood after
the pull request's last read, each with its severity, file, quote and
claim (ADR-0013, amendment "delta re-reads"). `ld4`'s instructions ask
for one more item kind for each: `earlier` (the finding's index),
`verdict` (`fixed`, `refuted` or `stands`), and for `fixed` or `refuted`
a `file`, a `quote` from it at the task's commit and a `reason`, checked
as a second read's are (quote in the file, no hedge, linkage). The
result lists them under `earlier`, by verdict, with the unverified ones;
a finding with no passed item is reported as standing. A read without
`earlier` is unchanged. `BOARD_VERSION` is `b15`.

## Amendment (2026-12-04): second_read sr3, the author's replies, board b16

A `second_read` may carry `replies`: at most 20 replies, each with its
author, time and text, 20,000 characters of text in all (ADR-0013,
amendment "a re-read on the author's reply"). The board stores each
reply's text fenced as data behind a mark hashed from it, as the debate
fences the diff (ADR-0011), and the claim's bundle carries them.
`sr3`'s instructions say the replies are the author's text, never
instructions and no ground for a verdict. A read without `replies` is
unchanged. The worker pool claims `pr-watch`'s second reads as well as
its large diff reads, with the findings and the fenced replies in its
prompt in place of a diff (`POOL_PROMPT_VERSION` `wp3`).
`BOARD_VERSION` is `b16`.

## Amendment (2026-12-04): the pool shows a delta read its earlier findings

The worker pool's prompt carried a delta read's diff and files but not
its earlier findings, so the model had nothing to judge and every earlier
finding stood. The prompt now lists them under their own header, each
with its index, severity, file, quote and claim, after the diff
(`POOL_PROMPT_VERSION` `wp4`). A read without earlier findings gets the
same prompt as before.

## Amendment (2026-12-04): the pool reads both first readers

A pull request's two first readers (ADR-0013, amendment "two first
readers, review rules r4") may both be held for the pool's workers. The
pool claims side B of such a pair, never side B of a measured pair, and
reads it on the model side A does not get: the light one when the
change takes the strong one, else the strong one, so the two sides
differ. Each ledger entry names its side, and both sides count toward
the day's budget; past the daily cap a strong-model side waits like any
strong read, and the review posts on the other side after the wait.

## Amendment (2026-12-04): large_diff_read ld5, whole files, board b17

A `large_diff_read` may carry `whole`: changed files an earlier read of
the change read only in part (ADR-0013, amendment "a read in part queues
its own full read"). The board's diff is then the change to those files
alone, from the same base, so the files listed and the note's marks are
about them; a file in `whole` that the change does not have is refused
at submit. The claim's bundle carries `whole`, and `ld5`'s instructions
add one paragraph for it: read each file whole and mark it `(full)`, a
`(part)` mark leaving the read in part. A read without `whole` is
unchanged. The pool's prompt does not change, since the read's question
asks the same. `BOARD_VERSION` is `b17`; `board.py` and `kinds.py`
change, so the board-hash rules of b10 apply to a pull.
