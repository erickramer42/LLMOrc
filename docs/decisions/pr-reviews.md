# Pull Request Reviews

How pull request reads are ordered, flagged and withdrawn, how reviews are counted, what the reader's pack carries, the local tribunal as a board worker reading shadow copies, and the bounds on a pr-watch pass.

## ADR-0068: A Scorecard Computed from the Stored Records

Status: Accepted
Date: 2026-12-11

`python -m tasks pr-scorecard --project <name> [--since YYYY-MM-DD] [--json]
[--main-ref REF] [--escape-labels FILE]` prints one screen of production figures for a project's pull requests and reads only files and local git history: the task board's task records, the `pr_reviews` records and hand check records, `pr_skipped.jsonl`, the pool's cost ledger and the project clone's `git log`, `diff` and `blame`. It calls no model; its one network call is the fetch of the main ref below. `--since` is a local date; every event before that midnight is left out. A hand count in STATUS goes stale; the scorecard does not.

Each line ends with the source it came from, so a reader can recount it.

- **Posted reviews** are counted once by GitHub's review id across each
  record's `review` and `earlier` reviews, by event.
- **Blockers and concerns** are the items on posted reviews, one per pull
  request, file and quote. Each ends one way, by the same walk the open-items
check makes over a pull request's records oldest first: refuted by hand (a `refuted` row, its item taken from the row or from the finding in the read's result), dropped at a later head (a later read was handed the item, or read in full, and did not keep it: fixed, or not found again), or still open (it stands on the pull request's last posted review; the merge state is not stored). A refuted row whose item no record holds is counted apart.
- **Cost** is the pool ledger by read, by pull request (mean and median) and by model, over live rows: no route, the side route or merge review, the last two also split on their own line. Replay rows (route m60) and rows of a route the scorecard does not know get a separate line with their count and cost, the unknown route named. Reads by stdio clients and the tribunal are counted by the board and are not metered.
- **Waits** are minutes from the board first holding a head to the first claim
  of any read of it and to the first posted review of that head: median and
  p90, with the heads never claimed or never reviewed.
- **Lapsed or failed** are the board's task states, the reads withdrawn
  because the pull request moved on, and the heads replaced before a read.

- **Escape candidates** are the later fix commits on the main ref (default
  `origin/main`) for each pull request whose last posted review is an
  approval from a record the pool read, since `--since`. A pull request's
  commits are its squash commit (subject ending `(#N)`), or for a merge commit
  (`Merge pull request #N`) the merge and its second parent's side. A fix is a
  non-merge commit after the pull request whose subject has the Conventional
  `fix` type, and a candidate for each pull request that `git blame` at the
  fix's parent gives for a line the fix removed or changed (a pure addition
  blames nothing); a pull request is never a candidate of its own commits. The
  scorecard prints the candidate fix count, the pull requests holding one, and
  per pull request the fix shas. A candidate is not an escape: a fix can repair
  a later change, a refactor, or a bug the review could not have seen. An
  escaped count prints only from `--escape-labels FILE`, a JSON object
  `{"escaped": [{"pr": 231, "fix": "89b7782"}], "not_escaped": [...]}` (fix
  shas of at least 7 characters, labeled by hand). A label is a pair, because
  one broad fix can blame to several pull requests and escape for one of them
  only. The counts are per pair: the labeled escapes, the labeled not-escapes,
  the unlabeled candidates, and the pull requests with an escape. A pair in
  both lists, or the flat form of fix shas alone, is rejected with a message
  naming this shape. With no file, bugs that escaped review stay "not
  derivable". With no clone or ref, the line says so and the rest of the card
  prints.
- **The main ref is fetched first** when it is `origin/<branch>`
  (`git fetch origin <branch>`, which writes only that remote-tracking ref),
  because a clone's ref is as old as its last fetch and a stale window drops
  the newest fixes with no sign. Printing the ref's commit date instead leaves
  the owner to notice and run the fetch; the fetch needs no judgment. A failed
  fetch (offline, no credentials) does not stop the card: it prints on the
  stale ref with a line saying the ref was not refreshed. A local ref name is
  not fetched. The window starts at the oldest merge on the ref's first-parent
  line, not by commit time, which ties within a second.

