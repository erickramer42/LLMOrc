# Task Board Workers

The headless worker pool's budget, ledger and and reply parsing.

## ADR-0023: The Pool Reserves Its Reads' Estimates; the Budget Line Names the Cap

Status: Superseded by ADR-0032 in a read's estimate; the rest stands
Date: 2026-12-05
Supersedes: ADR-0006

The pool is the main token spend (about $3.35 for a strong-model read), so its
spend is a ledger with a daily cap, and a pass counts reads in flight against it.

**Ledger.** Each read with a model call adds one line to
`<records>/worker_pool/<name>.costs.jsonl`, append-only: local time and day,
task, pull request, poster, side, worker, model, outcome, calls, turns, dollars,
model time and `estimated` (ADR-0032), summed over the read's calls. A call
whose JSON has no numeric `total_cost_usd` fails, so no spend goes uncounted. A
ledger line that is not an entry fails the pass, which claims nothing. Side A
and side B (both first readers) count toward the day's budget.

**Stages.** The pool entry takes `daily_usd`, a positive number, and
`light_overflow_usd`, zero or more (zero when left out); without a valid
`daily_usd` a pass claims nothing. Before claiming, a pass sums the ledger's
lines for the local day (from local midnight):

- `open` below 80% of `daily_usd`;
- `warning` from 80%: the first pass of the day to see it logs one line and the
  health file keeps the day in `warned_day`;
- `light only` from `daily_usd`: only reads the light model takes are claimed,
  and a line counts the strong-model reads left waiting;
- `budget reached` from `daily_usd` plus `light_overflow_usd`: nothing is
  claimed, and a line says so with the reads waiting.

A read's model is chosen before the claim; a diff the pool cannot read takes the
strong model, so it waits in `light only`. A running read finishes whatever the
stage, so a day can end past a limit by the last read's cost. Reads past a limit
stay open for any other worker.

**Reservation.** A pass takes eligible reads in the board's claim order, up to
its limit. The first read's stage is found from the day's spend; each read taken
reserves its estimate, and each later read's stage is found from the spend plus
the estimates reserved so far. A read that stage holds back waits for the next
pass, and the pass logs `budget reserved: <n> reads wait on $<x> reserved for
the reads in flight`. Only the pass's own reads are in flight: a pass holds the
project's lock until its reads end. A read held back by a reservation keeps its
fallback (ADR-0022); only the stage from the spend itself returns a fallback
read to every worker.

A read's estimate is its pull request's last full read on the same model: the
last non-estimated ledger entry for that pull request and model whose task is
the read (side A or B) that pr-submit's record names with `read` `full`.
Without one, the median of the model's non-estimated entries over every day;
without those, zero. A delta read or a re-read is estimated at its pull
request's full read, which overstates it. A model with no entries reserves
nothing for its first reads.

**The budget line.** `pool budget <stage>: $<spent> of $<cap> cap ($<daily> +
$<light> light) spent <day>, <n> reads at $<x> each; most on #<pr> $<x> (<n>
reads), ...`. The cap is `daily_usd` plus `light_overflow_usd`, the parenthesis
left out when the overflow is zero, and the list names the day's three costliest
pull requests. The health file's `budget` holds the day, dollars, reads, dollars
per read, stage, limits and `top_prs` (pull request, dollars, reads);
`worker-pool-health` prints the line as `budget_line`. `pr-watch-service` reads
the health file: while today's stage is past `open`, the pass's
`last_pass.pool_budget` names it and the log gets one line each time the day or
stage changes. `pr-actions` and `pr-watch-service` show the line past the
warning share.

## ADR-0032: A Failed Pool Call Is Counted

Status: Accepted
Date: 2026-12-05
Supersedes: ADR-0023

A call that ran and then failed (a timeout, a nonzero exit, output that is not
JSON, an `is_error` reply, a reply from another model, one with no
`total_cost_usd`) had no ledger entry, so the daily and per pull request caps
undercounted real spend, and a reply whose item quote is not text raised out of
the pass so no read of that pass reached the ledger.

