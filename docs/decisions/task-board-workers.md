# Task Board Workers

The headless worker pool's budget, ledger and reply parsing, and the adapter through which the dispatcher runs its headless client.

## ADR-0023: The Pool Reserves Its Reads' Estimates; the Budget Line Names the Cap

Status: Superseded by ADR-0032 in a read's estimate; the rest stands
Date: 2026-12-05
Supersedes: ADR-0006

The pool is the main token spend (about $3.35 for a strong-model read), so its
spend is a ledger with a daily cap that counts reads in flight.

**Ledger.** Each read with a model call adds one line to
`<records>/worker_pool/<name>.costs.jsonl`, append-only: time, task, pull
request, side, model, outcome, calls, dollars and `estimated` (ADR-0032), summed
over the read's calls. A call whose JSON has no numeric `total_cost_usd` fails,
so no spend goes uncounted. A ledger line that is not an entry fails the pass,
which claims nothing. Side A and side B count toward the day's budget.

**Stages.** The pool entry takes `daily_usd`, a positive number, and
`light_overflow_usd`, zero or more; without a valid `daily_usd` a pass claims
nothing. A pass sums the ledger's lines for the local day first:

- `open` below 80% of `daily_usd`;
- `warning` from 80%: the first pass of the day to see it logs one line;
- `light only` from `daily_usd`: only reads the light model takes are claimed,
  and a line counts the strong-model reads left waiting;
- `budget reached` from `daily_usd` plus `light_overflow_usd`: nothing is
  claimed, and a line says so.

A diff the pool cannot read takes the strong model, so it waits in `light only`.
A running read finishes whatever the stage, so a day can end past a limit by the
last read's cost. Reads past a limit stay open for any other worker.

**Reservation.** A pass takes eligible reads in the board's claim order, up to
its limit. Each read taken reserves its estimate, and each later read's stage is
found from the spend plus the estimates reserved so far. A read that stage holds
back waits for the next pass (`budget reserved: <n> reads wait on $<x> reserved
for the reads in flight`) and keeps its fallback (ADR-0022); only the stage from
the spend itself returns a fallback read to every worker.

A read's estimate is its pull request's last full read on the same model: the
last non-estimated ledger entry whose task is the read that pr-submit's record
names with `read` `full`. Without one, the median of the model's non-estimated
entries over every day; without those, zero. A delta read or a re-read is
estimated at the full read.

**The budget line.** `pool budget <stage>: $<spent> of $<cap> cap ...` names the
stage, the cap (`daily_usd` plus `light_overflow_usd`) and the day's three
costliest pull requests. The health file's `budget` holds it, and
`worker-pool-health` prints it as `budget_line`. While today's stage is past
`open`, `pr-watch-service` names it in `last_pass.pool_budget` and logs a line
when the day or stage changes; `pr-actions` shows it past the warning share.

## ADR-0032: A Failed Pool Call Is Counted

Status: Accepted
Date: 2026-12-05
Supersedes: ADR-0023

A call that ran and then failed (a timeout, a nonzero exit, output that is not
JSON, an `is_error` reply, a reply from another model, one with no
`total_cost_usd`) must not leave the daily and per pull request caps undercounting
real spend, and one bad reply must not keep a pass's reads out of the ledger.

- **A started call counts.** Once the model command has started, a failed call
  is a ledger call. It costs the `total_cost_usd` its output reports, when the
  output is a JSON object with a number there; else `FAILED_CALL_USD` ($6.00
  with no price table, ADR-0074) and the entry's `estimated` is true. A command
  that could not start costs nothing. $6.00 is above every per-call cost the
  ledger holds (strong max $5.88, light max $2.06), so the cap errs toward
  stopping early.
- **Every read is recorded.** An exception in a read after its claim ends it as
  an error with the calls made so far; the pass goes on and writes the ledger.
- **The caps count it.** An estimated entry counts toward the day's spend and
  its pull request's like any other. Estimates of later reads (ADR-0023) leave
  estimated entries out.

## ADR-0064: The Pool Keeps the Replies the Parser Discarded

Status: Accepted
Date: 2026-12-11

From 2026-12-03 to 2026-12-06, 9 reads ended in an error after the model call
was paid for ($17.8 of $412): 8 "the reply is not one JSON object" and 1 "the
note must be text of at most 2000 characters". Each claim lapsed and the read ran
again in full.

