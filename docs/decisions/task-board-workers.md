# Task Board Workers

The headless worker pool's budget, ledger and reply parsing, and the adapter through which the dispatcher runs its headless client.

## ADR-0023: The Pool Reserves Its Reads' Estimates; the Budget Line Names the Cap

Status: Superseded by ADR-0032 in a read's estimate; the rest stands
Date: 2026-12-05
Supersedes: ADR-0006

The pool is the main token spend (about $3.35 for a strong-model read), so its
spend is a ledger with a daily cap that counts reads in flight.

**Ledger.** Each read with a model call adds one line to `<records>/worker_pool/<name>.costs.jsonl`, append-only: time, task, pull request, side, model, outcome, calls, dollars and `estimated` (ADR-0032), summed over the read's calls. A call whose JSON has no numeric `total_cost_usd` fails, so no spend goes uncounted. A ledger line that is not an entry fails the pass, which claims nothing. Side A and side B count toward the day's budget.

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

**Reservation.** A pass takes eligible reads in the board's claim order, up to its limit. Each read taken reserves its estimate, and each later read's stage is found from the spend plus the estimates reserved so far. A read that stage holds back waits for the next pass (`budget reserved: <n> reads wait on $<x> reserved for the reads in flight`) and keeps its fallback (ADR-0022); only the stage from the spend itself returns a fallback read to every worker.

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

**The read.** Each merge is a `large_diff_read` at the merge commit, base its first parent, held for `merge-review-*` so no other worker claims it. The pool's read answers it through the pool's `uncopied_route` command and model (ADR-0077), whatever the shadow-only mode. Only checked blockers and concerns are findings. A diff over the board's read cap, or with no change, is recorded `not read` with why; a merge read is never split.

**The cap.** `"merge_review": {"daily_usd": <dollars>}` in the `pool` entry; without it or the route, the command names the fix and reads nothing. A read is a ledger row with `route: "merge_review"`; the day's spend is those rows' dollars on the local day, failed reads included. At or past the cap before a read, the merge is `cap reached` and stays unread, so a run passes the cap by one read at most. The other caps and stages count only their own rows; the uncopied route's estimate (ADR-0023) takes the model's rows of both. The per pull request flag (ADR-0045) leaves these rows out.

**Once per merge.** A done read writes `<records>/merge_reviews/<repo>_<sha12>.json`:
the merge, its pull request (from the subject, as ADR-0068 finds it), the task,
model, cost, and each finding with `named_in`: the review reads on the pull
request's records with a checked finding in the same file quoting one of its lines
(8 or more non-space characters), `[]` for none, null with no record. A recorded
merge is not read again. A read with no answer writes no record: its calls are
priced as ADR-0074 prices them, its task is withdrawn, and the next run reads it.

**Digest and notice.** A run appends each merge's outcome and each finding to `<records>/merge_reviews/<project>_digest_<day>.txt` and sends one line to the project's inbox when its reads found anything. `--dry-run` lists what it would read and writes nothing else. A run while another holds the merge-review lock prints `skipped`; a merge with no answer exits 1.

## ADR-0197: One Adapter Module Owns the Headless Client's Command Lines, Stream Events and Result Fields

Status: Accepted
Date: 2026-12-28

