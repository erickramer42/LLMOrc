# Task Board Claims

How a worker takes a task: the lease, one claim per worker, worker names, claim order and stranded tasks.

## ADR-0022: Claim Lease, One Claim per Worker, the Pool as Fallback

Status: Superseded by ADR-0029 in the shared stdio name; the rest stands
Date: 2026-12-05
Supersedes: ADR-0006

A claim once had no end and one worker could hold any number: the board showed
nine open claims of the stdio worker at once, 10 of its 40 pull request claims
ended unanswered at the lease and 6 were claimed again by the same worker, and
`scripts/main_pull.py` refused a pull while any task was claimed. No heartbeat
or extend call is added: a lease that a call renews keeps a stuck worker's
claim alive.

**The lease.** A claim with no answer within its lease ends, counted from the
claim or the worker's last answer, and is checked whenever the task is read
(get, peek, wait, list, claim, answer), so no timer runs. The lease is the
project's `claim_minutes` (a whole number, 1 or more; 60 when absent) or, for a
worker whose name matches a pattern in `worker_claim_minutes` (pattern to whole
minutes, first match in file order), that pattern's minutes. When it passes:

- *No answer sent:* the claim ends and the task reopens, its holds and pair
  kept. The record keeps the ended claim in `claims`; the view lists
  `expired_claims` (worker, claimed and expired times) and `list_tasks` shows
  their count with the current claim's worker.
- *An answer sent and a retry pending:* the task finishes on what it has: items
  that passed stand, rejected ones become unverified; the view shows
  `claim_expired_utc`.

A late answer is refused and says when the claim expired and what the task is
now (open, claimed by another worker, or finished). A worker on a long read
answers within the lease or loses the claim.

**One claim per worker.** `claim` refuses while the worker holds a live claim
on another task, naming that task and when its claim ends; claiming the held
task again returns it. A claim takes a lock file per worker
(`worker_<hash>.lock` beside the tasks) before it checks, so two calls at once
from one worker cannot both pass. The pool names each of its workers after its
task, so the rule binds the MCP workers. A worker that drops a task takes no
other until the lease ends; there is no release call.

**The pool as fallback.** When a claim on a pull request read (poster `pr-<n>`)
ends with no answer, the read is neither held nor paired, the project has a
`pool` and the worker is not one of the pool's, the board holds the read for
the pool's workers (`<prefix>*`) and records the fallback (worker, pool
pattern, time) in `fallbacks`. The expired worker no longer lists it and its
late answer is refused with the hold named. A held or paired read keeps its
holds, since they are a choice or a measurement; any other read reopens. A
fallback ends, and the read is open to every worker again, when the pool's pass
holds the read back for its budget (reached, or light only and the read takes
the strong model; the pass logs `returned to every worker (<why>): <task ids>`),
when the pool's own claim on it ends with no answer, or when `reserve` holds it
for other workers. No paid read starts while another claim on the same read
stands: the pool claims only open reads. A read held back by a reservation
(ADR-0023) keeps its fallback.

**main_pull.** A claim made under other board code is refused at its answer and
the worker claims again and sends the same answer (`BoardReloadTests` in
`tests_mcp/test_server.py`), so a stdio answer in flight survives a board-code
pull at the cost of one `claim_task`. The pool's pass is a separate process
that does not reload: its answer under the old code is refused and the read's
spend is lost. When the board's code changes, `main_pull` holds the pass lock
of every project with a pool across the merge, so a running pass refuses the
pull and a pass due meanwhile skips as busy. It does not refuse for other
claims; it names them in its line, and for a change to the server's files the
server is restarted once its worker's claims end. A claim left by a failed pool
pass does not hold back `main_pull`; a board-code change reopens its read
instead of finishing it on the items that passed.

## ADR-0029: A Worker Name per Local Client

Status: Superseded by ADR-0030 in the form of the `worker` argument; the rest stands
Date: 2026-12-05
Supersedes: ADR-0022

Every local MCP client was the worker `stdio`, so one client's live claim
refused every other's; 12 claims on two other reads were refused behind one
unfinished 242 KB read. Over stdio the MCP session, the server process and the
client info are one: Lumo Desktop starts one server for the life of the app and
every chat shares it, so none of them tells two chats apart.