Figures that print as "not derivable" with the reason, never an estimate:
blockers confirmed by hand (a confirmation lives only in the posted body, and a
hand check's blockers are free text), GitHub's push and open times (not
stored), the cost of stdio and tribunal reads, and bugs that escaped review
until a labels file gives their count.

No prompt, kind, board or judge version changes.

## ADR-0069: Computed Facts in the Reviewer's Pack, Off by Default

Status: Accepted
Date: 2026-12-11

The pack gains an optional `DIFF FACTS` section. Each line is one fact, computed by script, that names a site and a number or a condition: never a code body, because the pack section that quoted bodies (the twentieth measurement) raised false positives. The section follows MODIFIED FILES, ahead of the types, constants and call sites, so the budget cut reaches it last. Two extractors feed it, `pack_arith.py` and `pack_guards.py`, and `pack_facts.py` owns the flag, the base-file reader, the dedupe and the cap of 10 lines. No extractor calls a model, and any fact is a statement about the diff, so the reviewer still decides what it means.

**Arithmetic and bounds** (`pack_arith.py`), for C and C++ files:

- A cap checked before it scales, as a ternary, an `if`, or the reversed ternary: `x = (x < CAP) ? x * k : CAP`. The constants fold from the index, the base file and the diff (`#define`, `constexpr`, `const`, with `*`, `+`, `-`, `<<`). The line prints the sequence from the diff's start value for `x` and the first value above the cap. With no start value it prints the value `(CAP - 1)` reaches. A `min` or a later clamp of `x` to the cap, or a sequence that lands on the cap, prints nothing.
- A length field used as the length of a copy or construct (`memcpy`, `memmove`, `std::copy_n`, `QByteArray(ptr, len)`) into a fixed array of the same struct, where the field type's range exceeds the array size and no changed line of the function compares or clamps the field. The struct comes from the index's declarations.

**Check differ** (`pack_guards.py`), on each removed `if` or `else if` that fits one line:

- Removed: no line of the new side tests the variables, at least one of them still appears there, the condition calls nothing, and the base file does not test them on a line the diff keeps. A guard whose function header is removed too prints nothing.
- Sibling: the removed block returned an error constant, and the base file has an `if` on the same field with the same `return` within four lines, outside the removed lines. The line leads with the guard the base file keeps, naming its function and base line number, then the guard the diff removed.

Two kinds are cut: a guard demoted to an `else if` behind an added `if`, and a guard moved deeper inside an added conditional. In the forty-sixth measurement the two fired in every run they applied to and no run found its bug from them; a diff that only moves or demotes a guard gets no fact.

Only the sibling check and base-file constants read a base file. `LLMORCH_PACK_FACTS_REPO` names a git repository, and the reader runs `git cat-file blob` on the blob id of the diff's `index` line; with the variable unset, those two skip and the rest run.

**Wiring.** `LLMORCH_PACK_FACTS=1` turns the section on; the default is off, and the default pack, report and request bytes are unchanged. On, `PACK_FORMAT_VERSION` is `f6-diff-facts` (off: `f3-diff-authoritative`), `PROMPT_VERSION` and the record's `prompt_version` gain `+diff-facts2`, and the report counts the section as `facts`. The prompt text itself does not change. The extractors cannot fail a review: one that raises leaves its facts out, and a diff with no C or C++ file has none.

**Facts per fixture**, with no base file and then with Havne's file at the blob (they differ only for `profile_channels_c5cc6f7`):

| Fixture | Facts | Which |
|---|---|---|
| backoff_tristate_808ee49 | 1 / 1 | cap check: 100 to 3200, then 6400 > 5000 |
| loader_count_0b43261 | 0 / 0 | |
| scheduler_8305420 | 0 / 0 | |
| profile_channels_c5cc6f7 | 0 / 1 | kept `p->poll_pid != 0 && p->rx_id == 0` in `parse_query` at base line 545 |
| connect_thread_eacf1d0 | 0 / 0 | |
| coalescing_e0c4c31 | 1 / 1 | removed `m_currentFrameCount >= MaxFrames` |
| marshaling_7dbdcec | 1 / 1 | `frame->data_length` up to 255 into `data[64]` |
| init_noops_cf03331 (clean) | 0 / 0 | |
| ecu_support_7d297b4 (clean) | 0 / 0 | |
| bridge fixture (clean of these) | 0 / 0 | |

Three of the seven bug fixtures yield their target fact. The other four are outside the extractors' targets (`connect_thread_eacf1d0`, `loader_count_0b43261` and `scheduler_8305420`, whose facts are cut, and `coalescing_e0c4c31`, whose one fact is a removed gate that is not claimed as a target). The tests pin each target fact, the counts above without a base file, and the sibling fact when the Havne checkout is present. The forty-sixth measurement ran the earlier set (pack `f5-diff-facts`) and did not ship it; the forty-eighth runs this one, and this entry covers the build.

## ADR-0021: Pull Request Reads First

Status: Superseded by ADR-0050 in the claim order; the rest stands
Date: 2026-12-04

A worker that may claim both pull request reads and experiment reads took them by age, so a pull request's read waited behind a measurement's batches, the board cut a worker's list at its limit before any order, and the action list named every open task, so experiment reads held on purpose turned red and buried the pull requests' items.

- **A pull request read** is a task whose poster is `pr-<n>`: pr-watch's reads, re-reads and full reads, and the checks of blockers.
- **Claim order.** A list for a named worker (`list --claimable-by`, the MCP `list_tasks` for its caller, and the worker pool) puts pull request reads first, then the rest, each oldest first, and applies the limit after the order. A list with no worker stays newest first. The `list_tasks` description names the order, and the stdio worker's skill claims the first task listed.
- **The action list** keeps only pull request reads. A pull request read held for a worker stays on it, since its pull request waits on it. Other open tasks stay in the pass's waiting lines and the health file.

An experiment read waits while any pull request read is open for the same worker, and a stuck one no longer turns red; its owner reads the waiting lines. No task, row or answer changes shape.

## ADR-0045: A Per-PR Flag, Not a Cap

Status: Accepted
Date: 2026-12-06
Supersedes: ADR-0024

The pool claimed no read of a pull request whose pool spend for the local day had reached `pr_daily_usd`. The worker those reads were left to no longer takes pull request reads, so a pull request past the cap got no review until the next local day, and its author waited on a budget line, not a finding. This supersedes ADR-0024's per-PR day cap; the Thirty-Seventh Measurement (ADR-0002, "The Cap Is a Flag") records what it changes there.

- **A flag, not a block.** The pool claims a pull request's reads past `pr_daily_usd` as it claims any other. After each pass, a pull request whose pool spend for the local day, from the ledger, has reached `pr_daily_usd` is flagged once per local day: the pool log reads `pull request flag: #<n> passed $<line> today: $<x> in pool reads`, and the same text goes to the project's inbox (`notify.inbox_file`, as pr_notify sends). A failed send is logged with its reason and not tried again that day. The health file's `pr_flagged` holds the day and the pull requests flagged on it. Left out, `pr_daily_usd` flags nothing.
- The pool's day cap and light overflow stay as ADR-0006 and ADR-0023 set them, so a pull request past the line keeps getting reads the same day and its spend is bounded only by the pool's day cap. The project's session hears once a day per pull request that passes the line and decides what to do.

## ADR-0062: pr-watch Withdraws the Board Work of Merged and Closed Pull Requests

Status: Accepted
Date: 2026-12-11
Supersedes: ADR-0013

A pass looked only at open pull requests, so a pull request that merged or closed with a read, a full read, a check or a pair task still open or claimed kept that work on the board, and `pr-actions` listed the reads of a pull request that was gone. A read at an older head also stayed claimed after the head moved when its record already held a review, as a hand review leaves a split read with claimed parts unfinished. This supersedes ADR-0013's rule on what a pass withdraws.

- **Ended pull requests.** Each pass, for every open or claimed board task of the project posted as `pr-<n>` whose pull request is not in the open list, asks GitHub for that pull request. A merged or closed one has those tasks withdrawn with the reason `#<n> merged at <sha>` or `#<n> closed at <sha>` (the merge commit, or the head for a close; 12 characters), and the pass's line reads `#<n> merged at <sha> (withdrew <tasks>)`. A finished task, a withdrawn one and every record stay. A failed call for a pull request withdraws nothing of it and gives its line `#<n> error: <why>`; a failed listing gives one error line and the pass's other lines stay.
- **Reads of older heads.** A read at an older head is withdrawn when it is open or claimed, with or without a review in its record. The state check that skips finished tasks stays.
- **`pr-actions`** lists the pass's open pull requests and the open reads after the withdrawals, so a merged or closed pull request and its reads leave the list in the pass that withdraws them.

A merged or closed pull request holds nothing on the board after the next pass that reaches GitHub; each pass asks GitHub once for each ended pull request that still has open or claimed work, and for no other. A shadow copy (`pr-shadow-<n>`) is not touched.

## ADR-0055: The Local Tribunal as a Board Worker, in Shadow

Status: Superseded by ADR-0056 in pr-watch posting shadow copies; the rest stands
Date: 2026-12-06

Pull request reads have two hosted readers (the pool and Lumo). The local
tribunal (two Ollama models in a debate, judged by `adjudication.py`) fails
differently: other weights, another prompt, a debate and deterministic
guardrails before anything counts as a blocker. Diverse redundancy is how a
reliable result comes from unreliable parts. Its reads of new Havne diffs are
also fresh samples, never tuned on.

**The command.** `python -m tasks tribunal-worker --project NAME` runs one pass. It lists the
project's open `large_diff_read` tasks held for a worker pattern starting with `tribunal` (posted
with `--workers 'tribunal*'`), in the board's claim order. A read the tribunal's input check refuses
(`debate.check_input`: no code, or a round-1 request over `NUM_CTX - NUM_PREDICT` tokens) is left
unclaimed and listed with the reason. The first read that passes is claimed as `tribunal-<task id
suffix>` and answered; one read per pass, since the GPU runs one debate at a time. The command exits
1 when the claim was released or refused.