**One object, found anywhere.** `worker_pool.parse` decodes every top-level JSON
object in the reply, bare, fenced or among prose, and takes the one that holds
an `items` list. Two such objects, the same one twice included, is an error
(`the reply holds more than one JSON object with an items list`): the pool never
chooses between them. No object, or objects but no `items` list, keeps its
earlier error; a reply cut off mid-object yields no inner item.

**An over-long note is cut in the pool.** A note longer than `MAX_NOTE` (2,000)
is cut to `MAX_NOTE` characters ending in ` [note cut]` and sent with the items.
The board's limit stays, so a caller of `submit_result` still gets the refusal;
a cut note that drops a required file mention gets the board's retry.

**Fail closed.** A reply with no usable answer sends nothing and leaves the claim
to lapse.

## ADR-0072: The Pool's Shadow-Only Mode Reads Shadow-Copied Heads Under a Sample Cap

Status: Accepted
Date: 2026-12-11

The Forty-Second Measurement (ADR-0002) scores the tribunal's shadow reads
against the pool's blockers on the same heads, so the pool's sample spend goes
only to heads the tribunal also reads, at a fixed price.

**The switch.** `"only_shadow_copied": true` in a project's `pool` entry turns
the mode on, with `sample_usd`, a positive number of dollars, and
`sample_since`, a time with its UTC offset. Off or left out, the pool claims
as it does without the mode and the other two keys are not read. A mode with
either key missing or malformed is a pool entry error: the pool claims nothing.

**Which reads.** In the mode a pass narrows the eligible reads, before the
day's budget, to those whose pull request record at the read's commit names a
tribunal shadow copy (ADR-0056); a read not posted by pr-watch has no record and
is not claimed. A read left out that fell back to the pool returns to every
worker with the reason `the pool reads only shadow-copied heads`.

**The cap.** The sample's spend is the sum of the ledger's rows with outcome
`done` at or after `sample_since`; a failed read's spend does not count. Once it
reaches `sample_usd`, a pass claims nothing and logs one line, `sample cap
reached: $<spent> of $<cap> spent on done reads since <since>; no read claimed,
<n> wait`, and a read that fell back to the pool returns to every worker. Reads
in flight finish, so the sample can pass the cap by one pass of reads. A done row
without a parseable time is a ledger error: the pass claims nothing.

## ADR-0074: The Pool Can Read Through an OpenAI-Compatible Endpoint, Priced From Tokens

Status: Accepted
Date: 2026-12-11

A hosted API with no CLI, such as Lumo's, reports no cost, so the pool needs a
command for it and a price table.

**The network boundary.** `scripts/openai_chat_cli.py` touches the network through
`requests` only, beside `eval_harness/raw_call.py`, `mcp_server/` and
`tasks/pr_github.py`; the pool only runs it. It posts stdin to the endpoint's
`/chat/completions` with the key from the variable `--key-env` names (never in an
argument, a printed line or a record) and prints `result`, `is_error` and
`modelUsage` token counts.

**Fail closed.** A request error, a status other than 200, a body without token
counts or reply text, a missing key and an empty prompt exit nonzero: a failed
read. An empty reply with usage still prints it, so the call is priced.

**Prices.** `"prices"` in the `pool` entry maps model id prefixes to `input`,
`output` and optional `cache_read` (default: `input`) dollars per million tokens,
and must cover `strong_model` and `light_model`. A call, failed or not, costs its
token counts at the longest matching prefix, not what the command reports; one
without counts costs `FAILED_CALL_TOKENS` (1.6M) at its input price, `estimated`,
not the $6.00 (ADR-0032): a cheap model's failures stay cheap. 1.6M bounds the
dearest ledger call as uncached input ($3.19 light at $2 list price, $5.88 strong
at $4); dear output can cost more.

**A single-call command estimates from its prompt.** 1.6M comes from multi-turn
reads; one request to a hosted endpoint costs far less (a Lumo read about $0.10
against $2.40 for 1.6M at $1.50). `"estimate_from_prompt": true` in the `pool`
entry prices a failed one-request call with no counts from the prompt: its UTF-8
bytes as input tokens (never an undercount) plus the command's `--max-tokens` as
output tokens, each at its price, `estimated`. With a price table the command must carry a positive
`--max-tokens`, else the pool entry is an error naming the fix. Tokens a failed
call reported still price as above. Without the field the 1.6M rule stands; with
no price table the field does nothing and $6.00 stands.