- **The name.** A stdio call works as a name the worker gives (ADR-0030), else
  as the server process's own name, `stdio-<8 hex digits>`, made once at
  start. Over HTTP the worker stays the token's id and a `worker` argument is
  refused.
- **One claim per name.** ADR-0022's rule and lock apply to each name; a claim
  is answered under the name that made it.
- **A client that is gone** keeps its claim until the lease ends, then it falls
  back or reopens; a restarted server has a new name, so a stuck claim no
  longer blocks the restarted client.
- **Patterns.** A worker pattern `stdio` also matches every `stdio-*` name,
  wherever workers are matched: a task's `workers`, `reserve`, `--workers`, a
  split part, `worker_claim_minutes` and `split.workers`. A glob such as
  `stdio*` matches as a glob. Pool names, the pool's fallback pattern and
  pr-watch are unchanged; a review still names any `stdio` worker "a local MCP
  client (stdio)".
- **The caller** stays `stdio` for reviews, rate limits and the audit line's
  `caller`; a task tool's audit line adds `worker`, the name it ran as.

Chats that pass no name share the app's process name. A claim made before a
restart cannot be answered after it and ends at its lease.

## ADR-0030: A New Worker Name Tool

Status: Accepted
Date: 2026-12-05
Supersedes: ADR-0029

Every Lumo chat passed `lumo-1`, the example name in Lumo's skill: a model told
to make up a name copies the example it is shown.

- **The tool.** `new_worker_name` takes no arguments and returns `{"worker":
  "stdio-<16 hex digits>"}`, random per call, so unique across calls and server
  restarts. Its description says to call it once at the start and pass the
  result, unchanged, as `worker` on `list_tasks`, `claim_task` and
  `submit_result`. It reads and writes nothing on the board; its audit line
  names the worker it made. Over HTTP it is refused, as `worker` is.
- **The argument takes what the tool returns.** A `worker` that starts with
  `stdio-` followed by a valid name (1 to 40 letters, digits, `.`, `_` or `-`,
  starting with a letter or digit) works as given; any other valid name works
  as `stdio-<worker>`. `stdio-x` and `x` are the same worker; `stdio-` alone is
  a name like any other.
- A name from the tool is lost with the chat that held it; its claim ends at
  its lease. A client's instructions name `new_worker_name`, not an example
  name.

## ADR-0042: Stranded Tasks and Hand-Off to Named Workers

Status: Accepted
Date: 2026-12-05

A reader that stops mid-read leaves its claim open until its lease ends, and a
split read's later parts wait for a worker the pattern matches; with none
running they wait out the lease and fall to a pool that may be out of budget.

- **`python -m tasks stranded [--minutes 30]`** prints each claim with no claim
  or answer for the minutes (task, read and part, pull request, worker, claimed
  time) and each open split part held for patterns no live worker matches, idle
  for the minutes. A live worker claimed or answered any task within the
  minutes. A part's idle time runs from the later of its read's last claim or
  answer, its reservation (`reserve` stamps `reserved_utc`) and its fall back to
  the pool.
- **A claim is withdrawn, not the task.** `Board.release` ends a claim with no
  answer sent: the task reopens with the same id, the claim and its reason kept
  under `withdrawn_claims`, and the worker's late answer is refused with the
  reason. A claim whose answer waits on a retry is refused, so it finishes on
  that answer at its lease. The read keeps its id, so no fresh read is spent
  (a fresh read is at most two per head) and the pull request's record still
  names it.
- **`python -m tasks hand-off <task_id> --to <prefix>`** takes a pull request
  read (or the read of a part named) and its unfinished tasks: a split read's
  open and claimed parts, else the read. It withdraws each claim idle past
  `--minutes` with `--reason` (a default names the minutes and the workers),
  leaves a fresher claim with its worker, reserves the rest in order for
  `<prefix>-<pr>a`, `b`, and so on, about four tasks each in even groups,
  skipping a name any task already names, and prints a brief per worker: the
  claim and submit commands, each task's own scratch file, every listed file
  read whole, the note's exact `(full)` and `(part)` marks, and never an
  `m36-hold` read.
- **Refused:** a read no pull request posted (an experiment read) and either
  side of a pair, whose readers are measured.