The dispatcher spoke to the headless client in many places: a job's command line in `tasks/dispatch_job.py`, the pre-read's and the safety read's in `tasks/dispatch_preread.py` and `tasks/dispatch_safety_read.py`, and the stream's lines, content blocks, result, usage and cost fields read again in `dispatch_job`, `dispatch_denials`, `dispatch_web`, `dispatch_pause`, `dispatch_state` and `dispatch_budget`. Another client, or a company gateway in front of one, would have meant edits in each. `tasks/client_adapter.py` now holds most of it: the job and read command lines (`job_argv`, `read_argv`), the run of a read (`run_read`), the stream parse (`event`, `events`, `blocks`), the result's fields (`results`, `usage`, `cost`, `ended_clean`, `succeeded`, `capped`, `text`), the usage field names (`USAGE`, `CACHE_READ`, `PRICED`, which `dispatch_budget` imports), and a capability list: budget cap, tool list, hooks, settings file. A job and a read need all four, as their guards are hooks passed in a settings file, and `require` raises `AdapterError` before a command line is built for a client that lacks one. `client_adapter.of(cfg)` returns the print-mode adapter (`PrintMode`) for every project, as no config key names another yet; a second client is one new class in `ADAPTERS` and that key, read in `of`. The command lines and the read results pass their config to `of`, but the stream readers (`dispatch_job`'s result and stream reads, `dispatch_denials`, `dispatch_web`, `dispatch_state`, `dispatch_pause`'s marker check) call it with none, so a second client also threads a config to them. Some of the event shape stays with its readers: `dispatch_budget`'s `Monitor.feed` takes only the usage field names and still reads the event's `type`, `subtype`, `message`, per-message `usage` and content blocks itself, and `dispatch_state.stream_end` still reads the log's lines and the event's `type` and `subtype`. The tool names a caller allows or denies and the shape of the tool-call blocks (`tool_use`, `tool_result`) the readers walk stay with the callers. The change only moves code: each call site's command line is the same, word for word. Tests (`tests/test_client_adapter.py`) pin every job and read command line against literal lists of what the call sites built before, the result fields from the last result, the stream parse skipping lines that are not an object, a client without hooks refused a job and a read, and a fake client driving a whole job round (`dispatch_run.run_job`) through a recording adapter: the client started with the pinned command line, and the round's tokens, cache reads and cost read from its result. **Other callers, not moved:** `agent_tools/sweeps.py` (`agent_argv`, a cleanup sweep's own flags: `--allowedTools`, `--append-system-prompt`, JSON out), `llmorch/hosted_check.py` (a command line from config, and its `total_cost_usd` and success read; it is in the MCP server's import set, `RESTART_FILES` in `scripts/main_pull.py`, which a `tasks` import would widen), `eval_harness/m54_labeler.py` and `eval_harness/m63_repro.py` (measurement runs, left as their measurements ran them), `tasks/worker_pool.py` (the pool's calls, which guess a cost when the result gives none), `tasks/verify_run.py` (the verify probe), `tasks/fix_pr_apply.py` (a fix call's usage) and `tasks/escape_label.py` (`unwrap`'s read of the result envelope: `is_error`, `subtype` and `result`, from a command line the caller passes). Each builds a different command line or reads a different result shape, so moving them would change more than it moves; each can take the adapter when it next changes.

## ADR-0198: A Headless Job Loads Only the Tools, Skills and Servers It Uses

Status: Accepted
Date: 2026-12-28