**The index is the read's base.** A profile's committed index is built at one old commit, so a later
diff's pack may describe other versions of the changed files. Before the input check the worker
builds an index of the read's base commit without a model (`--index --no-llm`) from a detached
worktree of the project's repository at the base, removed after, kept per commit under
`tribunal/indexes/<base>.json` and reused; the input check and the debate read it. A read whose base
cannot be indexed is left unclaimed with the reason and nothing is sent; no debate runs on the
committed index. A profile with no index has no pack.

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
`large_diff_read` of a pull request head, it posts a copy with the same commit and payload,
held for `tribunal*` and posted as `shadow-pr-<n>`; of a pair, side A's read is copied. The
tribunal worker checks eligibility as it takes a copy up (ADR-0106): the base can be indexed
without a model and the diff, with that index's pack, passes `debate.check_input`; a copy
that fails is withdrawn with the reason. A fresh read replacing a failed or withdrawn one at
the same head keeps the copy already posted and posts none. A copy is not withdrawn when its
pull request moves on; the worker reads copies one per pass and builds an index of each base
once per base commit.

**The record.** The pull request's record keeps a `tribunal_shadow` entry either
way: the copy's task id or none, `eligible` null (checked later), why (the check
deferred, or the error posting the copy), and the time. pr-watch's line names
the copy, or why there is none.

