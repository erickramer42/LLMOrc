# Task Board Claims

How a worker takes a task: the lease, one claim per worker, worker names, claim order and stranded tasks.

## ADR-0022: Claim Lease, One Claim per Worker, the Pool as Fallback

Status: Superseded by ADR-0029 in the shared stdio name; the rest stands
Date: 2026-12-05
Supersedes: ADR-0006

A claim once had no end and one worker could hold any number: the board showed nine
open claims of the stdio worker at once, 10 of its 40 pull request claims ended
unanswered at the lease and 6 were claimed again by the same worker, and
`scripts/main_pull.py` refused a pull while any task was claimed. No heartbeat or
extend call is added: a renewable lease keeps a stuck worker's claim alive.

**The lease.** A claim with no answer within its lease ends, counted from the claim
or the worker's last answer, and is checked whenever the task is read (get, peek,
wait, list, claim, answer), so no timer runs. The lease is the project's
`claim_minutes` (a whole number, 1 or more; 60 when absent) or, for a worker whose
name matches a pattern in `worker_claim_minutes` (first match in file order), that
pattern's minutes. When it passes:

- *No answer sent:* the claim ends and the task reopens, its holds and pair kept.
  The record keeps the ended claim in `claims` and the view lists
  `expired_claims`.
- *An answer sent and a retry pending:* the task finishes on what it has: items that
  passed stand, rejected ones become unverified; the view shows `claim_expired_utc`.

A pool worker's claim also ends when the pool's pass no longer runs: the pass claims
and answers under the project's pass lock, which the system frees when the process
ends, so a claim by a pool worker while the lock file exists and no pass holds it
ends at the next read, whatever its lease. The ended claim is marked `orphaned`, the
list row shows `orphaned_claims`, and the pool stops claiming a read at
`orphaned_claims` equal to the parse-failure limit (2).

A late answer is refused and says when the claim expired and what the task is now
(open, claimed by another worker, or finished). A worker on a long read answers
within the lease or loses the claim.

**One claim per worker.** `claim` refuses while the worker holds a live claim on
another task, naming that task and when its claim ends; claiming the held task again
returns it. A claim takes a lock file per worker before it checks, so two calls at
once from one worker cannot both pass. The pool names each of its workers after its
task, so the rule binds the MCP workers. A worker that drops a task takes no other
until the lease ends; there is no release call.

**The pool as fallback.** When a claim on a pull request read (poster `pr-<n>`) ends
with no answer, the read is neither held nor paired, the project has a `pool` and
the worker is not one of the pool's, the board holds the read for the pool's workers
(`<prefix>*`) and records the fallback (worker, pool pattern, time) in `fallbacks`.
The expired worker no longer lists it and its late answer is refused with the hold
named. A held or paired read keeps its holds, since they are a choice or a
measurement; any other read reopens. A fallback ends, and the read is open to every
worker again, when the pool's pass holds the read back for its budget (reached, or
light only and the read takes the strong model), when the pool's own claim on it
ends with no answer, or when `reserve` holds it for other workers. No paid read
starts while another claim on the same read stands: the pool claims only open reads.
A read held back by a reservation (ADR-0023) keeps its fallback.

**main_pull.** A claim made under other board code is refused at its answer and the
worker claims again and sends the same answer, so a stdio answer in flight survives
a board-code pull at the cost of one `claim_task`. The pool's pass is a separate
process that does not reload: its answer under the old code is refused and the
read's spend is lost. When the board's code changes, `main_pull` holds the pass lock
of every project with a pool across the merge, so a running pass refuses the pull
and a pass due meanwhile skips as busy. It does not refuse for other claims; it
names them in its line, and for a change to the server's files the server is
restarted once its worker's claims end. A claim left by a failed pool pass does not
hold back `main_pull`; a board-code change reopens its read instead of finishing it
on the items that passed.

## ADR-0029: A Worker Name per Local Client

Status: Superseded by ADR-0030 in the form of the `worker` argument; the rest stands
Date: 2026-12-05
Supersedes: ADR-0022

Every local MCP client was the worker `stdio`, so one client's live claim refused
every other's; 12 claims on two other reads were refused behind one unfinished 242
KB read. Lumo Desktop starts one server for the life of the app and every chat
shares it, so nothing tells two chats apart.