A job's first turn held a median of 35,744 tokens in the Takkel rounds' stream logs (the last five were 34,744 to 38,103), of which the brief is about 2,000. The rest was the client's tool list (cron, worktree, workflow, plugin, notification and remote tools no job calls), the skill list, the hosted connectors' servers, and the coordinator's memory index, which a worktree of the same repository loads. The job's command line now names what it keeps, by the client's own switches (`tasks/client_adapter.py`): `--tools` with the project's `dispatch.tools`, by default Read, Edit, Write, Glob, Grep and Bash and each other tool `allowed_tools` names (a narrow `allowed_tools` still loads the six, and the permissions refuse what it does not allow), with TaskStop and ToolSearch, which need no permission, added to either, `--strict-mcp-config` so only the `mcp_flag` config's servers load, `--disable-slash-commands` unless `tools` names Skill, and the client's auto-memory switch off in the job's environment (`job_env`). The Bash patterns in `--disallowed-tools` stay: they refuse commands, not tools. A `tools` list that leaves out a tool `allowed_tools` names is refused, so no allowed tool is dropped by mistake. **What the logs show jobs use** (466 Takkel and 263 Havne rounds, 36,427 tool calls): Bash, Edit, Read, Grep, Write and Glob nearly all of them; TaskStop 6 (stopping a run the client moved to the background) and ToolSearch 106 (loading SendMessage, TaskStop, WebSearch, Monitor), kept on every job; PowerShell 7 and WebSearch (Havne), kept while Havne's `allowed_tools` names them; Skill 3 at Takkel (`docs`) and 8 at Havne (`linux`, `run-havne`), and Agent 8 at Takkel and 10 at Havne (Explore, general-purpose, web-fetch), dropped at Takkel. Havne keeps them only once its `projects.json` dispatch block (machine config, not in the repository) gets `"tools": ["Read", "Edit", "Write", "Glob", "Grep", "Bash", "PowerShell", "WebSearch", "Agent", "Skill"]`, a step after the merge, since the config check refuses the key before it; until then Havne jobs load the default set, without Agent and Skill; SendMessage and ListAgents, last used 12-23, which the brief already refuses as no one reads them; Monitor 2 and WebFetch 7, each refused every time. No job called an MCP tool, the hosted connectors' or Havne's own `llmorch` server's; the latter stays, as `mcp_flag` names it. **Measured** with one-line prompts in a Takkel worktree: 32,089 first-turn tokens with the old command line, 8,971 with the new one (11,899 with auto-memory on), and 16,442 with Havne's set (Agent, Skill and WebSearch added). Each request of a round sends that prefix again, so at the logs' median of 32 turns a round a Takkel round sends about 740,000 fewer tokens (23,100 a turn), nearly all cache reads, and a Havne round about 500,000 (15,600 a turn at 33 turns). Tests (`tests/test_client_adapter.py`, `tests/test_dispatch_queue.py`) pin each job command line with the switches, the skill list kept when `tools` names Skill, auto-memory off in the job's environment, the default list from `allowed_tools`, and the refusals of a bad `tools`. **Not changed:** the pre-read's and the safety read's command lines (ADR-0197's `read_argv`), which take the same switches when they next change.

## ADR-0202: A Headless Hand-Check Read Is Kept Sealed Until the Coordinator's Own Findings Are Recorded

Status: Accepted
Date: 2026-12-28

M-86 asks whether a read with a fixed input finds what the coordinator's hand check finds, at a lower cost, so neither read may see the other before both are made. `dispatch.hand_read` (absent by default; `{"on": false, "model": "opus", "effort": "high", "max_cost_usd": 4, "total_cap_usd": 60, "max_pulls": 20, "days": 21, "timeout_min": 20}`) turns on one headless read (`tasks/dispatch_hand_read.py`) of a non-safety job pull request that is ready for its hand check: at the end of a round that leaves it open once its pre-read is over (clean, failed, skipped or off, or the round is the fix round the pre-read's findings started), once per pull request by that road. `dispatch hand-read <pr>` makes one by hand, also with `on` false and for a later head. It uses the pre-read's runner (`dispatch_preread.run_client`, the read tools only, the settings file whose hook confines Read, Glob and Grep to the client's working folder) through the adapter's `read_argv`, which now takes an effort. The input is fixed: the `round --pr` packet, the task text, the diff against the trunk and read-only access to a detached worktree at the head origin has for the branch (the safety read's `tree_at`), removed when the read ends, so a round that starts in the job's worktree meanwhile changes nothing it reads. It returns each finding as file, line, claim, fix and serious or minor (serious as in M-85), or none, at most 20; a finding that names a line the file lacks is kept, for the labeling to call false. **Sealed:** the record is `<state_dir>/hand_reads/pr-<n>/<head>.json`, apart from the job record, so no status line, report or packet carries it. The one notice, to report_to, says only that a sealed read exists at the head, with its cost. `dispatch hand-read-show <pr>` refuses until `dispatch hand-read-record <pr> --head <sha> --findings-file F [--cost-usd N]` has written the coordinator's findings for that head (a JSON list of file, line, claim, fix and severity, `[]` for none), once and never over; then it prints both lists. A read at a head the coordinator already recorded is refused, as the packet reads the hand check's open blockers. **Spend:** `max_cost_usd` is the client's own cap on one read; no read starts when that cap on top of what the reads cost in all passes `total_cap_usd`, when `max_pulls` pull requests are read, or `days` days after the first read (M-86's stop). One read stands at each head (its file is made by an exclusive create, and a retake of an old record is made under the head's own lock, so a second starter finds the first one's running mark and is refused); a failed read, a running one whose process ended, or one skipped before the client was called (the head no longer origin's, no diff) is read again and its cost carried, and a skipped read counts towards neither the pull requests read, the days nor "read already". A read that fails after the client ran without its spend being read (a timeout, output that is not JSON) is recorded at `max_cost_usd`, so the total cap does not undercount. **Report:** `dispatch hand-read-report` prints, for each head both reads are open on, the merged list in a shuffle the head fixes, with no source and no severity, for blind labeling; with `--labels F` (finding id to serious, minor or false, or `{"label": ..., "same": id}` for a repeat of another finding) it prints each side's valid serious, valid minor and false counts, the findings left unlabeled, each side's cost over the heads both reads are open on (the header line carries the spend of every read) and the valid serious findings only one side made. `hand-read-show --head` takes the start of a head the pull request has a record at, such as the 7 characters the messages print. The read arms nothing, holds nothing and starts no fix round; the findings of either read go to the job as today, by the coordinator.