**Never part of the review.** The copy is not the record's read, its pair or any
check, so the review neither waits for it nor takes its findings and its answer
is never posted to GitHub; it never sets a hold; the action list leaves it out
(`shadow-pr-<n>` names no pull request); the pool never claims it and a lapsed
claim on it never falls back to the pool, as only `pr-<n>` reads do; and its
spend counts toward no per pull request flag.

**Shadow readers.** A project's `shadow_readers` in projects.json lists worker patterns, such as
`["tribunal*", "stdio*"]`, and replaces `tribunal_shadow`; naming both is a config error. Each head
the pool reads gets one copy per pattern, with the read's commit and payload, held for that pattern
and posted as `shadow-pr-<n>`. A tribunal pattern's copy is checked by the worker as above; any other
pattern's copy is posted as the read is. A copy posted for this list is withdrawn when its pull
request moves on to another head, and, while open or claimed, when pr-watch sees the pull request
merged or closed (the reason names that, as for the read's own board work, ADR-0013), unlike the
legacy switch's. The record's `shadow_copies` holds one entry per pattern: the pattern, the copy's
task id or none, why, the check time, and, for a posted copy, `posted_utc`, so a measurement can
hold a copy's answer to a window from its post (the Fiftieth Measurement's 24 hours). A fresh read
at the same head keeps each copy already posted and retries a pattern with none. Everything under
"Never part of the review" holds for each copy, and the pool's shadow-only mode counts a head as
copied by a tribunal pattern's copy only. With `tribunal_shadow` true, behavior is as above, byte
for byte, and the `tribunal_shadow` entry is the record's.

**Failures.** Any error while posting the copy is logged, kept as
the entry's `error`, named on pr-watch's line, and never stops the real read.
The copies' answers stay unscored until a measurement is registered.

## ADR-0101: Pull Request Labels Ask pr-watch for a Read or a Hold

Status: Accepted
Date: 2026-12-15

An agent on a pull request can ask for a re-read or a hold without a session at this end: it sets a label, and pr-watch acts on its next pass, so no one has to relay a message. A label proves no identity, since the agents post under one shared account, so no label approves anything.