- **The name.** A stdio call works as a name the worker gives (ADR-0030), else as
  the server process's own name, `stdio-<8 hex digits>`, made once at start. Over
  HTTP the worker stays the token's id and a `worker` argument is refused.
- **One claim per name.** ADR-0022's rule and lock apply to each name.
- **A client that is gone** keeps its claim until the lease ends; a restarted
  server has a new name, so a stuck claim does not block the restarted client.
- **Patterns.** A worker pattern `stdio` also matches every `stdio-*` name, wherever
  workers are matched (a task's `workers`, `reserve`, a split part,
  `worker_claim_minutes`, `split.workers`); a glob such as `stdio*` matches as a
  glob. Pool names, the pool's fallback pattern and pr-watch are unchanged.
- **The caller** stays `stdio` for reviews, rate limits and the audit line's
  `caller`; a task tool's audit line adds `worker`, the name it ran as. Chats
  that pass no name share the app's process name.

## ADR-0030: A New Worker Name Tool

Status: Accepted
Date: 2026-12-05
Supersedes: ADR-0029

Every Lumo chat passed `lumo-1`, the example name in Lumo's skill: a model told to
make up a name copies the example it is shown.

- **The tool.** `new_worker_name` takes no arguments and returns `{"worker":
  "stdio-<16 hex digits>"}`, random per call. Its description says to call it once
  at the start and pass the result, unchanged, as `worker` on `list_tasks`,
  `claim_task` and `submit_result`. It reads and writes nothing on the board; its
  audit line names the worker it made. Over HTTP it is refused, as `worker` is.
- **The argument takes what the tool returns.** A `worker` that starts with `stdio-`
  followed by a valid name (1 to 40 letters, digits, `.`, `_` or `-`, starting with
  a letter or digit) works as given; any other valid name works as `stdio-<worker>`,
  so `stdio-x` and `x` are the same worker.
- A name from the tool is lost with the chat that held it; its claim ends at its
  lease. A client's instructions name `new_worker_name`, not an example name.

## ADR-0042: Stranded Tasks and Hand-Off to Named Workers

Status: Accepted
Date: 2026-12-05

A reader that stops mid-read leaves its claim open until its lease ends, and a split
read's later parts wait for a worker the pattern matches; with none running they
wait out the lease and fall to a pool that may be out of budget.

- **`python -m tasks stranded [--minutes 30]`** prints each claim with no claim or
  answer for the minutes and each open split part held for patterns no live worker
  matches, idle for the minutes. A live worker claimed or answered any task within
  the minutes. A part's idle time runs from the later of its read's last claim or
  answer, its reservation and its fall back to the pool.
- **A claim is withdrawn, not the task.** `Board.release` ends a claim with no
  answer sent: the task reopens with the same id, the claim and its reason kept
  under `withdrawn_claims`, and the worker's late answer is refused with the reason.
  A claim whose answer waits on a retry is refused, so it finishes on that answer at
  its lease. The read keeps its id, so no fresh read is spent (at most two per head)
  and the pull request's record still names it.
- **`python -m tasks hand-off <task_id> --to <prefix>`** takes a pull request read
  (or the read of a part named) and its unfinished tasks. It withdraws each claim
  idle past `--minutes` with `--reason`, leaves a fresher claim with its worker,
  reserves the rest in order for `<prefix>-<pr>a`, `b`, and so on, about four tasks
  each in even groups, skipping a name any task already names, and prints a brief
  per worker: the claim and submit commands, every listed file read whole, the
  note's exact `(full)` and `(part)` marks, and never an `m36-hold` read.
- **Refused:** an experiment read and either side of a pair, whose readers are
  measured.

## ADR-0050: Claim Classes, with Aging as the Starvation Bound

Status: Accepted
Date: 2026-12-06
Supersedes: ADR-0021

The board is a pull queue: a pull request read (poster `pr-<n>`) sits on a release
path and an experiment read (any other poster) has no one waiting hour by hour.
Strict priority starves the lower class while pull request reads keep arriving.

- **Two classes.** A worker's list (`list --claimable-by`, `list_tasks` for its
  caller, the worker pool, and the pool budget's reservation) puts first (1) pull
  request reads and every other task posted `AGING_MINUTES` (240) or more before the
  list is made, then (2) every other task.
- **Within a class, oldest first** by post time; a split read's parts keep their
  read's post time and go in part order. The limit applies after the order. A list
  with no worker stays newest first.