## ADR-0077: The Pool Can Read Heads With No Shadow Copy Through a Side Route

Status: Accepted
Date: 2026-12-12

In the shadow-only mode (ADR-0072) the pool never claims a read at a head with no
tribunal shadow copy, so those reads wait. A second route claims only them,
through a hosted endpoint (ADR-0074), under its own cap; the pool's own reads do
not change.

**The entry.** `"uncopied_route"` in the `pool` entry, read only while
`only_shadow_copied` is true: `command` (as `pool.command`, carrying a positive
`--max-tokens N`), `model`, `prices`, `estimate_from_prompt` true and `daily_usd`.
A missing or malformed key is a pool entry error naming the fix, so the pool
claims nothing; left out, the pool claims as under ADR-0072.

**Which reads.** A pass takes eligible reads (ADR-0006) whose head has no shadow copy by the test ADR-0072 uses, never one at a copied head,
so the Forty-Second Measurement's pool side is unchanged. Each read is one request
at the route's model, side B and a blocker check included. An uncopied read that fell back to the pool stays open for
the route while its cap holds, and returns to every worker once it is reached.

**The cap.** Each ledger row of a route read carries `route: "uncopied"`. The
route's day is those rows' dollars on the local day, failed reads included; the
pool's sample, day budget and dashboard stage count the other rows only. A pass
takes no read once the day reaches `daily_usd`, each read taken reserving its
estimate (ADR-0023), so a pass can pass the cap by the reads in flight, and logs
`uncopied route cap reached: $<spent> of $<cap> spent today; no read claimed, <n>
wait`. The flag line (ADR-0045) counts both routes; `uncopied_route` in the health
file holds the day, the cap and the spend.

**Fail closed.** A failed call costs its tokens or its prompt-based estimate
(ADR-0074). A route read that errors (an HTTP 5xx, a timeout, an empty reply, no
items list) has its claim ended at once, so the read is open for the next pass;
its ledger row carries `commit`, `fault` and `why`. A pool read that exits with
no answer ends its claim the same way. Two `failure` rows at one head, on any
day, send it to the pool whatever the shadow-only mode, the day budget and sample
cap holding, and the second sends one inbox line. An error naming HTTP 402 or 429
is a `credit` fault, no failure of its head: the route is off for the local day,
the pool reads every uncopied head, one inbox line names it and `uncopied_route`
holds `off`. Before claiming, a pass asks the route's command one token
(`--max-tokens 1`, prompt `ok`): 402 or 429 turns the route off as above with no
read claimed; any other failure is left to the reads.

**Unparsable replies.** A reply the pool cannot parse (no items list, not one JSON
object, more than one answer) is kept, cut at 20,000 characters under its reason, in
`worker_pool/<project>.replies/` beside the pass log, one file per reply. At the
second kept reply for one read and head the pool stops claiming that read, and the
claim's end reason on the board says so; another reader takes it.

## ADR-0080: Each Commit Merged to the Main Line Gets One Cold Read Through the Side Route

Status: Accepted
Date: 2026-12-12

A bug can land across a squash merge or a stack of pull requests where no read
saw the change as it landed. `python -m tasks merge-review --project <name>`
reads once each commit on the main line's first-parent history (default
`origin/main`) committed in the window (default the last 24 hours), oldest first,
as its change from its first parent. It never posts to GitHub and never gates; its
findings feed the escape labels (ADR-0068).

**The read.** Each merge is a `large_diff_read` at the merge commit, base its
first parent, held for `merge-review-*` so no other worker claims it. The pool's
read answers it through the pool's `uncopied_route` command and model (ADR-0077),
whatever the shadow-only mode. Only checked blockers and concerns are findings. A
diff over the board's read cap, or with no change, is recorded `not read` with
why; a merge read is never split.

**The cap.** `"merge_review": {"daily_usd": <dollars>}` in the `pool` entry;
without it or the route, the command names the fix and reads nothing. A read is
a ledger row with `route: "merge_review"`; the day's spend is those rows' dollars
on the local day, failed reads included. At or past the cap before a read, the
merge is `cap reached` and stays unread, so a run passes the cap by one read at
most. The other caps and stages count only their own rows; the uncopied route's
estimate (ADR-0023) takes the model's rows of both. The per pull request flag
(ADR-0045) leaves these rows out.

