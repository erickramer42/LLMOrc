# Task Board Workers

The headless worker pool's budget, ledger and reply parsing, and the local tribunal as a board worker.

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
  output is a JSON object with a number there; else `FAILED_CALL_USD` ($6.00)
  and the entry's `estimated` is true. A command that could not start costs
  nothing. $6.00 is above every per-call cost the ledger holds (strong median
  $3.91, max $5.88; light median $0.59, max $2.06), so an estimated call never
  counts less than a real one did; it overstates a light-model call and the cap
  errs toward stopping early.
- **Every read is recorded.** Any exception in a read after its claim ends that
  read as an error with the calls made so far; the pass goes on and writes the
  ledger and the health file.
- **The caps count it.** An estimated entry counts toward the day's spend and
  its pull request's like any other. Every entry carries `estimated` (absent in
  an older ledger line: false), and the log line says `$<x> estimated`.
- **Estimates of later reads** (ADR-0023) leave out estimated entries.

A pass of failing calls can reach the cap, which stops the pool for the day; each
failed read's claim still lapses after its lease.

## ADR-0055: The Local Tribunal as a Board Worker, in Shadow

Status: Superseded by ADR-0056 in pr-watch posting shadow copies; the rest stands
Date: 2026-12-06

Pull request reads have two hosted readers (the pool and Lumo). The local
tribunal (two Ollama models in a debate, judged by `adjudication.py`) fails
differently: other weights, another prompt, a debate and deterministic
guardrails before anything counts as a blocker. Diverse redundancy is how a
reliable result comes from unreliable parts. Its reads of new Havne diffs are
also fresh samples, never tuned on.

**The command.** `python -m tasks tribunal-worker --project NAME` runs one pass.
It lists the project's open `large_diff_read` tasks held for a worker pattern
starting with `tribunal` (posted with `--workers 'tribunal*'`), in the board's
claim order. A read the tribunal's input check refuses (`debate.check_input`: no
code, or a round-1 request over `NUM_CTX - NUM_PREDICT` tokens) is left
unclaimed and listed with the reason. The first read that passes is claimed as
`tribunal-<task id suffix>` and answered; one read per pass, since the GPU runs
one debate at a time. The command exits 1 when the claim was released or
refused.

**The index is the read's base.** A profile's committed index is built at one
old commit, so a later diff's pack may describe other versions of the changed
files. Before the input check the worker builds an index of the read's base
commit without a model (`--index --no-llm`) from a detached worktree of the
project's repository at the base, removed after, kept per commit under
`tribunal/indexes/<base>.json` and reused; the input check and the debate read
it. A read whose base cannot be indexed is left unclaimed with the reason and
nothing is sent; no debate runs on the committed index. A profile with no index
has no pack.

**The debate.** `debate.run_debate` runs unchanged on the task's diff, no code
context, the base index, the task's question as the proposal (else a fixed
line), the project's profile, and its record under the board's records folder,
`tribunal/`, stamped with the task and worker. No prompt, template or layer note
changes.

**The answer comes from the verdict.** `adjudication.py` decides; the worker
maps its verdict and never reads a model's label:

- `APPROVED_FOR_MERGE` or `APPROVED_WITH_OPEN_QUESTIONS`: no items.
- `MAX_ROUNDS_EXCEEDED` with reviewer blockers in the last round: each goes as
  a blocker, its claim and quote verbatim, its file the diff path the quote is
  found in, and its quote as its own cause (ADR-0019): the evidence check
  already placed it in the changed lines. The record keeps a blocker as text
  (`claim: ...; file: ...; quote: ...`), so the worker reads the three fields
  back; a blocker with any other field, or whose quote is not found in the
  diff, sends nothing for the whole read.
- Any other verdict (an agent failure or timeout, blockers held by the engineer
  alone, addressed text, refused input): nothing is sent.