- **Names.** A project's `pr_labels` in projects.json maps any of `reread`, `reread_full`, `hold` and `release` to a label name; each name is its own and none is `safety` or `abi`. Left out, no label is read.
- **Acts.** `reread` posts a read of the open head at once, bypassing the settle wait (ADR-0024), by the plan's rule: a delta where one is due, and a delta from the head the pull request's last posted review approved when the open head descends from it, a merge from the base counted as its resolution hunks (the approved head merged with the head's merge base with the base branch is where the delta starts; ADR-0095), so a merge of main no longer makes it a full read, unless the change since the approval passes the plan's size line (`FULL_LINES`, half the pull request's lines), where the plan decides. `reread_full` and the `safety` and `abi` labels force a full read. A head with no record gets a read; a head whose read failed, was withdrawn or is unanswered gets a fresh one under `FRESH_READS` (ADR-0013); every other case is refused. `hold` sets a hold with the reason `label <name>`, `release` clears only a hold a label set (a hold by hand stays, and the comment says so), `hold` last when both are set. Every cap, budget and check of a read still applies, and nothing approves on failure.
- **Refusals.** A read label on a held or draft pull request, a head not in the clone, a reviewed head, or a read still open or claimed is answered with the reason and taken off, with no read posted.
- **One answer.** The label's action runs first, then one comment (`pr-watch, label <name> at <head>: <what was done>`), then the label comes off. What was done is kept in `pr_labels.json` beside the board until the label is gone, so a pass cut short, or a comment or removal that failed, finishes without a second read or a second comment; a failure leaves the label for the next pass. A label put on again later is a new request.
- **Closed.** Each pass lists the closed and merged pull requests that still carry a configured label, comments once and takes it off.

The poll sees a label within a pass; the webhook does not route `labeled` events. No prompt, kind, board or judge version changes.

## ADR-0129: A Label Picks How Far pr-watch Drives a Pull Request

Status: Accepted
Date: 2026-12-16

pr-watch drives every pull request through its whole loop, which is more than a pull request someone else is shepherding needs. A project's `pr_modes` in projects.json maps `check`, `threads_only` and `drive` to label names, each its own and apart from `pr_labels`, `safety` and `abi`; unlike an action label (ADR-0101), a mode label stays on.

- **check.** The step computes what drive would do next (submit a read, post the event an answered read decides, answer new replies, or nothing), keeps it in `pr_checks.json` beside the board and says so; it posts nothing to GitHub, writes nothing to the board or the records, and answers no action label.
- **threads_only.** The step answers the author's replies to a standing COMMENT or REQUEST_CHANGES as drive does (ADR-0013) and does nothing else: no read of a head, no dismissal, no re-approval, no owner-approval or lane step. A read label is refused with that reason and taken off; hold and release labels work as before.
- **drive.** Today's loop, the default with no mode label.
- **Fail closed.** Two different mode labels, or a mode the code does not know, mean `check`. Label names match without regard to case. A mode runs a subset of drive's steps through drive's own code, so no mode makes an approval possible that drive would not, and no mode defaults to approve.

Labels on closed and merged pull requests are taken off as before (ADR-0101), whatever mode they carried. No prompt, kind, board or judge version changes.

## ADR-0106: A pr-watch Pass Builds No Index, Logs Each Step, and Is Ended When Silent

Status: Accepted
Date: 2026-12-15

A pass that built a base index for each new head's tribunal copy ran over 35 minutes under disk load, looked running to the health check and held every scheduled run and post behind it; a blocker waiting on a hand check sat unseen for over an hour and a half. So the pass does only bounded work, says where it is, and is ended when it goes quiet. No prompt, judge or index text changes: the debate reads the same index and diff.

- **No index in the pass.** pr-watch posts a tribunal pattern's copy unchecked, the entry's `eligible` null (ADR-0056). The tribunal worker checks each held read as it takes it up, building the base index then; a shadow copy that fails is withdrawn with the reason, and a read anyone else posted stays open, as before. The pool's shadow-only mode counts a copy from its post until that withdrawal.
- **Steps logged as they end; a silent pass ended.** The finished-task lines, then each pull request's line and each later step's lines go to the log as the step ends, each stamping `step_at` in the health file's running marker; the open reads, red items, notices and result follow at the end. A pass whose process lives with no step for `--silent-minutes` is silent, and the health check ends and reruns its scheduled task once (ADR-0013). A pass running past 15 minutes appends every thread's stack to `<project>.stacks.txt` beside the log, again each 15 minutes until it ends, so a hang names the call it waits in.
- **Git is bounded.** Each git call through a project has a 300 s timeout; past it the process is killed and the call is a `ProjectError`, so the step logs an error line instead of hanging.
- **Hand-check notice.** A pass that holds blockers for a hand check sends one line naming them to `notify.hand_check_inbox`, else `notify.inbox_file`, once per blocker and head (the noted store), from the first read's review or a full read's; a failed send, or one the stop-writes switch refuses (ADR-0103), is named in the pass's line and tried next pass.