- **A started call counts.** Once the model command has started, a failed call
  is a ledger call. It costs the `total_cost_usd` its output reports, when the
  output is a JSON object with a number there; else `FAILED_CALL_USD` ($6.00
  with no price table, ADR-0074) and the entry's `estimated` is true. A command
  that could not start costs nothing. $6.00 is above every per-call cost the
  ledger holds (strong median $3.91, max $5.88; light median $0.59, max $2.06),
  so an estimated call never counts less than a real one did; the cap errs
  toward stopping early.
- **Every read is recorded.** Any exception in a read after its claim ends that
  read as an error with the calls made so far; the pass goes on and writes the
  ledger and the health file.
- **The caps count it.** An estimated entry counts toward the day's spend and
  its pull request's like any other. Every entry carries `estimated` (absent in
  an older ledger line: false), and the log line says `$<x> estimated`.
- **Estimates of later reads** (ADR-0023) leave out estimated entries.

A pass of failing calls can reach the cap, which stops the pool for the day; each
failed read's claim still lapses after its lease.

## ADR-0064: The Pool Keeps the Replies the Parser Discarded

Status: Accepted
Date: 2026-12-11

From 2026-12-03 to 2026-12-06, 9 reads ended in an error after the model call
was paid for ($17.8 of $412): 8 were "the reply is not one JSON object" and 1
"the note must be text of at most 2000 characters". The claim lapsed and the
read ran again in full.

**One object, found anywhere.** `worker_pool.parse` decodes every top-level JSON
object in the reply, bare, fenced or among prose, and takes the one that holds
an `items` list. Two objects with an `items` list, the same one twice included,
is an error (`the reply holds more than one JSON object with an items list`):
the pool never chooses between them. An object without an `items` list is not a
candidate. No object keeps `the reply is not one JSON object`; objects but no
`items` list keeps `the reply has no items list`. A reply cut off mid-object
gives the second error, and no inner item is taken from it.

**An over-long note is cut in the pool.** A note longer than `MAX_NOTE` (2,000)
is cut to `MAX_NOTE` characters ending in ` [note cut]` and sent with the items.
The board's limit and `kinds.note` stay, so a caller of `submit_result` still
gets the refusal. A cut note can drop a file mention the board's note check
looks for; the board's retry then asks for it.

**Fail closed.** A reply with no usable answer sends nothing and leaves the claim
to lapse; nothing is made up from a failed parse. The prompt, the model's output
shape and the judge do not change.

## ADR-0072: The Pool's Shadow-Only Mode Reads Shadow-Copied Heads Under a Sample Cap

Status: Accepted
Date: 2026-12-11

The Forty-Second Measurement (ADR-0002) scores the tribunal's shadow reads
against the pool's blockers on the same heads, so the pool's spend during its
sample goes only to heads the tribunal also reads, and the sample has a fixed
price.

**The switch.** `"only_shadow_copied": true` in a project's `pool` entry turns
the mode on, with `sample_usd`, a positive number of dollars, and
`sample_since`, a time with its UTC offset. Off or left out, the pool claims
as it does without the mode and the other two keys are not read. A mode with
either key missing or malformed is a pool entry error, so the pool claims
nothing.

**Which reads.** In the mode a pass narrows the eligible reads, before the
day's budget, to those whose pull request record at the read's commit names a
tribunal shadow copy (ADR-0056); a read posted by anyone but pr-watch has no
record and is not claimed; pr-watch's re-reads and blocker checks at a copied
head are. A read left out that fell back to the pool after an
expired claim returns to every worker with the reason `the pool reads only
shadow-copied heads`.