**Past the sample (amended 2026-12-28):** the stop would leave every draft after the sample unread, though the read found 10 of M-86's 13 serious findings. `hand_read.after_sample` (false by default) and `weekly_cap_usd` (20) let a pull request the stop refuses (it has no read in the sample) be read at the round's end, or by `dispatch hand-read`, once per head, under the same `max_cost_usd`; no read starts when that cap on top of what the reads past the sample cost in the last 7 days passes `weekly_cap_usd`. Such a record carries `outside_sample: true`. It counts towards neither `max_pulls`, `days`, `total_cap_usd` nor "read already" for a pull request of the sample, and `hand-read-report` leaves it out of the pull requests read, the spend, the merged list and every count, so M-86's numbers are the sample's alone; the report adds one line with the reads outside it and their spend in the last 7 days. The read stays sealed, arms nothing and holds nothing. Once the stop has closed the sample, a pull request read in it gets no read at a later head; a pull request with a read outside the sample stays outside it at every later head, though the stop reopens (a read that ended skipped no longer counts). `weekly_cap_usd` under `max_cost_usd` is refused as a config, as no read past the sample could start.

**Reader tests (amended 2027-01-01):** the read has Read, Glob and Grep and runs nothing, and M-58's verifier caught 0 of 10 bugs because it tested only what the subject stated. `hand_read.repro_tests` (false by default) starts from the reader's own suspicion instead: the brief adds a paragraph naming the project's repro rule's allowed commands (ADR-0105) and inviting a `repro` on a finding, `{"path", "text", "command"}`, a new file and one command (`tasks/reader_repro.py`). After the read, the tests of the kept findings, at most 3 and at most the rule's `per_head`, none started past its `pass_s`, are each written as a new file into a fresh worktree at the head (`repro_runner.run(..., fresh=True)`: a path the head already has, or one that resolves outside the tree, is refused, so a test never replaces the head's code) and run under the rule's allowlist, timeout and no network; with no rule each is refused. A row reads `supports` only for a nonzero exit whose log shows a failed assertion and no error; an import or syntax error, an `ERROR:` or no test run is `broken`, and passes, error, timeout and refused are the runner's status. The rows go in the record's `repros` with `repro_version` `rt1`, apart from `findings`, which stay as the read gave them: a supporting test is evidence beside its finding, and a passing, broken or refused one never clears a finding, so `hand_check` and the counts read nothing of them and no result approves. `hand-read-show` lists the rows once the seal opens. With the key off the brief is word for word the one before. It stays off until its own registered measurement, the read with and without tests on M-58's known bugs (`docs/fixtures/m58_heads.json`) and its clean heads, reports.

**What it does not do:** the seal is the command's, not the file system's: the record is a plain file in the state folder, and a session that reads it first has broken the measurement, which the coordinator's discipline keeps. M-86's ship rule is not coded: the report gives counts and costs. Tests (`tests/test_dispatch_hand_read.py`) pin the config defaults and refusals, the command line with the effort and the cap, the prompt's packet, task and diff, the confining settings, the read's tree holding the head while the job's worktree gains a commit and an edit and gone after a done, failed or timed-out read, a malformed finding dropped and a wrong line kept, one read per head, a failed read carrying its cost, the stop on spend, pull requests and days, the round end reading only a ready pull request and sending one notice with no finding in it, the seal refusing before the record and printing after it, the record's checks and its single write, the shuffle fixed by the head with no source in it, and the counts with repeats counted once.

## ADR-0216: One in N New Jobs Starts Without the Client's Git Instructions and the User's Output Style

Status: Accepted
Date: 2026-12-30