**Once per merge.** A done read writes `<records>/merge_reviews/<repo>_<sha12>.json`:
the merge, its pull request (from the subject, as ADR-0068 finds it), the task,
model, cost, and each finding with `named_in`: the review reads on the pull
request's records with a checked finding in the same file quoting one of its lines
(8 or more non-space characters), `[]` for none, null with no record. A recorded
merge is not read again. A read with no answer writes no record: its calls are
priced as ADR-0074 prices them, its task is withdrawn, and the next run reads it.

**Digest and notice.** A run appends each merge's outcome and each finding to
`<records>/merge_reviews/<project>_digest_<day>.txt` and sends one line to the
project's inbox when its reads found anything. `--dry-run` lists what it would
read and writes nothing else. A run while another holds the merge-review lock
prints `skipped`; a merge with no answer exits 1.

## ADR-0197: One Adapter Module Owns the Headless Client's Command Lines, Stream Events and Result Fields

Status: Accepted
Date: 2026-12-28

The dispatcher spoke to the headless client in many places: a job's command line in `tasks/dispatch_job.py`, the pre-read's and the safety read's in `tasks/dispatch_preread.py` and `tasks/dispatch_safety_read.py`, and the stream's lines, content blocks, result, usage and cost fields read again in `dispatch_job`, `dispatch_denials`, `dispatch_web`, `dispatch_pause`, `dispatch_state` and `dispatch_budget`. Another client, or a company gateway in front of one, would have meant edits in each. `tasks/client_adapter.py` now holds most of it: the job and read command lines (`job_argv`, `read_argv`), the run of a read (`run_read`), the stream parse (`event`, `events`, `blocks`), the result's fields (`results`, `usage`, `cost`, `ended_clean`, `succeeded`, `capped`, `text`), the usage field names (`USAGE`, `CACHE_READ`, `PRICED`, which `dispatch_budget` imports), and a capability list: budget cap, tool list, hooks, settings file. A job and a read need all four, as their guards are hooks passed in a settings file, and `require` raises `AdapterError` before a command line is built for a client that lacks one. `client_adapter.of(cfg)` returns the print-mode adapter (`PrintMode`) for every project, as no config key names another yet; a second client is one new class in `ADAPTERS` and that key, read in `of`. The command lines and the read results pass their config to `of`, but the stream readers (`dispatch_job`'s result and stream reads, `dispatch_denials`, `dispatch_web`, `dispatch_state`, `dispatch_pause`'s marker check) call it with none, so a second client also threads a config to them. Some of the event shape stays with its readers: `dispatch_budget`'s `Monitor.feed` takes only the usage field names and still reads the event's `type`, `subtype`, `message`, per-message `usage` and content blocks itself, and `dispatch_state.stream_end` still reads the log's lines and the event's `type` and `subtype`. The tool names a caller allows or denies and the shape of the tool-call blocks (`tool_use`, `tool_result`) the readers walk stay with the callers.

The change only moves code: each call site's command line is the same, word for word. Tests (`tests/test_client_adapter.py`) pin every job and read command line against literal lists of what the call sites built before, the result fields from the last result, the stream parse skipping lines that are not an object, a client without hooks refused a job and a read, and a fake client driving a whole job round (`dispatch_run.run_job`) through a recording adapter: the client started with the pinned command line, and the round's tokens, cache reads and cost read from its result.