- **Aging is the starvation bound.** A task joins the first class at its own post
  time, so once it is 4 hours old nothing posted after it is listed ahead of it; its
  wait is at most 4 hours plus the time workers take to clear earlier first-class
  work and end the claims they hold.
- **Holds are eligibility, not priority.** A task held for workers (a reservation, a
  pair's side, a split part, the pool's fallback) is listed only to the workers it
  is held for; the order applies within what a worker may claim. A worker holds one
  claim for its lease; nothing preempts it.
- **A stale read goes to the pool.** An open pull request read (not a split part,
  not a pair's side) posted `pool.stale_minutes` (15) or more before the list, with
  no claim holding it, is listed to and claimable by the pool's workers whatever its
  `workers` list or reservation says. The pool's claim holds it for the pool as a
  fallback (ADR-0022) whose entry carries `stale_minutes`. A claimed task is never
  taken, and a read the pool took once is not taken again after its fallback ends.
- **Fail closed.** A task whose poster is not `pr-<n>` is second class; a post stamp
  that does not parse never ages. The action list keeps only pull request reads,
  held ones included. A change to `AGING_MINUTES` is a new ADR.

## ADR-0075: A Claim Makes the Worktree a Moved Checkout Left Behind

Status: Accepted
Date: 2026-12-11

A task is posted only when a checkout has its commit as HEAD (ADR-0006), but a read
waits for a worker, and the checkout it was posted against can move on in that time
(the author's worktree takes the next push). The claim then refused with "no
checkout of the project is at the commit" and the read sat open until its poster
made a worktree by hand.

- **A claim finds or makes the checkout.** The claim looks for a checkout at the
  task's commit. With none, and with a `worktrees` folder named for the project, it
  adds a detached worktree `board-claim-<sha12>` there through
  `Project.add_worktree` and the bundle's `checkout` is that path. With no
  `worktrees` entry the claim refuses.
- **One worktree per commit.** A later claim, by any worker or of the pair's other
  side, finds the worktree through the checkout lookup. The claim record keeps
  `worktree` only for the claim that made it.
- **Pruned with the read.** `pr-review` and `pr-watch` remove a worktree a claim
  made for a pull request read by the rule ADR-0006 gives `pr-submit`'s: the read is
  over, no open or claimed task is at its commit, and the worktree is clean and
  still detached there.
- **Pruned with any other task.** When a task that is not a pull request read
  finishes, the board removes the worktrees claims made at that commit
  (`tasks/board_worktrees.py`), unless a task at the commit is still unfinished. A
  worktree with changes or moved off the commit stays, and the board never forces a
  removal.
- **A dirty checkout is passed over.** A checkout at the commit with uncommitted
  changes to a listed tracked file (an author still editing on that branch) is not
  read: with a `worktrees` folder the claim uses its own `board-claim-<sha12>` there
  and leaves the author's tree alone; without one it refuses for the changes. The
  rule files, hashes and checks do not move.

`BOARD_VERSION` is `b32`. From `b30` a claim record may carry `worktree`, a fallback
`stale_minutes`, `b31` reads a quote of a hunk's removed lines as the debate's evidence check
does (ADR-0006's checks), and `b32` stores an `anchor` with each blocker of a read with a diff
(`llmorch/anchor.py`, ADR-0167's `rl6` and `review_rules` `r22` read it).

## ADR-0089: A Deterministic Keeper Keeps the Lumo Desktop App Working the Board

Status: Accepted
Date: 2026-12-13

Lumo desktop, a Tauri app on WebView2, takes a board claim and then stalls: the reply ends with a question, a tool is refused, or the chat goes quiet, and the claim lapses unanswered (a gating read of #267 sat held 1.5 hours). A person typing one line would have kept it going. `python -m tasks lumo-keeper` types that line by rule, with no model.

- **Launch.** `lumo-keeper launch` starts `lumo-desktop.exe` with `WEBVIEW2_ADDITIONAL_BROWSER_ARGUMENTS=--remote-debugging-port=<random>`. The debug endpoint binds 127.0.0.1 only and the port is kept in the keeper's state file. A running app without a port is never closed: the keeper reports it and waits for a restart through `launch`. `lumo-keeper shortcut` writes a Start Menu shortcut (`shortcut` in the config) that runs `conhost --headless python run_tasks.py lumo-keeper launch`, so a manual restart from it keeps a port; the variable is set only for the app `launch` starts, never user-wide (other WebView2 apps would take it), and `--dry-run` prints the PowerShell without writing. An app restarted by its own updater has no port until it is closed and started from the shortcut. With no session running, `python -m tasks services-install [--apply]` defines the scheduled tasks `llmorch lumo-keeper` (`lumo-keeper watch`) and `llmorch mcp-http` (`python -m mcp_server --http`): a logon trigger and a time trigger starting at install, each repeating every 5 minutes with no end (a logon trigger alone never fires for a task installed after logon), one instance (`IgnoreNew`), restart each minute after a failure, no time limit, `conhost --headless`, the repository as working folder. For each project with a `dispatch` block it also defines `llmorch dispatch-fill <project>` (`dispatch fill --project <project> --scheduled`, ADR-0143), the same XML repeating every 10 minutes. It prints the XML and the `schtasks /Create /XML` commands and registers them only with `--apply`.
- **Reads.** The keeper reads Lumo's own log (`invoke_tool` lines, failed calls, the reply-done notification, app starts), the board's claimed tasks and, over the debug port, the last reply's text and whether a reply is still streaming. A claim is Lumo's when its worker matches `worker_pattern` and a `claim_task` call is in the log within `attribution_seconds` of the claim, so another stdio client's claim is not nudged. The log's stamps are UTC (a claim at 21:55:05Z shows `claim_task` at `[21:55:04]`), so they are read as UTC; `log_timezone` (`utc` or `local`) covers a build that writes local time.
- **Rules (`tasks/keeper_policy.py`, one pure function).** Kill switch file, hourly cap and a minimum gap between actions hold first. App gone: relaunch. No claim, reply finished and quiet for `idle_minutes`: type `/task-board-worker`, unless the board has no open task the worker pattern's client may claim (the `tasks list --claimable-by` filter, read for a client named by the pattern with `*` as `-`), which holds with `board-empty`; a board that cannot be read counts as claimable. The start line's own board call would otherwise reset the idle count and keep the keeper at the hourly cap on an empty board. A claim held, reply finished, no tool call for `stall_minutes`: type a fixed continue line; the reply's last 600 characters pick the line by the first matching class pattern, never by a model. A tool call after a nudge is progress and resets the count.
After `max_nudges` with none, the claim is released with a reason, a new chat opens and the next pass types the start line. A page that cannot say whether it is streaming falls back to the log's notification. The page's flag flickers false between tool calls of one turn (a live 20-minute sampler read it true 597 times and false 3, and a continue line landed mid-turn), so a start or continue acts only on a not-generating read that holds: the first of an unbroken run of false reads is kept in the state file, any true or unreadable read clears it, and a false read less than `settle_seconds` after that first one holds with `not-settled`. An action clears it, so the next one needs a fresh run.
- **Bounds.** At most `max_per_hour` actions, a kill-switch file (`keeper/STOP` beside the board's records, or `kill_switch`), `--dry-run`, and every decision that acts or changes the hold reason is a line in `keeper/actions.jsonl`. A pass that raises acts on nothing: `watch` logs one `hold` row with reason `pass-error` and the error text (again only after another reason) and runs the next pass. Paths, thresholds, selectors and every line are config (`lumo_keeper.json`, shape in `lumo_keeper.example.json`). Backoff: Lumo answers a burst with a page notice, not a reply: `Too many requests`, "You've sent too many requests in a short time. Wait a moment and try again." (read from the last 600 characters of the page's text beside the reply).
The notice is an error card above the composer, outside the message list, with a Retry button and a close button, and it stays on the page after the limit resets. A notice is fresh when `notice_selector` matches, its text matches `limit_pattern`, the newest message (`message_selector`) is a user message (`user_selector`) with no reply after it, and the page has been quiet for `settle_seconds`; a notice left over from an earlier request, with a reply after it, is not limited. A fresh notice holds with `rate-limited` and types nothing; with no `notice_selector` the page tail is matched as before. The hold lasts `backoff_start_minutes` (15) from the first fresh read and doubles each time a fresh notice follows a retry, up to `backoff_cap_minutes` (240). A tool call after the last fresh read, or a reply finished (a log notification) after the retry, ends it;
a streaming read or a stale notice changes nothing and deepens nothing. When the wait ends and the notice is still fresh, the keeper clicks `retry_selector` (action `retry`; on the live page, 2026-12-15, Retry closes the notice and reruns the last prompt; it counts toward `max_per_hour` and `min_gap_seconds`); with no retry control it types the usual line. Every typed line is preceded by a click on `dismiss_selector` (a no-op with no card), so a card seen after a typed line is new. The state file keeps the level, the time and the retry's time. Separately, `backoff_starts` (6) start lines with no tool call between them hold `start-backoff` for the same doubling wait from the last start; a held claim is nudged regardless. Another build's wording is a `limit_pattern` setting.
- **No dependency.** The debug protocol runs over a websocket the keeper speaks itself (`tasks/keeper_cdp.py`), loopback only. This module and `tasks/keeper.py` (process and page I/O) are the loopback exceptions to the network boundary.
- **Unverified until a live session.** The page selectors default to guesses. `lumo-keeper status` prints how many nodes each selector matches on the live page, and the first live use runs `watch --dry-run` before any action is allowed.

## ADR-0096: The Reader Queue Moves With No Session Online

Status: Accepted
Date: 2026-12-14

A pull request read must not wait on a session that is not running. This extends
the claim order (ADR-0050) and the pool fallback (ADR-0022, ADR-0023).

- **Delta reads go first.** `pr_review.submit` posts every delta read `ahead`, as
  the resolution read of a carried approval (ADR-0095) is, which puts it before the
  other first-class reads in every worker's list.
- **One setting, `pool.stale_minutes` (default 15).** An open pull request read
  unclaimed that long goes to the pool (ADR-0050). A claim by a worker outside the
  pool with no answer sent ends after that long, or its lease when shorter
  (`Project.read_lease`), and the read falls back as at any lease end. A worker a
  `worker_claim_minutes` pattern names, and a pool worker, keep their leases.
- **Parts fall back per part.** An open part held for the splitting worker goes to
  the pool once no part of its read was claimed or answered within that time; a
  part claimed and lapsed falls back on its own.
- **Fail closed.** A fallback holds the read for the pool, or returns it to every
  worker when the pool is out of budget (ADR-0023); it never withdraws a read, and a
  read with no answer posts no review.
- **The lane hears the blockers.** `pr_lane.step` sends one line per posted review
  and per set of held blockers: `#<n> <head8> | <event or held for a hand check> |
  blockers: <file:line> <claim> (posted|held); ...`. The blockers are those the
  posted review carries, else those held and not refuted. It goes to the first
  session `pr-ci` registered on the pull request's branch, else the project's
  `notify.inbox_file`; an unsent line is tried next pass.

## ADR-0203: Each Job Reserves Its Own ADR Number Before It Writes One

Status: Accepted
Date: 2026-12-28

Jobs took the next free ADR number from dev, so jobs running together took the same one: on 2026-12-28 #453, #454, #456, the usage breaker and the sandbox no-login job clashed on 0197 to 0199, each clash a red `adr_check` run and a fix round.

- **The command.** `python -m agent_tools adr-reserve [--item <name>]` takes the next number past the highest `## ADR-NNNN` heading on the project's trunk (`origin/<dispatch trunk>`, after a `git fetch --prune origin`), on every local and origin `dispatch/*` branch (an unmerged branch's number is skipped) and in `adr-reservations.json` in the dispatch state folder. The trunk and the branches are read first, one `git grep` each and not under the lock, so the lock is held only for the read of the book, the choice and the write of `{item: number}` (the board editor's lock file: exclusive create, a stale one broken after 60 s, 10 s wait); two items asking at once get different numbers because each reads the other's reservation from the book.
- **The same number again.** The item defaults to the checkout's branch, so a job asking twice gets the number its first ask took, and no later job takes it, for as long as the trunk and every dispatch branch but its own lack that number. Once the number is on the trunk (the job's first pull request merged and the branch name was used again) or on another dispatch branch, the ask takes a fresh number and replaces the item's entry. A job that needs a second number while its own branch holds the first gets the first again: it names a second item with `--item`. A reservation is otherwise never released: a number a job did not use stays a gap.
- **Where it is said.** The llmorch brief (`profiles/llmorch/lanes.json`) has one line telling a job to run it before it writes an ADR. `precheck` fails with an `adr-number` result, naming the command, when a heading the range adds is already on the trunk. The trunk is `origin/<dispatch trunk>`, not the range's left side: the pre-push run builds every range from `origin/main`, which for a dev-trunk project is not where the numbers are taken; the headings it counts as added are those since the branch left that trunk (`git merge-base`), as a diff from main would count every heading dev holds beyond it. The check is a note, not a pass, when the trunk holds no heading or cannot be read.

Tests pin the number against the trunk, a local and a remote branch and another item's reservation, the same number on a second ask and not once the trunk or another branch holds it, the trunk and branches read outside the lock, four threads asking at once, the refusals, and the precheck result for a taken, a free and a retitled number, one taken on dev only in a range built on main, and a trunk that cannot be read; each was seen to fail with its change reverted.

## ADR-0205: The Board Numbers Findings, Prefills the Note and Gives Facts Behind facts_workers

Status: Accepted
Date: 2026-12-29

Lumo's (worker `stdio`) rejections were mostly form, not review. Counted from the task records, with Lumo's claims told apart from the other stdio clients' by its own log's `claim_task` calls (148 of 155 stdio worker names): 414 rejected items in 184 of Lumo's tasks, 134 a reused finding number (most a passed item sent again whole on the retry), 129 a note that leaves a changed file unnamed (91) or unmarked (38), 6 a missing number.

- **Numbers** (`b33`). For a kind whose finding number is the worker's own (`large_diff_read`, every version), an item with no number gets the lowest number no earlier outcome and no item of the answer holds, and so does an item under a number that another item of the answer or a passed finding holds. Before that, an item that is a passed finding or an earlier item of the answer sent again, under any number or none, takes that one's number, is checked again and stands as it was; and an item that is the retry of a rejected item the board numbered (sent under the number that item was sent under, or both with none) takes that item's number, the one at its place in the answer first, so a fixed finding never stands under a second number beside its stale rejection. A number is drawn only for an item of the right shape, so one that fails its shape keeps none and takes none from the next. A numbered item is checked as any other, its outcome says `numbered`, and a retry lists it under its number. A `second_read` index and an earlier finding's index still refuse a second item.
- **The note** (`ld16`). The claim carries `note`: each changed file followed by `(full or part)`, and the instructions ask the worker to start its note from it, each made `(full)` or `(part)`. That text is no mark, so a note that keeps it is refused as unmarked; the note check is unchanged. A task posted under `ld15` or earlier reads its own text with no `note`. The pool's prompt (`wp11-note`) shows the note.
- **Facts, off.** A project's `facts_workers` (worker patterns, default none, so off) gives a claim by a matching worker of a current-version task the diff's computed facts (ADR-0069) as one more file, `<task_id>/facts.txt` under `facts`, with one paragraph of instructions; the pool's prompt shows it fenced. A diff that yields no fact (one with no C or C++ source file always) gives no file, no `facts` and no paragraph. The facts read base files from the project's repository and no symbol index, so the length fact, which needs the index's types, never fires. It stays off until a measurement of Lumo's reads with the facts.
- **What does not change.** No check on evidence, quotes, hedges or severity, no verdict rule and no `JUDGE_VERSION`. Replayed attempt by attempt under the parent board and this one, 123 of the 134 reused numbers and 2 of the 6 missing ones now pass, 2 and 4 are refused on their quote, claim or severity, 2 stay refused as a second item for one earlier finding, and 7 fail on both boards on a blocker with no cause, checked before the number; the stored notes are refused as before (the prefill changes what the next read is given, not the check), and none of the 145 rejections of another kind replays differently.

Tests pin each case of the numbering (a resend with no number, a retry of a numbered item under its first number or none, an item of the wrong shape), a numbered item's checks and retry, the indexes that still refuse, the note and its unmarked refusal, the earlier versions, and the facts setting on, off and with no fact; each was seen to fail on the parent commit.

## ADR-0226: A Project's Text Goes Only to a Model Route Its Routes Block Lists
Status: Accepted
Date: 2026-12-31

Before this, nothing tied a project's text to the models it may reach: a queue tag took any full model id, `fix_models` and the read models came from config, the reader providers' hosts from environment URLs, and a board task went to any worker that claimed it; a tag, an environment variable or a worker name can name a model the config never saw, so a check where the model is configured is not enough. **The block.** Each project entry in `projects.json` may hold `"routes": {"allow": [...]}`. A line is `<client>:<model>` (a client program by its file name, lower-case, no folder, no `.exe`, `.cmd`, `.bat`, `.ps1` or `.py`, past a Python interpreter to the script or `-m` module it runs: the dispatch client, the hosted check's, the labeler's, the verifier's or the pool's command), `local:<model>@<host>` (a model server by the host its URL names: a command's `--base-url`, or for `openai_chat_cli` with none the `OPENAI_BASE_URL` it reads) or `worker:<family>` (a board worker by its name's leading letters: `stdio`, `pool`, `tribunal`); any other shape, or a key beside `allow`, is refused as a whole. **One check, at the send.** `tasks/routes.allowed(project, route, model)` reads the live projects file each time and returns the allow line or raises `RouteRefused`. It is called where the text leaves: `dispatch_job.argv` (a job's start; `dispatch_run._round` asks again before a worktree is made) and the fix step (`dispatch_run._fix_locked` starts no fix job on a refused model, `fix_models` included); `dispatch_safety_read`, `dispatch_preread` and `dispatch_hand_read` (`argv`, and the read refused up front as failed, at no cost); `agent_client._post`, the reader provider's post, for the tribunal, the orchestrator and the local shadow check (a refusal is the call's reason and is not retried); `hosted_check.run_cli`; `escape_label.command_runner` and the M-54 labeler's `run_cli`; `verify_run.cli_worker`, the verifier and M-63's repro worker; `pr_shadow.local_step` (skipped rows naming the refusal) and the Lumo post (`worker:stdio` and its own `worker:lumo`, so a block listing `stdio` for a local client does not open the hosted Lumo route); `Board._claim_held`, so every claim; and the pool's `read_one` and `ask` (its worker family and its command's route). A send not handed its project gets it from `routes.sending_for`, set by `pr_verify`, `tribunal_worker`, `worker_pool`, `fix_pr_apply.pool_ask`, `escape_loop.nightly`, `orchestrator.main --project` and `m54_labeler run --project`. **Fails closed.** A project with no block, a block of another shape, a project not in the file and a file that cannot be read refuse every route but loopback; so does a send that names no model or no project, on any route but loopback. Loopback is `localhost` or a loopback address only: a name that may resolve here, such as an in-house model server's, is a host to list. A refusal names the project, the route, the model and the line to add. **The plan.** `dispatch_admit.route` holds an item whose model the block does not list, so `dispatch plan` names the refusal and the line, and `fill --dry-run` says `would not run`; `python -m tasks routes` prints, with no model and nothing written, the block each project needs for what it sends now, one source per checked send (its queue's models, `fix_models`, the reads and the saver on its client, its pool's models and worker family and its side route's command and model, the families that claimed its board tasks or that an open one is held for, the escape labeler's command, M-63's repro worker, and the reader providers, shadow checkers, hosted check, verifier and M-54 labeler this environment names; a test lists every checked site beside its source) with the lines its block lacks, and names as `unread` each source it could not read, with its error, exiting 1. **Rollout.** `projects.json` is local and not in the repository, so a pull would stop every live project at its next send: run `python -m tasks routes` on the new code in a scratch checkout (or read the block from the pull request body), add the blocks, then pull. An older version ignores the new key: no loader of a project entry refuses an unknown key. **What it does not do:** it bounds where the code sends, not what a model does with the text; a board claim knows a worker only by its name's family, not by its model, so `worker:stdio` admits any client claiming under a `stdio` name whatever model it runs; and a send outside these sites (a new one) is caught by the scan test, not at run time; the tests run with every route allowed (`tests/route_default.py`), since their projects files predate the block, and a test of the check runs it inside `route_default.live()`; `routes.py` is in the board's code hash, so a change to it reloads the board. Tests (`tests/test_routes.py`, `tests/test_routes_sites.py`, `tests/test_routes_plan.py`) pin the line shapes, loopback and a named host, a missing, malformed or unreadable block refusing with the line to add; per send site, an unlisted model and a missing block refused with nothing sent and the same send made once listed; an AST scan that every function sending to a model calls the check; `dispatch plan` naming a refused route; and the plan's block for each source. **A client sent to another host.** The check above saw a headless client's send as `<client>:<model>`, but `dispatch.client_env` (or the environment the runner inherits) can set the client's base address and send its calls to a gateway on another host, so a block that named only the client allowed a send to a host it never named. Such a send needs `<client>:<model>@<host>` (the host of the address, lower-case, no port or path), and that line alone: the plain `<client>:<model>` names the client's own host. The client adapter names its address variables (`client_adapter.PrintMode.address_env`: `ANTHROPIC_BASE_URL`, `ANTHROPIC_BEDROCK_BASE_URL`, `ANTHROPIC_VERTEX_BASE_URL`, `ANTHROPIC_FOUNDRY_BASE_URL`, `ANTHROPIC_BEDROCK_MANTLE_BASE_URL`, `ANTHROPIC_AWS_BASE_URL`, `ANTHROPIC_GOOGLE_CLOUD_BASE_URL`) and its provider switches (`provider_env`: `CLAUDE_CODE_USE_BEDROCK`, `CLAUDE_CODE_USE_VERTEX`, `CLAUDE_CODE_USE_FOUNDRY`, `CLAUDE_CODE_USE_MANTLE`, `CLAUDE_CODE_USE_ANTHROPIC_AWS`, `CLAUDE_CODE_USE_ANTHROPIC_GOOGLE_CLOUD`, each by the address variable naming its host; Foundry with only `ANTHROPIC_FOUNDRY_RESOURCE` set is refused as a switch with no address, since the client's documents give no rule for the host a resource name makes), so a second adapter brings its own. `routes.client_routes(cfg, read)` reads them where the send runs with them: a job natively from the inherited environment under its env file (`dispatch_job.env`), a job under run_in from the env file and run_in's secrets alone (`dispatch_iso.start`, all that crosses into the clone), and a read (`dispatch_safety_read`, `dispatch_preread`, `dispatch_hand_read`, which pass `read=True`) from the inherited environment alone, since the file does not reach it. Each address set gives a route `<client>@<host>`; none gives the client's route as before. An env file that cannot be read or holds a line that is no `NAME=value`, a run_in secret file that cannot be read, an address with no host the check can read (none, a space, a bad bracket), and a provider switch on with no address naming its host each refuse the send, naming the variable and where it was set, never its value beyond the host. `python -m tasks routes` prints each job model's and each read model's line on its host, and names a dispatch client whose file cannot be read as `unread`. It reads only the variables the adapter names, so a proxy setting and an image's own environment under Docker are not read; a gateway that forwards elsewhere is trusted as the host it is. **The settings files' env blocks.** The client also lays the `env` block of its settings files over the environment it starts with, so an address or a switch set there is read too, in the client's order, each over the one before (`client_adapter.PrintMode.settings_files`): the user's (`settings.json` in the folder `CLAUDE_CONFIG_DIR` names, else in the client's folder under the home folder), the project's `settings.json` and the local `settings.local.json` in the client's folder of the tree the client runs in, then each managed folder's `managed-settings.json` and its `managed-settings.d/*.json` in name order (the folders `client_adapter.MANAGED_DIRS` lists for the platform, the older Windows one included). The folder is the read's tree (`argv` and the up-front refusal of each read, given the tree; the hand read's first check, in `at_head` before its tree is made, reads the user's and managed files alone, and its check in the tree refuses before the client runs) and the job's worktree (`dispatch_job.run_client` asks again with it at the start, and `replay_pilot.attempt` once its clone is made); the plan and a round's check before the worktree is made know no tree and read the user's and managed files alone. A job under run_in reads its tree's two files alone: the user's and managed ones inside are the image's or the distro's, like its environment. A file that is not there sets nothing; one that is there and cannot be read, is not JSON, or holds an `env` that is no object refuses the send, naming the file. A JSON `true` is read as `true`, so a switch set to it is on; the `--settings` file the runner writes sets none of the adapter's names and is not read. Managed settings are read from files only: settings an administrator delivers another way (a Windows policy key, a macOS configuration profile, the vendor's server) are not read. Tests (`tests/test_routes_client_host.py`) pin a table of no address, a listed host, an unlisted host, the file over the inherited host, another address variable, a run_in secret, an unreadable file, a malformed line, an unreadable address and the provider switch (every switch of `provider_env`, with no address and with its address, and Foundry with only its resource name), each for a native job, a job under run_in and each read, and the plan's lines; each was seen to fail on the parent commit. A second table pins each settings file (user, `CLAUDE_CONFIG_DIR`'s, project, local, managed, a managed drop-in) with an unlisted host, a listed host, a file over the inherited host, local over project and managed over local, a switch set in a file, and a file that cannot be read, is not JSON or holds an `env` that is no object, for the same five sends; each row was seen to fail with the settings files' read taken out.