**The cap.** The sample's spend is the sum of the cost ledger's rows with
outcome `done` at or after `sample_since`; a failed read's spend does not
count. Once it reaches `sample_usd`, a pass claims nothing and logs one line,
`sample cap reached: $<spent> of $<cap> spent on done reads since <since>; no
read claimed, <n> wait`, and a read that fell back to the pool returns to
every worker. The reads in flight when the cap is reached finish, so the sample can
pass the cap by at most one pass of reads. A done row without a time that
parses is a ledger error, and the pass claims nothing. The health file's
`sample` holds the start, the cap and the spend so far.

The board, its claims and the pool's prompt do not change.

## ADR-0074: The Pool Can Read Through an OpenAI-Compatible Endpoint, Priced From Tokens

Status: Accepted
Date: 2026-12-11

A hosted API with no CLI, such as Lumo's (OpenAI-compatible, a credit a dollar),
reports no cost, so the pool needs a command for it and a price table.

**The network boundary.** `scripts/openai_chat_cli.py` touches the network through
`requests` only, beside `eval_harness/raw_call.py`, `mcp_server/` and
`tasks/pr_github.py`; the pool only runs it. It posts stdin to
`<base>/chat/completions` (`--base-url`, else `OPENAI_BASE_URL`) with the key from
the variable `--key-env` names (never in an argument, a printed line or a record)
and prints `result`, `is_error`, `modelUsage` (`inputTokens` without cached ones,
`outputTokens`, `cacheReadInputTokens`).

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
at $4); dear output can cost more. `daily_usd`, `pr_daily_usd` and the sample cap
(ADR-0072) hold unchanged.

**A single-call command estimates from its prompt.** 1.6M comes from multi-turn
reads; one request to a hosted endpoint costs far less (a Lumo read about $0.10
against $2.40 for 1.6M at $1.50). `"estimate_from_prompt": true` in the `pool`
entry, for a command that makes one request, prices a failed call with no counts
from the prompt `ask` sent: its UTF-8 bytes as input tokens (a token is at least a
byte, so never an undercount) plus the command's `--max-tokens` (or
`--max-tokens=N`) as output tokens, each at its price, `estimated`. With a price
table the command must carry a positive `--max-tokens`, else the pool entry is an
error naming the fix, since a guessed cap could undercount. Tokens a failed call
reported still price as above. Without the field the 1.6M rule stands; with no
price table the field does nothing and $6.00 stands; a value that is not true or
false is a pool entry error. The caps count the estimate as any ledger call.

## ADR-0077: The Pool Can Read Heads With No Shadow Copy Through a Side Route

Status: Accepted
Date: 2026-12-12

In the shadow-only mode (ADR-0072) the pool never claims a read at a head with no
tribunal shadow copy, so those reads wait. A second route claims only them, through
a hosted endpoint (ADR-0074), under its own cap; the pool's own reads, sample and
day budget do not change.

**The entry.** `"uncopied_route"` in the `pool` entry, read only while
`only_shadow_copied` is true (off, it is ignored): `command` (a list with `{model}`
once, as `pool.command`, carrying a positive `--max-tokens N`), `model`, `prices` (a
price for that model), `estimate_from_prompt` true and `daily_usd`, a positive
number of dollars. A missing or malformed key is a pool entry error naming the fix,
so the pool claims nothing; left out, the pool claims as under ADR-0072.

**Which reads.** A pass takes up to its read limit of the eligible reads (ADR-0006)
whose head has no shadow copy by the test ADR-0072 uses, never one at a copied head:
those stay with the pool's own command and model, so the Forty-Second Measurement's
pool side is unchanged. Each read is one request at the route's model, side B and a
blocker check included. An uncopied read that fell back to the pool stays open for
the route while its cap holds, and returns to every worker (ADR-0072) once it is
reached.

**The cap.** Each ledger row of a route read carries `route: "uncopied"`. The
route's day is those rows' dollars on the local day, failed reads included; the
pool's sample (ADR-0072), day budget and dashboard stage count the other rows only.
A pass takes no read once the day reaches `daily_usd`, each read taken reserving its
estimate (ADR-0023), so a pass can pass the cap by the reads in flight. Past it a
pass logs `uncopied route cap reached: $<spent> of $<cap> spent today; no read
claimed, <n> wait`. The flag line (ADR-0045) counts both routes; `uncopied_route` in
the health file holds the day, the cap and the spend.