Takkel's jobs from 12-23 to 12-27 loaded a median 33.6k to 35.8k tokens at the first turn (input, cache creation and cache read of the first request in the stream logs): 28 or 53 tools, 56 slash commands and up to 2 MCP servers. ADR-0198 cut that to a median 12.0k from 12-29 (183 jobs), so the 34k of the task is the old command line. **Measured** with one-line runs of the job command line (the job's model, 8 tools, strict MCP, no slash commands, auto-memory off): 9,017 tokens, of which tool schemas 5,643 (`--tools ""` gives 3,374), the client's system prompt about 1,993 (a `--system-prompt` replacement gives 7,024; not taken, as it carries the client's own safety text), the client's commit and pull request instructions with its git status snapshot 621 (8,396 without), and the user's Concise output style 482 (8,535 with `outputStyle` default). The project and user instruction files (none in the repository or the user folder), rules, the memory index (auto-memory off), the skills list and MCP servers load nothing. The brief is the rest of a real job's first turn, about 2,950.

**Decision:** `dispatch.light_start` (absent or null: off; `{"one_in": n}`, default 1) puts one in `n` new jobs, those whose SHA-256 of `light-start:<item>` mod `n` is 0, in the light arm (`tasks/dispatch_light.py`). `dispatch_env.build` writes the arm into the job record as `light_start` true or false and, for a light job, adds `"includeGitInstructions": false` and `"outputStyle": "default"` to the job's settings file. The brief already says how a job commits, pushes and opens its pull request, and its rules and the deny hooks enforce it; a job's terminal text is read by no one. Only a new job (round 0) draws; each later round, fix rounds and a fold member's included, copies the round before's arm, or its absence, into its record (`dispatch_state.carry`), so a lineage is not split when the key is turned on or off or `one_in` changes. An arm already in the record stays. With the key off nothing is written; under `dispatch.run_in` (2027-01-01) the arm is drawn too, and a light job's clone gets a settings file holding the two keys, written through `llmorc-job inside` (`tasks/dispatch_clone_aids.py`, ADR-0184). The hooks, the deny file, the env and the permissions are the same in both arms, and the brief's safety lines are untouched. A light one-line run loads 7,914 tokens (-1,103), so a light job starts at about 10.9k with its brief, under the 20k the task set.

**Not taken:** dropping tools (each of the 8 is used; ADR-0198), replacing the system prompt (it holds the client's safety text), and `--setting-sources project,local` (8,743, -274 tokens, the user's attribution settings, which no job uses, and every other user setting with them). Tests (`tests/test_dispatch_light.py`) pin the key's parse and refusals, its settable path, the draw being the item's alone, a later round and a fold member's fix round keeping their lineage's arm or its absence after the key changes, no arm with the key off or under run_in and an arm already written kept, and a light job's settings gaining only the two keys beside the same hooks, env and deny file.

## ADR-0219: One `where` Call Runs Several Searches and File Ranges, and a Hook Names It After Four Single Reads

Status: Accepted
Date: 2026-12-30