The note names the debate, its verdict and each changed file as `(part)`, since
the debate sees the diff, not whole files, so a tribunal read never counts as a
full read. When nothing is sent, or the debate or the send raises, the claim is
released with the reason and the read reopens. An answer the board sends back
for a retry is not sent again (no model is asked): the board finishes the read
when the lease ends, its rejected items unverified. A debate longer than the
claim's lease (60 minutes unless `worker_claim_minutes` names `tribunal*`) loses
its claim and its answer is refused. A diff over the input check never reaches
the tribunal.

Its answers are unmeasured samples, never scored as results until a measurement
is registered. Nothing it answers posts to GitHub or gates a merge.

## ADR-0056: pr-watch Posts Shadow Copies of Pull Request Reads for the Tribunal

Status: Accepted
Date: 2026-12-06
Supersedes: ADR-0055

The tribunal's reads of new Havne diffs are fresh samples only if they arrive
without a hand choosing them, and each copy must leave the pull request's
review, holds, action list and pool spend as they would be without it.

**The switch.** A project's `tribunal_shadow` in projects.json is true or false,
off by default, and stays off for Havne until a measurement of the tribunal's
reads is registered.

**The copy.** With the switch on, each time pr-submit (and so pr-watch) posts a
`large_diff_read` of a pull request head, it checks eligibility as the tribunal
worker does: the base can be indexed without a model and the diff, with that
index's pack, passes `debate.check_input`. An eligible read gets a copy with the
same commit and payload, held for `tribunal*` and posted as `shadow-pr-<n>`; of
a pair, side A's read is copied. A fresh read replacing a failed or withdrawn
one at the same head keeps the copy already posted and posts none. A copy is not
withdrawn when its pull request moves on; the tribunal worker reads copies one
per pass. pr-watch builds an index of each new read's base once per base commit.

**The record.** The pull request's record keeps a `tribunal_shadow` entry either
way: the copy's task id or none, whether the read was eligible, why (the
estimate against the limit, the input check's refusal, or the index error), and
the time. pr-watch's line names the copy, or why there is none.

**Never part of the review.** The copy is not the record's read, its pair or any
check, so the review neither waits for it nor takes its findings and its answer
is never posted to GitHub; it never sets a hold; the action list leaves it out
(`shadow-pr-<n>` names no pull request); the pool never claims it and a lapsed
claim on it never falls back to the pool, as only `pr-<n>` reads do; and its
spend counts toward no per pull request flag.

**Failures.** Any error while checking or posting the copy is logged, kept as
the entry's `error`, named on pr-watch's line, and never stops the real read.
The copies' answers stay unscored until a measurement is registered.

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

A hosted API with no CLI, such as Lumo's (OpenAI-compatible, a credit a
dollar), reports no cost, so the pool needs a command for it and a price table.

**The network boundary.** `scripts/openai_chat_cli.py` touches the network
through `requests` only, beside `eval_harness/raw_call.py`, `mcp_server/` and
`tasks/pr_github.py`; the pool only runs it. It posts stdin to `<base>/chat/completions` (`--base-url`, else `OPENAI_BASE_URL`)
with the key from the variable `--key-env` names, and prints the pool's shape:
`result`, `is_error`, `modelUsage` (`inputTokens` without cached ones,
`outputTokens`, `cacheReadInputTokens`). The key is never in an argument, a
printed line or a record.

**Fail closed.** A request error, a status other than 200, a body without token
counts or reply text, a missing key and an empty prompt exit nonzero: a failed
read. An empty reply with known usage still prints it, so the call is priced.

**Prices.** `"prices"` in the `pool` entry maps model id prefixes to `input`,
`output` and optional `cache_read` dollars per million tokens (default: the
input price) and must cover `strong_model` and `light_model`, or the entry is
an error. With a table a call costs its token counts at the longest matching
prefix, whatever the command reports; no counts is a failed call at the fixed
estimate (ADR-0032), and a failed call with counts costs those. So the ledger's
`cost_usd`, and with it `daily_usd`, `pr_daily_usd` and the sample cap
(ADR-0072), hold unchanged. A call that fails before the endpoint answers
counts the fixed estimate.