**Fail closed.** A failed call costs its tokens or its prompt-based estimate (ADR-0074). A route read that errors (an HTTP
5xx, a timeout, an empty reply, no items list) has its claim ended at once, so the read is open for the next pass; its ledger
row carries `commit`, `fault` and `why`. A pool read that exits with no answer ends its claim the same way (one waiting on a
retry finishes on that answer). Two `failure` rows at one head (pull request and commit), on any day, send it to the pool
whatever the shadow-only mode, the day budget and sample cap holding. An error naming HTTP 402 or 429 is a `credit` fault, no
failure of its head: the route is off for the local day, the pool reads every uncopied head, and the pass sends one inbox
line naming it; `uncopied_route` holds `off`. Before claiming, a pass asks the route's command one token (`--max-tokens 1`,
prompt `ok`): HTTP 402 or 429 turns the route off as above with no read claimed; any other failure is left to the reads. A
head's second route failure sends one inbox line.

## ADR-0080: Each Commit Merged to the Main Line Gets One Cold Read Through the Side Route

Status: Accepted
Date: 2026-12-12

A pull request's reads see its heads, so a bug can land across a squash merge
or a stack of pull requests where no read saw the change as it landed.
`python -m tasks merge-review --project <name> [--since ISO] [--ref REF]
[--dry-run]` reads once each commit on the main line's first-parent history
(default `origin/main`, fetched first) committed in the window (default the
last 24 hours), oldest first, as its change from its first parent. It never
posts to GitHub and never gates; its findings feed the escape labels (ADR-0068).

**The read.** Each merge is a `large_diff_read` at the merge commit, base its
first parent, posted by `merge-review` and held for `merge-review-*`, so no
other worker claims it. The pool's read (`worker_pool.read_one`: prompt, quote
recheck, board checks, one retry) answers it through the pool's
`uncopied_route` command and model (ADR-0077), whatever the shadow-only mode.
Only checked blockers and concerns are findings. A merge with no checkout gets
a worktree, removed after the read. A diff over the board's read cap, or with
no change, is recorded `not read` with why; a merge read is never split.

**The cap.** `"merge_review": {"daily_usd": <dollars>}` in the `pool` entry;
without it or the route, the command names the fix and reads nothing. A read's
calls are a pool ledger row with `route: "merge_review"`; the day's spend is
those rows' dollars on the local day, failed reads included. At or past the cap
before a read, the merge is `cap reached` and stays unread, so a run passes the
cap by one read at most. The uncopied route's cap counts only its own rows; the
pool's day budget, sample and dashboard stage count neither route; the uncopied
route's estimate (ADR-0023) takes the model's rows of both. A row names no pull
request, so the per pull request flag (ADR-0045) leaves it out.

**Once per merge.** A done read writes `<records>/merge_reviews/<repo>_<sha12>.json`:
the merge, its pull request (from the subject, as ADR-0068 finds it), the task,
model, cost, and each finding's file, line, quote, claim and `named_in`: the
review reads on the pull request's records with a checked finding in the same
file quoting one of its lines (whitespace collapsed, 8 or more characters that
are not spaces), `[]` for none, null with no record. A recorded merge is not
read again. A read with no answer writes no record: its calls are priced as
ADR-0074 prices them, an unfinished task is withdrawn, and the next run reads it.

**Digest and notice.** A run appends to `<records>/merge_reviews/<project>_digest_<day>.txt`
(local day) each merge's outcome and each finding's severity, file:line, whether
the reviews named it, claim and quote, and sends one line to the project's inbox
(`notify.inbox_file`) when its reads found anything. `--dry-run` fetches and
lists what it would read, and writes nothing else. A run while another holds
the merge-review lock prints `skipped`; a merge with no answer exits 1.