Takkel's jobs since 12-23 made one tool call in two thirds of 25,548 turns, and the turns that only searched or read cost about 620 of the 1,073 USD those jobs spent: each such turn sends the whole context again for one small answer. **The command** is `agent_tools where` (ADR-0007's symbol lookup, extended rather than a new command): `where [<symbol> ...] [--grep <regex> ...] [--read <path>[:A[-B]] ...] [--in <pathspec> ...] [--cap <n>] [--commit C] [--json]`. A symbol answers as before; each `--grep` is a `git grep -E` of the working tree's tracked files (the commit's, with `--commit`; `--in` limits it); each `--read` prints a file's lines `A` to `B`, `A-` to the end, a bare path whole, from the working tree or the commit's blob. Answers print in that order under one cap (default 150 lines, `--cap`): an answer that fits a fair share of the room keeps every row, the rest split what those leave, and each cut answer ends in a line naming what it cut (matches by file, or the line numbers of a read), the head line giving the count of rows cut. A cap too small for the answers is refused with the least that works. Exit 1 when any answer found nothing (a symbol with no definition, a search with no match, a range past the file's end), 2 when the repository, a path, a range or a pattern cannot be read. `agent_tools/where_multi.py` holds it; `where <symbol>` alone prints and exits as before.

**The key and the hint.** `dispatch.multi_read` (absent or null: off; `{"one_in": n}`, default 1; set with `dispatch set multi_read`) puts one in `n` new jobs, those whose SHA-256 of `multi-read:<item>` mod `n` is 0 (its own draw, not `light_start`'s), in the armed arm (`tasks/dispatch_multi_read.py`). `dispatch_env.build` writes the arm into the job record as `multi_read` true or false; a later round copies its lineage's arm or its absence (`dispatch_state.carry`); nothing is drawn with the key off. Under `dispatch.run_in` (2027-01-01) the arm is drawn too: the clone gets a copy of the `where` command and of the hook, the modules they import alone, and a settings file with the switch and the hook (`tasks/dispatch_clone_aids.py`, ADR-0184), and the brief names the copy. An armed job's brief gains one line naming the command with its flags and the default cap (`dispatch_run.job_notes`), and its env gains `LLMORCH_MULTI_READ`, which switches on the plugin's `single_reads` PostToolUse hook (`plugin/hooks/single_reads.py`, run with the job's other post hooks). The hook reads the transcript's last turns; after four in a row that each made one call that only searches or reads (Read, Grep, Glob, a shell command of search, read or listing programs, `sed -n` or `where`) it adds one line of context naming the command, once per run (a mark in the temp folder, kept by session). It advises and never refuses; a mark that cannot be written, an unreadable transcript or a job not armed print nothing. **Not decided here:** whether the hint changes the share of single-call turns or the cost; that needs the key on for a sample of jobs and the arm in their records, which this ADR makes possible and does not measure. Tests (`tests/test_where_multi.py`, `tests/test_single_reads.py`, `tests/test_dispatch_multi_read.py`) pin the ranges, searches at a commit and in the tree, the cap holding for any mix with each cut named, the exits, the four-turn run and its once-per-run mark, the key's parse, draw, lineage and run_in draw, the env and the brief's line; `tests/test_dispatch_relay_aids.py` runs the clone's copy of the command and the hook with nothing of the runner's checkout on the path. **clangd (2027-01-01).** `where --clangd[=DB]` (`agent_tools/where_clangd.py`, in `where <symbol>` and each symbol of a multi call) takes a C or C++ symbol's callers and tests from clangd's references under `compile_commands.json` (the path given, its folder, or with a bare flag the checkout's own or the newest `build*/` one), read from the working tree; the index's text hits clangd does not tie to the symbol are dropped and counted, the references it found that the text search did not are added, and the notes end the digest (`clangd` in `--json`). No database, no clangd on the path, a clangd that will not start or does not answer in 180 s gives the index's answer with a note, never an error; without the flag nothing changes. On Havne, 17 `Class::method` symbols from the last 80 `core/src` commits: the index gave 1,977 C++ callers and tests and clangd 1,795; of the 197 lines clangd dropped, read by hand, 196 were another thing of the same name and 1 a real call through a template parameter (`w.rest()` in `worker_turn.h`); clangd added 15 real unqualified member calls; 1 symbol fell back to the index, and each answer took 1.6 to 16 s. It stays a flag a job asks for, not the default, since each answer starts clangd. `tests/test_where_clangd.py` pins it against a fake LSP server, with one real-clangd test that skips without clangd.

## ADR-0220: One in N New Jobs Starts With the Files and Symbols Its Item Names Already Looked Up

Status: Accepted
Date: 2026-12-30

Takkel's jobs since 12-23 spent about 300 of 1,073 USD before their first edit, most of it finding the files and functions their item already names. **The pack.** `agent_tools/where_pack.py` reads the item's text with no model and takes, in the text's order and each once: paths (`a/b.py`, with `:A` or `:A-B` when the text gives one), dotted names (`module.name`, `Class::name`), single names in backticks, snake_case and CamelCase words, and hyphened words (a command's name). At one commit, read from git objects, a path resolves to the tracked file it names or the one tracked file ending in it; a symbol through `where`'s index (`agent_tools/where.py`, ADR-0007) to its definitions, and a `module.name` whose qualifier is a file's stem to the name's definitions in that file; a symbol with no definition, or a hyphened word read with `_` for `-`, to the one code file with that stem. Each resolved name is an entry: a symbol's definitions (at most 2) as path and line range, the definition's text when it is at most 12 lines and 900 characters, and its callers and tests (at most 4 each, with the rest counted); a file's line range (the text's, or the whole file) and, for a Python module, the files that use it and its tests. A path or symbol that resolves to nothing is left out and counted in the head line; a hyphened word that names no file is prose and is not counted. At most 24 names are looked up (the rest counted). **The cap.** The pack is at most 60 lines and 6,000 characters with its head line; entries are kept whole in order while they fit and an entry that does not fit is cut and counted, never shortened. An item that resolves to nothing adds nothing.

**The key.** `dispatch.job_lookup` (absent or null: off; `{"one_in": n}`, default 1; `dispatch set job_lookup`) puts one in `n` new jobs, those whose SHA-256 of `job-lookup:<item>` mod `n` is 0 (its own draw), in the armed arm (`tasks/dispatch_job_lookup.py`). `dispatch_env.build` writes the arm into the job record as `job_lookup` true or false; a later round copies its lineage's arm or its absence (`dispatch_state.carry`); nothing is drawn with the key off. Under `dispatch.run_in` (2027-01-01) the arm is drawn too and the pack is read on the host tree at the job's start head, the commit its clone starts at. An armed task round's brief ends in the pack (`dispatch_run.job_notes`), read at the worktree's HEAD after the rebase and prepare, which for a new job is its base commit, and the record gains `job_lookup_pack` (commit, entries, names left out, entries cut, lines, characters); any error in the lookup, a tree git cannot read or a fault in the pack's code alike, records the error's type and text there and starts the job without a pack, never failing the round. A fix round gets none: its brief is the pull request's. **Not decided here:** whether the pack lowers the cost before a job's first edit; that needs the key on for a sample of jobs and the two arms compared from their records. Tests (`tests/test_where_pack.py`, `tests/test_dispatch_job_lookup.py`) pin the names taken from a text, the entries and counts at a commit and not the working tree, the stem fallback, the cap with whole entries, the name limit, the key's parse, draw, lineage and run_in guard, and the brief's pack for an armed task round only.

## ADR-0241: One in N New Items of Size M or Tagged Safety Writes Its Plan First and Has One Read Check It

Status: Accepted
Date: 2027-01-01

A job's wrong approach is found today after the code is written: by the pre-read, the hand check or a person's note, and each costs a fix round. For llmorch's items merged from 12-24 to 01-01 (job records), the mean was 0.26 fix rounds a merged item started by a note, a pre-read, a read list, a held review or a person, and 0.68 for the safety ones. A plan read before any code is cheaper than a round, if it finds the same problems. **The key.** `dispatch.plan_check` (absent or null: off; `{"one_in": n}`, default 2; `dispatch set plan_check`) applies to a task's round 0 that is not a report and whose item is of size M (its roadmap tag, kept in the record as `size` by `dispatch._new`) or tagged safety. One in `n` of them, those whose SHA-256 of `plan-check:<item>` mod `n` is 0 (its own draw), are armed (`tasks/dispatch_plan_check.py`). `dispatch_env.build` writes the arm into the job record as `plan_check` true or false; a later round copies its lineage's arm or its absence (`dispatch_state.carry`); nothing is drawn with the key off or under `dispatch.run_in`, whose clone cannot run the check on the host. **The plan and its read.** An armed round 0's brief ends in a note (`dispatch_run.job_notes`): write the approach, the files it will touch and the tests that prove it done to `.dispatch-plan.md`, untracked, then run `python -m tasks.dispatch_plan_check` once. That command makes one read with `dispatch.pre_read`'s model in the job's worktree, confined as the pre-read is (read-only tools, at most 1 USD and 600 s), with the item's text, its design intent and the plan, and asks for blockers only as one JSON object; it keeps at most 6 and counts the rest. The job codes with them in hand and says in the pull request body which it left and why. **No approval by default.** A read that fails, times out, is refused, is answered by another model or gives no blockers list is kept as no check with its reason, and its message says it is not an approval; the command exits 0 whatever happens, so the check never stops a job. A round's check is made once: a kept one is printed again, a mark written before the read starts is read as no check if the read never ended, and an unarmed round or an empty plan file reads nothing and keeps nothing. **The record.** The check is kept in `plan_checks/<item>.json` in the state folder, with the verdict under `verdict` (not `state`, which names a job's state); the round's end (`dispatch_run._ending`) copies it into the job record as `plan_read`: the verdict, the plan, the blockers, the model, cost and minutes, and no check when the job ran none. **Not decided here:** whether the plan check lowers the cost per merged item, the note-driven fix rounds or the findings the pre-read and the hand check make; that needs the key on and the two arms compared from their records, under a registered measurement. Tests (`tests/test_dispatch_plan_check.py`) pin the key's parse, the eligibility, the draw, the lineage and the run_in guard, the brief's note for an armed round 0 only, the read's blockers and clean answers, no check on each failure, the check made once, the started mark, and the record's `plan_read`.