## ADR-0050: Claim Classes, with Aging as the Starvation Bound

Status: Accepted
Date: 2026-12-06
Supersedes: ADR-0021

The board is a pull queue: a pull request read (poster `pr-<n>`) sits on a
release path and an experiment read (a measurement's batch, any other poster)
has no one waiting hour by hour. Strict priority starves the lower class while
pull request reads keep arriving.

- **Two classes.** A worker's list (`list --claimable-by`, `list_tasks` for its
  caller, the worker pool, and the pool budget's reservation) puts first (1)
  pull request reads and every other task posted `AGING_MINUTES` (240) or more
  before the list is made, then (2) every other task.
- **Within a class, oldest first** by post time; a split read's parts keep
  their read's post time and go in part order. The limit applies after the
  order. A list with no worker stays newest first.
- **Aging is the starvation bound.** A task joins the first class at its own
  post time, so once it is 4 hours old nothing posted after it is listed ahead
  of it; its wait is at most 4 hours plus the time workers take to clear
  earlier first-class work and end the claims they hold. An experiment read
  goes ahead of a pull request read only when posted earlier and 4 hours old.
- **Holds are eligibility, not priority.** A task held for workers (a
  reservation, a pair's side, a split part, the pool's fallback) is listed only
  to the workers it is held for; the order applies within what a worker may
  claim.
- **No preemption.** A worker holds one claim for its lease.
- **A stale read goes to the pool.** An open pull request read (not a split
  part, not a pair's side) posted `pool.stale_minutes` (15) or more before the
  list, with no claim holding it, is listed to and claimable by the pool's
  workers whatever its `workers` list or reservation says. The pool's claim
  holds it for the pool as a fallback (ADR-0042) whose entry carries
  `stale_minutes`, and the pass logs and sends one inbox line for it. A claimed
  task is never taken, and a read the pool took once is not taken again after
  its fallback ends.
- **Fail closed.** A task whose poster is not `pr-<n>` is second class; a post
  stamp that does not parse never ages.
- **The action list** keeps only pull request reads, held ones included;
  experiment reads stay in the pass's waiting lines and the health file.
- `AGING_MINUTES` is a constant in `tasks/board_records.py`; a change to it is
  a new ADR. The order needs no state beyond each task's post time.

## ADR-0075: A Claim Makes the Worktree a Moved Checkout Left Behind

Status: Accepted
Date: 2026-12-11

A task is posted only when a checkout has its commit as HEAD (ADR-0006), but a
read waits for a worker, and the checkout it was posted against can move on in
that time (the author's worktree takes the next push). The claim then refused
with "no checkout of the project is at the commit" and the read sat open until
its poster made a worktree by hand; a local client's claim of a pull request
read (stdio) failed this way on #229.

- **A claim finds or makes the checkout.** The claim looks for a checkout at the
  task's commit as before. With none, and with a `worktrees` folder named for
  the project, it adds a detached worktree `board-claim-<sha12>` there through
  `Project.add_worktree`, the call `pr-submit` and the pool's shadow reads make,
  and the bundle's `checkout` is that path. With no `worktrees` entry the claim
  refuses as before.
- **One worktree per commit.** A later claim, by any worker or of the pair's
  other side, finds the worktree through the checkout lookup. The claim record
  keeps `worktree` only for the claim that made it.
- **Pruned with the read.** `pr-review` and `pr-watch` remove a worktree a claim
  made for a pull request read by the rule ADR-0006 gives `pr-submit`'s: the
  read is over (review posted, task failed or withdrawn), no open or claimed
  task is at its commit, and the worktree is clean and still detached there.
- **Pruned with any other task.** When a task that is not a pull request read
  finishes (done, failed or withdrawn), the board removes the worktrees claims
  of finished tasks at that commit made (`tasks/board_worktrees.py`, run where
  the board writes the finished task), unless a task at the commit is still
  unfinished; the last task to finish at the commit removes it. A worktree
  with changes or moved off the commit stays, and the board never forces a
  removal.
- **Cheap and fail-soft.** The scan reads task files only when the project's
  `worktrees` folder holds `board-claim-<sha12>` for the finished task's
  commit; a finish with no such worktree reads nothing. A task file that is
  not an object or lacks `commit`, `project`, `state` or `caller` is skipped.
- **A dirty checkout is passed over.** A checkout at the commit with
  uncommitted changes to a listed tracked file (an author still editing on
  that branch) is not read: with a `worktrees` folder the claim uses its own
  `board-claim-<sha12>` there, made if missing, and leaves the author's tree
  alone; without one it refuses for the changes as before. Pull request reads
  of #234 sat unclaimed this way.
- **Unchanged.** The rule files, hashes and checks do not move.

`BOARD_VERSION` is `b30`: a claim record may carry `worktree`, a fallback `stale_minutes`.

## ADR-0089: A Deterministic Keeper Keeps the Lumo Desktop App Working the Board

Status: Accepted
Date: 2026-12-13

Lumo desktop, a Tauri app on WebView2, takes a board claim and then stalls: the reply ends with a question, a tool is refused, or the chat goes quiet, and the claim lapses unanswered (a gating read of #267 sat held 1.5 hours). A person typing one line would have kept it going. `python -m tasks lumo-keeper` types that line by rule, with no model.

- **Launch.** `lumo-keeper launch` starts `lumo-desktop.exe` with `WEBVIEW2_ADDITIONAL_BROWSER_ARGUMENTS=--remote-debugging-port=<random>`. The debug endpoint binds 127.0.0.1 only and the port is kept in the keeper's state file. A running app without a port is never closed: the keeper reports it and waits for a restart through `launch`. `lumo-keeper shortcut` writes a Start Menu shortcut (`shortcut` in the config) that runs `conhost --headless python run_tasks.py lumo-keeper launch`, so a manual restart from it keeps a port; the variable is set only for the app `launch` starts, never user-wide (other WebView2 apps would take it), and `--dry-run` prints the PowerShell without writing. An app restarted by its own updater has no port until it is closed and started from the shortcut. With no session running, `python -m tasks services-install [--apply]` defines the scheduled tasks `llmorch lumo-keeper` (`lumo-keeper watch`) and `llmorch mcp-http` (`python -m mcp_server --http`): a logon trigger repeating every 5 minutes, one instance (`IgnoreNew`), restart each minute after a failure, no time limit, `conhost --headless`, the repository as working folder. It prints the XML and the `schtasks /Create /XML` commands and registers them only with `--apply`.
- **Reads.** The keeper reads Lumo's own log (`invoke_tool` lines, failed calls, the reply-done notification, app starts), the board's claimed tasks and, over the debug port, the last reply's text and whether a reply is still streaming. A claim is Lumo's when its worker matches `worker_pattern` and a `claim_task` call is in the log within `attribution_seconds` of the claim, so another stdio client's claim is not nudged. The log's stamps are UTC (a claim at 21:55:05Z shows `claim_task` at `[21:55:04]`), so they are read as UTC; `log_timezone` (`utc` or `local`) covers a build that writes local time.
- **Rules (`tasks/keeper_policy.py`, one pure function).** Kill switch file, hourly cap and a minimum gap between actions hold first. App gone: relaunch. No claim, reply finished and quiet for `idle_minutes`: type `/task-board-worker`, unless the board has no open task the worker pattern's client may claim (the `tasks list --claimable-by` filter, read for a client named by the pattern with `*` as `-`), which holds with `board-empty`; a board that cannot be read counts as claimable. The start line's own board call would otherwise reset the idle count and keep the keeper at the hourly cap on an empty board. A claim held, reply finished, no tool call for `stall_minutes`: type a fixed continue line; the reply's last 600 characters pick the line by the first matching class pattern, never by a model. A tool call after a nudge is progress and resets the count. After `max_nudges` with none, the claim is released with a reason, a new chat opens and the next pass types the start line. A page that cannot say whether it is streaming falls back to the log's notification. The page's flag flickers false between tool calls of one turn (a live 20-minute sampler read it true 597 times and false 3, and a continue line landed mid-turn), so a start or continue acts only on a not-generating read that holds: the first of an unbroken run of false reads is kept in the state file, any true or unreadable read clears it, and a false read less than `settle_seconds` after that first one holds with `not-settled`. An action clears it, so the next one needs a fresh run.
- **Bounds.** At most `max_per_hour` actions, a kill-switch file (`keeper/STOP` beside the board's records, or `kill_switch`), `--dry-run`, and every decision that acts or changes the hold reason is a line in `keeper/actions.jsonl`. A pass that raises acts on nothing: `watch` logs one `hold` row with reason `pass-error` and the error text (again only after another reason) and runs the next pass. Paths, thresholds, selectors and every line are config (`lumo_keeper.json`, shape in `lumo_keeper.example.json`). Backoff: Lumo answers a burst with a page notice, not a reply: `Too many requests`, "You've sent too many requests in a short time. Wait a moment and try again." (read from the last 600 characters of the page's text beside the reply). The notice is an error card above the composer, outside the message list, with a Retry button and a close button, and it stays on the page after the limit resets. A notice is fresh when `notice_selector` matches, its text matches `limit_pattern`, the newest message (`message_selector`) is a user message (`user_selector`) with no reply after it, and the page has been quiet for `settle_seconds`; a notice left over from an earlier request, with a reply after it, is not limited. A fresh notice holds with `rate-limited` and types nothing; with no `notice_selector` the page tail is matched as before. The hold lasts `backoff_start_minutes` (15) from the first fresh read and doubles each time a fresh notice follows a retry, up to `backoff_cap_minutes` (240). A tool call after the last fresh read, or a reply finished (a log notification) after the retry, ends it; a streaming read or a stale notice changes nothing and deepens nothing. When the wait ends and the notice is still fresh, the keeper clicks `retry_selector` (action `retry`; on the live page, 2026-12-15, Retry closes the notice and reruns the last prompt; it counts toward `max_per_hour` and `min_gap_seconds`); with no retry control it types the usual line. Every typed line is preceded by a click on `dismiss_selector` (a no-op with no card), so a card seen after a typed line is new. The state file keeps the level, the time and the retry's time. Separately, `backoff_starts` (6) start lines with no tool call between them hold `start-backoff` for the same doubling wait from the last start; a held claim is nudged regardless. Another build's wording is a `limit_pattern` setting.
- **No dependency.** The debug protocol runs over a websocket the keeper speaks itself (`tasks/keeper_cdp.py`: handshake, masked text frames, pings, fragments), loopback only. This module and `tasks/keeper.py` (process and page I/O) are the loopback exceptions to the network boundary.
- **Unverified until a live session.** The page selectors default to guesses. `lumo-keeper status` prints how many nodes each selector matches on the live page, and the first live use runs `watch --dry-run` before any action is allowed.

Tests run on a recorded log excerpt, the websocket frames and handshake over a socket pair, and a pass with a fake page, app and board.

## ADR-0096: The Reader Queue Moves With No Session Online

Status: Accepted
Date: 2026-12-14

A pull request read must not wait on a session that is not running. This adds
no state or reader; it extends the claim order (ADR-0050) and the pool fallback
(ADR-0022, ADR-0023).

- **Delta reads go first.** `pr_review.submit` posts every delta read `ahead`,
  as the resolution read of a carried approval (ADR-0095) is. `_claim_order`
  puts it before the other first-class reads in every worker's list.
- **One setting, `pool.stale_minutes` (default 15).** An open pull request read
  unclaimed that long goes to the pool (ADR-0050). A claim by a worker outside
  the pool with no answer sent ends after that long, or its lease when shorter
  (`Project.read_lease`), and the read falls back as at any lease end. A worker
  a `worker_claim_minutes` pattern names, and a pool worker, keep their leases.
- **Parts fall back per part.** An open part held for the splitting worker goes
  to the pool once no part of its read was claimed or answered within that time
  (`board_split.idle`); a part claimed and lapsed falls back on its own.
- **Fail closed.** A fallback holds the read for the pool, or returns it to
  every worker when the pool is out of budget (ADR-0023); it never withdraws a
  read, and a read with no answer posts no review.
- **The lane hears the blockers.** `pr_lane.step` sends one line per posted
  review and per set of held blockers: `#<n> <head8> | <event or held for a hand
  check> | blockers: <file:line> <claim> (posted|held); ...`. The blockers are
  those the posted review carries (`standing`), else those held and not refuted.
  It goes to the first session `pr-ci` registered on the pull request's branch,
  else the project's `notify.inbox_file`; an unsent line is tried next pass. The
  verdict line of `pr_notify` stays.