**Other callers, not moved:** `agent_tools/sweeps.py` (`agent_argv`, a cleanup sweep's own flags: `--allowedTools`, `--append-system-prompt`, JSON out), `llmorch/hosted_check.py` (a command line from config, and its `total_cost_usd` and success read; it is in the MCP server's import set, `RESTART_FILES` in `scripts/main_pull.py`, which a `tasks` import would widen), `eval_harness/m54_labeler.py` and `eval_harness/m63_repro.py` (measurement runs, left as their measurements ran them), `tasks/worker_pool.py` (the pool's calls, which guess a cost when the result gives none), `tasks/verify_run.py` (the verify probe), `tasks/fix_pr_apply.py` (a fix call's usage) and `tasks/escape_label.py` (`unwrap`'s read of the result envelope: `is_error`, `subtype` and `result`, from a command line the caller passes). Each builds a different command line or reads a different result shape, so moving them would change more than it moves; each can take the adapter when it next changes.

## ADR-0198: A Headless Job Loads Only the Tools, Skills and Servers It Uses

Status: Accepted
Date: 2026-12-28

A job's first turn held a median of 35,744 tokens in the LLMOrc rounds' stream logs (the last five were 34,744 to 38,103), of which the brief is about 2,000. The rest was the client's tool list (cron, worktree, workflow, plugin, notification and remote tools no job calls), the skill list, the hosted connectors' servers, and the coordinator's memory index, which a worktree of the same repository loads. The job's command line now names what it keeps, by the client's own switches (`tasks/client_adapter.py`): `--tools` with the project's `dispatch.tools`, by default Read, Edit, Write, Glob, Grep and Bash and each other tool `allowed_tools` names (a narrow `allowed_tools` still loads the six, and the permissions refuse what it does not allow), with TaskStop and ToolSearch, which need no permission, added to either, `--strict-mcp-config` so only the `mcp_flag` config's servers load, `--disable-slash-commands` unless `tools` names Skill, and the client's auto-memory switch off in the job's environment (`job_env`). The Bash patterns in `--disallowed-tools` stay: they refuse commands, not tools. A `tools` list that leaves out a tool `allowed_tools` names is refused, so no allowed tool is dropped by mistake.

**What the logs show jobs use** (466 LLMOrc and 263 Havne rounds, 36,427 tool calls): Bash, Edit, Read, Grep, Write and Glob nearly all of them; TaskStop 6 (stopping a run the client moved to the background) and ToolSearch 106 (loading SendMessage, TaskStop, WebSearch, Monitor), kept on every job; PowerShell 7 and WebSearch (Havne), kept while Havne's `allowed_tools` names them; Skill 3 at LLMOrc (`docs`) and 8 at Havne (`linux`, `run-havne`), and Agent 8 at LLMOrc and 10 at Havne (Explore, general-purpose, web-fetch), dropped at LLMOrc. Havne keeps them only once its `projects.json` dispatch block (machine config, not in the repository) gets `"tools": ["Read", "Edit", "Write", "Glob", "Grep", "Bash", "PowerShell", "WebSearch", "Agent", "Skill"]`, a step after the merge, since the config check refuses the key before it; until then Havne jobs load the default set, without Agent and Skill; SendMessage and ListAgents, last used 12-23, which the brief already refuses as no one reads them; Monitor 2 and WebFetch 7, each refused every time. No job called an MCP tool, the hosted connectors' or Havne's own `llmorch` server's; the latter stays, as `mcp_flag` names it.

**Measured** with one-line prompts in an LLMOrc worktree: 32,089 first-turn tokens with the old command line, 8,971 with the new one (11,899 with auto-memory on), and 16,442 with Havne's set (Agent, Skill and WebSearch added). Each request of a round sends that prefix again, so at the logs' median of 32 turns a round an LLMOrc round sends about 740,000 fewer tokens (23,100 a turn), nearly all cache reads, and a Havne round about 500,000 (15,600 a turn at 33 turns). Tests (`tests/test_client_adapter.py`, `tests/test_dispatch_queue.py`) pin each job command line with the switches, the skill list kept when `tools` names Skill, auto-memory off in the job's environment, the default list from `allowed_tools`, and the refusals of a bad `tools`.

**Not changed:** the pre-read's and the safety read's command lines (ADR-0197's `read_argv`), which take the same switches when they next change.

## ADR-0201: Jobs Wait When the Client's Usage Runs Low or the Client Is Down, and Two Such Ends in a Row Open a Breaker for Every Job

Status: Accepted
Date: 2026-12-28

Nothing stopped a fill when the client's usage window was nearly spent (it reached 0.92 with overage off) or when the client was down: each queued job started, failed and spent its one retry. The headless client's stream carries what is needed, and the adapter (ADR-0197) reads it; `tasks/dispatch_usage.py` keeps what it reads in `usage.json` in the dispatch state folder.

- **Windows and the hold.** The adapter reads each `rate_limit_event` of a stream log (`rateLimitType`, `utilization` as a share of the window, a value over 1.5 a percent and one over 1 up to it the whole window, `resetsAt`, `status`, `isUsingOverage`). A job's runner reads its own log at its end and each fill reads the logs of the jobs of the last 12 hours, oldest change first, so the newest reading of a window wins and a window past its reset is dropped. While a window is at or over `dispatch.usage_hold` (a share from 0 to 1, default 0.90, 0 turns the hold off) and has not reset, `plan` blocks every queued item, a report line too, until the window's reset time, except an item tagged `urgent` (`[ready: sonnet high urgent]`, kept on its record and its later rounds). A window the client is already spending overage in does not count. Running jobs go on.
- **Waiting, not failed.** The adapter classifies how a run could not go on: authentication, usage, rate or server, from an assistant message's `error` field, a retry notice's status, and an error result that opens in one of the client's own shapes (an `API Error:` line with its status or network words, its login message, its usage-limit or credit message), with a rejected window's reset time. Any other error result counts only when an error event of the stream agrees, and an assistant message with no error after that event ends it (the client recovered), so a job's own words naming a 500, a quota or a timeout are no outage. An item whose rounds end so more than `WAITS_MAX` (4) times fails instead, with one line to `report_to`. A job whose client ended on one of them is recorded `waiting`, not `failed` (a fix round's pull request is `held` with its round kept in `fix_due`): no retry is spent (the record is marked as a round whose client did not run, so neither `fix_rounds` nor the round cap counts it), its worktree is kept and locked, and its record holds the error, when it looks again and how many waits it had. A task resumes in its kept worktree when the fill's resume pass (`tasks/dispatch_wait.py`) finds its wait over, the start gate open and either its window reset or a cheap check passing: one tool-less read by the cheapest model under a 5 cent cap, made once per pass. The fill makes that check, the breaker's check, the re-reads and the safety read restarts before it takes the start lock, which every start, end and event waits only 30 s for, and takes the lock only to claim and to write, reading the record again. A check that fails puts the next look one wait on, 5 minutes doubling to 4 hours, counted across the item's rounds. A person may `dispatch resume` or `dispatch drop` a waiting job.
- **The breaker.** The latest outage end of each job is kept, and two jobs in a row ending that way, with no round ending in a result of its own (clean or an error that is no outage) between them, open the breaker for every job: the start gate refuses every new job, retry, resume and fix round (an urgent item too, since a client that is down fails it), and the safety read starts none. It lifts at the window's reset time when the errors named one, else at its own look time, when a cheap check passes; a failed check makes the next look longer. One line goes to `report_to` when it opens, naming the jobs and the error and until when, and one when it closes; `status` shows the breaker with why and until when, or the window that holds fills, and each live window.
- **A review stage that cannot run.** A pre-read or a safety read whose client ended on one of the four is `unavailable`, not `failed` or clean. The pre-read's pull request is held (never armed, a safety one's owner arm left as it is) while the read at its head is unavailable, and the fill's re-read runs it again once the client is back and its next look is due (5 minutes on, then 10 doubling to 4 hours), in a detached worktree at the read's head removed after, since the job's own may be gone or moved on, and settles the pull request at once; a later round reads again as no read counted. A safety read that cannot run, or a push while the hold is on, leaves the head's marker `unavailable`: the pull request is held (the owner's arm left as it is), and once the client is back the fill starts the read again and settles the pull request when it has ended.

The default threshold of 0.90 leaves room for the jobs already running when a window was seen to reach 0.92 with overage off; a client without rate limit events never holds on a window and still waits on its errors. Tests (`tests/test_dispatch_usage.py`) replay real-shaped and made-up streams and results against a fake client: the event fields, each error kind and a stream with no result, the hold over and under the threshold, with the hold off, in overage and past a reset, the plan's blocks and the urgent exception, the start gate, one outage end and two, the same job twice, a clean job ending the run, the breaker's one line each way, a check that passes, fails with longer waits and times out, a reset closing it with no check, a whole job round ending waiting with nothing spent and the worktree kept, a fix round held with its round kept, the waits growing, the resume pass at each wait and each hold, the pre-read and safety read unavailable, held and read again (in a tree at the head, each look later), a job's own error words and a recovered retry read as no outage, the cap of waits, and the fill's checks and re-read made with the start lock free. The life cycle table (ADR-0143, State) holds the `waiting` state and its moves.
