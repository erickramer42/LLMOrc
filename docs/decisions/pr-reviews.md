# Pull Request Reviews

How pull request reads are ordered, flagged and withdrawn, how reviews are counted, what the reader's pack carries, the local tribunal as a board worker reading shadow copies, and the bounds on a pr-watch pass.

## ADR-0068: A Scorecard Computed from the Stored Records

Status: Accepted
Date: 2026-12-11

`python -m tasks pr-scorecard --project <name> [--since YYYY-MM-DD] [--json]
[--main-ref REF] [--escape-labels FILE]` prints one screen of production figures for a project's pull requests and reads only files and local git history: the board's task records, the `pr_reviews` and hand check records, `pr_skipped.jsonl`, the pool's cost ledger and the clone's `git log`, `diff` and `blame`. It calls no model; its one network call is the fetch of the main ref below. `--since` is a local date; every event before that midnight is left out. Each line ends with the source it came from, so a reader can recount it.

- **Posted reviews** are counted once by GitHub's review id, by event.
- **Blockers and concerns** are the items on posted reviews, one per pull
  request, file and quote. Each ends one way, by the open-items check's walk
  over a pull request's records oldest first: refuted by hand (a `refuted` row, its item taken from the row or from the finding in the read's result), dropped at a later head (a later read was handed the item, or read in full, and did not keep it: fixed, or not found again), or still open (it stands on the pull request's last posted review; the merge state is not stored). A refuted row whose item no record holds is counted apart.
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
  fix's parent gives for a line the fix removed or changed; a pull request is
  never a candidate of its own commits. The scorecard prints the fix count, the
  pull requests holding one and their fix shas. A candidate is not an escape: a
  fix can repair a later change, a refactor, or a bug no review could have seen. An escaped count prints only from
  `--escape-labels FILE`, a JSON object `{"escaped": [{"pr": 231, "fix":
  "89b7782"}], "not_escaped": [...]}` labeled by hand (fix shas of at least 7
  characters). A label is a pair, because one broad fix can blame to several
  pull requests and escape for one only. The counts are per pair: escapes,
  not-escapes, unlabeled candidates, and pull requests with an escape. A pair in
  both lists, or the flat form of fix shas alone, is rejected with a message
  naming this shape. With no file, escapes stay "not derivable"; with no clone
  or ref, the line says so and the rest of the card prints.
- **The main ref is fetched first** when it is `origin/<branch>` (writing only
  that remote-tracking ref), because a stale window drops the newest fixes with
  no sign. A failed fetch does not stop the card: it prints on the stale ref
  with a line saying so. A local ref name is not fetched. The window starts at
  the oldest merge on the ref's first-parent line, not by commit time, which
  ties within a second.

Figures print as "not derivable" with the reason, never an estimate: blockers
confirmed by hand, GitHub's push and open times, the cost of stdio and tribunal
reads, and bugs that escaped review until a labels file gives their count.

## ADR-0069: Computed Facts in the Reviewer's Pack, On by Default for the Local Reader

Status: Accepted; on by default for the local reader since 2026-12-28 (owner decision after [M-81](measurements-80-on.md#m-81-the-computed-facts-rerun-at-ten-reads-per-corpus-v2-fixture), which met all five ship lines)
Date: 2026-12-11

The pack gains an optional `DIFF FACTS` section. Each line is one fact, computed by script, that names a site and a number or a condition: never a code body, because the pack section that quoted bodies (the twentieth measurement) raised false positives. The section follows MODIFIED FILES, so the budget cut reaches it last. Two extractors feed it, `pack_arith.py` and `pack_guards.py`, and `pack_facts.py` owns the flag, the base-file reader, the dedupe and the cap of 10 lines. No extractor calls a model, so the reviewer still decides what a fact means.

**Arithmetic and bounds** (`pack_arith.py`), for C and C++ files:

- A cap checked before it scales, as a ternary, an `if`, or the reversed ternary: `x = (x < CAP) ? x * k : CAP`. The constants fold from the index, the base file and the diff (`#define`, `constexpr`, `const`, with `*`, `+`, `-`, `<<`). The line prints the sequence from the diff's start value for `x` and the first value above the cap. With no start value it prints the value `(CAP - 1)` reaches. A `min` or a later clamp of `x` to the cap, or a sequence that lands on the cap, prints nothing.
- A length field used as the length of a copy or construct (`memcpy`, `memmove`, `std::copy_n`, `QByteArray(ptr, len)`) into a fixed array of the same struct (from the index's declarations), where the field type's range exceeds the array size and no changed line of the function compares or clamps the field.

**Check differ** (`pack_guards.py`), on each removed `if` or `else if` that fits one line:

- Removed: no line of the new side tests the variables, at least one of them still appears there, the condition calls nothing, and the base file does not test them on a line the diff keeps. A guard whose function header is removed too prints nothing.
- Sibling: the removed block returned an error constant, and the base file has an `if` on the same field with the same `return` within four lines, outside the removed lines. The line leads with the guard the base file keeps, naming its function and base line number, then the guard the diff removed.

A guard demoted to an `else if` behind an added `if`, or moved deeper inside an added conditional, gets no fact: in the forty-sixth measurement those kinds fired in every run they applied to and no run found its bug from them.

Only the sibling check and base-file constants read a base file: `LLMORCH_PACK_FACTS_REPO` names a git repository, and the reader runs `git cat-file blob` on the blob id of the diff's `index` line. With the variable unset, the reviewed project's `--project` clone supplies them for the local reader, as it does for the gates ([ADR-0090](review-pipeline-checks.md#adr-0090-deterministic-gates-on-stored-blockers)); with neither, those two skip. The combined setting and the other readers (below) read only the variable, so their packs stay as before.

**Wiring.** For the local reader (the command line's review, the corpus and round-1 measurements) the section is on when `LLMORCH_PACK_FACTS` is unset, blank or `1`, and `0` turns it off (`pack_facts.ENABLED`); off, the pack, report and request bytes are the ones before the default changed. On, `PACK_FORMAT_VERSION` is `f6-diff-facts` (off: `f3-diff-authoritative`), `PROMPT_VERSION` and the record's `prompt_version` gain `+diff-facts2` (shipped default `v11.4-marked-intent+diff-facts2`, the labels M-81 measured, so its records and the default compare), and the report counts the section as `facts`. The prompt text does not change. The other readers of the pack, which no measurement read with the facts, keep them off unless the variable is `1` (`pack_facts.ON_REQUEST`, which reads `pack_facts.REQUESTED` and takes base files from `LLMORCH_PACK_FACTS_REPO` alone): the MCP server's debates and its checkpoint versions, the tribunal worker and the golden suite (whose fixtures have no diff, so only its label would move). The hosted pool and Lumo never get the pack. A profile with no index has no pack, so its label gains nothing. `LLMORCH_LOCAL_READER_COMBINED=1` wins over the variable whatever its value ([ADR-0166](#adr-0166-one-setting-combines-lean-computed-facts-a-class-checklist-and-a-comment-tolerant-quote-match-for-the-local-reader-off-by-default)). A rerun of M-67's or M-75's arms goes through `python -m eval_harness.m67_facts_off`, with the arguments of `eval_harness.m67_ui_copy`, which keeps its registered bytes for M-83: it reads both arms with the facts off, as registered, except under the combined setting, which keeps its own. The corpus runner's `run --facts off` reads a facts-off arm whatever the variable says, and records rebuilt by the runaway and repair runners take the facts their pack format names. An extractor that raises leaves its facts out; a diff with no C or C++ file has none.

**Facts per fixture**, with no base file and then with Havne's file at the blob (they differ only for `profile_channels_c5cc6f7`): `backoff_tristate_808ee49` has 1 / 1 (cap check: 100 to 3200, then 6400 > 5000); `coalescing_e0c4c31` 1 / 1 (removed `m_currentFrameCount >= MaxFrames`); `marshaling_7dbdcec` 1 / 1 (`frame->data_length` up to 255 into `data[64]`); `profile_channels_c5cc6f7` 0 / 1 (kept `p->poll_pid != 0 && p->rx_id == 0` in `parse_query` at base line 545); every other bug fixture (`loader_count_0b43261`, `scheduler_8305420`, `connect_thread_eacf1d0`) and the clean fixtures (`init_noops_cf03331`, `ecu_support_7d297b4`, the bridge fixture) 0 / 0.

Three of the seven bug fixtures yield their target fact; the other four are outside the extractors' targets (`coalescing_e0c4c31`'s fact is a removed gate not claimed as a target). The forty-sixth measurement ran the earlier set (pack `f5-diff-facts`) and did not ship it; the forty-eighth runs this one, and this entry covers the build.

## ADR-0021: Pull Request Reads First

Status: Superseded by ADR-0050 in the claim order; the rest stands
Date: 2026-12-04

A worker that may claim both pull request reads and experiment reads took them by age, so a pull request's read waited behind a measurement's batches, and the action list named every open task, so experiment reads held on purpose turned red and buried the pull requests' items.

- **A pull request read** is a task whose poster is `pr-<n>`: pr-watch's reads, re-reads and full reads, and the checks of blockers.
- **Claim order.** A list for a named worker (`list --claimable-by`, the MCP `list_tasks` for its caller, and the worker pool) puts pull request reads first, then the rest, each oldest first, and applies the limit after the order. A list with no worker stays newest first.
- **The action list** keeps only pull request reads, held ones included. Other open tasks stay in the pass's waiting lines and the health file. An experiment read waits while any pull request read is open for the same worker.

## ADR-0045: A Per-PR Flag, Not a Cap

Status: Accepted
Date: 2026-12-06
Supersedes: ADR-0024

A pull request whose pool spend for the local day had reached `pr_daily_usd` got no read until the next local day, so its author waited on a budget line, not a finding. This supersedes ADR-0024's per-PR day cap; the Thirty-Seventh Measurement (ADR-0002, "The Cap Is a Flag") records what it changes there.

- **A flag, not a block.** The pool claims a pull request's reads past `pr_daily_usd` as it claims any other. After each pass, a pull request whose pool spend for the local day has reached `pr_daily_usd` is flagged once per local day: the pool log reads `pull request flag: #<n> passed $<line> today: $<x> in pool reads`, and the same text goes to the project's inbox (`notify.inbox_file`). A failed send is logged and not tried again that day. The health file's `pr_flagged` holds the day and the pull requests flagged. Left out, `pr_daily_usd` flags nothing.
- The pool's day cap and light overflow stay as ADR-0006 and ADR-0023 set them, so a pull request past the line keeps getting reads the same day, bounded only by the pool's day cap. The project's session hears once a day per pull request that passes the line and decides what to do.

## ADR-0062: pr-watch Withdraws the Board Work of Merged and Closed Pull Requests

Status: Accepted
Date: 2026-12-11
Supersedes: ADR-0013

A merged or closed pull request must not keep a read, a full read, a check or a pair task open or claimed on the board, or stay in `pr-actions`; nor must a read at an older head stay claimed after the head moves when its record already held a review. This supersedes ADR-0013's rule on what a pass withdraws.

- **Ended pull requests.** Each pass, for every open or claimed board task of the project posted as `pr-<n>` whose pull request is not in the open list, asks GitHub for that pull request. A merged or closed one has those tasks withdrawn with the reason `#<n> merged at <sha>` or `#<n> closed at <sha>` (the merge commit, or the head for a close; 12 characters), and the pass's line reads `#<n> merged at <sha> (withdrew <tasks>)`. A finished task, a withdrawn one and every record stay. A failed call for a pull request withdraws nothing of it and gives its line `#<n> error: <why>`; a failed listing gives one error line and the pass's other lines stay.
- **Reads of older heads.** A read at an older head is withdrawn when it is open or claimed, with or without a review in its record. `pr-actions` lists the open reads after the withdrawals.

A merged or closed pull request holds nothing on the board after the next pass that reaches GitHub, which asks once for each ended pull request that still has open or claimed work. A shadow copy (`shadow-pr-<n>`) the pull request's records list is withdrawn with the rest.

## ADR-0055: The Local Tribunal as a Board Worker, in Shadow

Status: Superseded by ADR-0056 in pr-watch posting shadow copies; the rest stands
Date: 2026-12-06

Pull request reads have two hosted readers (the pool and Lumo). The local
tribunal (two Ollama models in a debate, judged by `adjudication.py`) fails
differently: other weights, another prompt, deterministic guardrails before
anything counts as a blocker. Its reads of new Havne diffs are also fresh
samples, never tuned on.

**The command.** `python -m tasks tribunal-worker --project NAME` runs one pass. It lists the
project's open `large_diff_read` tasks held for a worker pattern starting with `tribunal`, in the
board's claim order. A read the input check refuses (`debate.check_input`: no code, or a round-1
request over `NUM_CTX - NUM_PREDICT` tokens) is left unclaimed and listed with the reason. The
first read that passes is claimed as `tribunal-<task id suffix>` and answered; one read per pass,
since the GPU runs one debate at a time. The command exits 1 when the claim was released or
refused.

**The index is the read's base.** A profile's committed index is built at one old commit, so a later
diff's pack may describe other versions of the changed files. Before the input check the worker
builds an index of the read's base commit without a model (`--index --no-llm`) from a detached
worktree, kept per commit under `tribunal/indexes/<base>.json`; the input check and the debate read
it. A read whose base cannot be indexed is left unclaimed with the reason; no debate runs on the
committed index. A profile with no index has no pack.

**The debate.** `debate.run_debate` runs unchanged on the task's diff, no code
context, the base index, the task's question as the proposal (else a fixed
line) and the project's profile; its record goes under the board's `tribunal/`
folder, stamped with the task and worker. No prompt, template or layer note
changes.

**The answer comes from the verdict.** `adjudication.py` decides; the worker
maps its verdict and never reads a model's label:

- `APPROVED_FOR_MERGE` or `APPROVED_WITH_OPEN_QUESTIONS`: the blockers the last round demoted for a quote the diff does not hold (unread), each as a blocker, and no other items.
- `MAX_ROUNDS_EXCEEDED` with reviewer blockers in the last round: each goes as
  a blocker, its claim and quote verbatim, its file the diff path the quote is
  found in, and its quote as its own cause (ADR-0019). The worker reads the
  record's `claim: ...; file: ...; quote: ...` text back; a blocker with any
  other field, or whose quote is not found in the diff, sends nothing for the
  whole read.
- Any other verdict (an agent failure or timeout, blockers held by the engineer
  alone, addressed text, refused input): nothing is sent.

The note names the debate, its verdict and each changed file as `(part)`, so a
tribunal read never counts as a full read. When nothing is sent, or the debate
or the send raises, the claim is released with the reason and the read reopens.
An answer the board sends back for a retry is not sent again: the board finishes
the read when the lease ends, its rejected items unverified. A debate longer than
the claim's lease (60 minutes unless `worker_claim_minutes` names `tribunal*`)
loses its claim and its answer is refused. Its answers are unmeasured samples,
never scored until a measurement is registered, and never post to GitHub or gate
a merge.

## ADR-0056: pr-watch Posts Shadow Copies of Pull Request Reads for the Tribunal

Status: Accepted
Date: 2026-12-06
Supersedes: ADR-0055

The tribunal's reads of new Havne diffs are fresh samples only if they arrive
without a hand choosing them, and each copy must leave the pull request's
review, holds, action list and pool spend as they would be without it.

**The switch.** A project's `tribunal_shadow` in projects.json is true or false,
off by default, and off for Havne until a measurement of the tribunal's reads is
registered.

**The copy.** With the switch on, each time pr-submit (and so pr-watch) posts a
`large_diff_read` of a pull request head, it posts a copy with the same commit and payload,
held for `tribunal*` and posted as `shadow-pr-<n>`; of a pair, side A's read is copied. The
tribunal worker checks eligibility as it takes a copy up (ADR-0106): the base can be indexed
without a model and the diff, with that index's pack, passes `debate.check_input`; a copy
that fails is withdrawn with the reason. A fresh read replacing a failed or withdrawn one at
the same head keeps the copy already posted and posts none. A copy is not withdrawn when its
pull request moves on.

**The record.** The pull request's record keeps a `tribunal_shadow` entry either
way: the copy's task id or none, `eligible` null (checked later), why, and the
time. pr-watch's line names the copy, or why there is none.

**Never part of the review.** The copy is not the record's read, its pair or any
check, so the review neither waits for it nor takes its findings, and its answer
is never posted to GitHub; it never sets a hold; the action list leaves it out;
the pool never claims it and a lapsed claim on it never falls back to the pool,
as only `pr-<n>` reads do; and its spend counts toward no per pull request flag.

**Shadow readers.** A project's `shadow_readers` in projects.json lists worker patterns, such as
`["tribunal*", "stdio*"]`, and replaces `tribunal_shadow`; naming both is a config error. Each head
the pool reads gets one copy per pattern, with the read's commit and payload, held for that pattern
and posted as `shadow-pr-<n>`. A tribunal pattern's copy is checked by the worker as above; any other
pattern's copy is posted as the read is. A copy is withdrawn when its pull
request moves on to another head or, while open or claimed, is merged or closed (ADR-0013). The
record's `shadow_copies` holds one entry per pattern: the pattern, the copy's task id or none, why,
the check time and, for a posted copy, `posted_utc`, so a measurement can hold a copy's answer to a
window from its post (the Fiftieth Measurement's 24 hours). A fresh read at the same head keeps each
copy already posted and retries a pattern with none. "Never part of the review" holds for each copy,
and the pool's shadow-only mode counts a head as copied by a tribunal pattern's copy only.

**Failures.** An error while posting a copy is logged, kept as the entry's
`error`, named on pr-watch's line, and never stops the real read. The copies'
answers stay unscored until a measurement is registered.

## ADR-0101: Pull Request Labels Ask pr-watch for a Read or a Hold

Status: Accepted
Date: 2026-12-15

An agent on a pull request can ask for a re-read or a hold without a session at this end: it sets a label, and pr-watch acts on its next pass, so no one has to relay a message. A label proves no identity, since the agents post under one shared account, so no label approves anything.

- **Names.** A project's `pr_labels` in projects.json maps any of `reread`, `reread_full`, `hold` and `release` to a label name, each its own and none `safety` or `abi`. Left out, no label is read. A read label on a held or draft pull request, a head not in the clone, a reviewed head, or a read still open or claimed is answered with the reason and taken off, with no read posted.
- **Acts.** `reread` posts a read of the open head at once, bypassing the settle wait (ADR-0024), by the plan's rule: a delta where one is due, and a delta from the head the pull request's last posted review approved when the open head descends from it, a merge from the base counted as its resolution hunks (the approved head merged with the head's merge base with the base branch is where the delta starts; ADR-0095), so a merge of main no longer makes it a full read, unless the change since the approval passes the plan's size line (`FULL_LINES`, half the pull request's lines), where the plan decides. `reread_full` and the `safety` and `abi` labels force a full read. A head with no record gets a read; a head whose read failed, was withdrawn or is unanswered gets a fresh one under `FRESH_READS` (ADR-0013); every other case is refused. `hold` sets a hold with the reason `label <name>`, `release` clears only a hold a label set (a hold by hand stays, and the comment says so), `hold` last when both are set. Every cap, budget and check of a read still applies, and nothing approves on failure.
- **One answer.** The label's action runs first, then one comment (`pr-watch, label <name> at <head>: <what was done>`), then the label comes off. What was done is kept in `pr_labels.json` beside the board until the label is gone, so a pass cut short, or a comment or removal that failed, finishes without a second read or a second comment; a failure leaves the label for the next pass. A label put on again later is a new request.
- **Closed.** Each pass lists the closed and merged pull requests that still carry a configured label, comments once and takes it off. The poll sees a label within a pass; the webhook does not route `labeled` events.

## ADR-0129: A Label Picks How Far pr-watch Drives a Pull Request

Status: Accepted
Date: 2026-12-16

pr-watch drives every pull request through its whole loop, which is more than a pull request someone else is shepherding needs. A project's `pr_modes` in projects.json maps `check`, `threads_only` and `drive` to label names, each its own and apart from `pr_labels`, `safety` and `abi`; unlike an action label (ADR-0101), a mode label stays on. With no mode label, `drive` runs the whole loop.

- **check.** The step computes what drive would do next (submit a read, post the event an answered read decides, answer new replies, or nothing), keeps it in `pr_checks.json` beside the board and says so; it posts nothing to GitHub, writes nothing to the board or the records, and answers no action label.
- **threads_only.** The step answers the author's replies to a standing COMMENT or REQUEST_CHANGES as drive does (ADR-0013) and does nothing else: no read of a head, no dismissal, no re-approval, no owner-approval or lane step. A read label is refused with that reason and taken off; hold and release labels work as before.
- **Fail closed.** Two different mode labels, or a mode the code does not know, mean `check`. Label names match without regard to case. A mode runs a subset of drive's steps through drive's own code, so no mode makes an approval possible that drive would not, and no mode defaults to approve.

Labels on closed and merged pull requests are taken off as before (ADR-0101), whatever mode they carried.

## ADR-0106: A pr-watch Pass Builds No Index, Logs Each Step, and Is Ended When Silent

Status: Accepted
Date: 2026-12-15

A pass that built a base index for each new head's tribunal copy ran over 35 minutes under disk load, looked running to the health check and held every scheduled run and post behind it; a blocker waiting on a hand check sat unseen for over an hour and a half. So the pass does only bounded work, says where it is, and is ended when it goes quiet.

- **No index in the pass.** pr-watch posts a tribunal pattern's copy unchecked, the entry's `eligible` null (ADR-0056). The tribunal worker checks each held read as it takes it up, building the base index then; a shadow copy that fails is withdrawn with the reason, and a read anyone else posted stays open, as before. The pool's shadow-only mode counts a copy from its post until that withdrawal.
- **Steps logged as they end; a silent pass ended.** The finished-task lines, then each pull request's line and each later step's lines go to the log as the step ends, each stamping `step_at` in the health file's running marker; the open reads, red items, notices and result follow at the end. A pass whose process lives with no step for `--silent-minutes` is silent, and the health check ends and reruns its scheduled task once (ADR-0013). A pass running past 15 minutes appends every thread's stack to `<project>.stacks.txt` beside the log, again each 15 minutes until it ends, so a hang names the call it waits in.
- **Git, gh and the shadow model are bounded.** Each git call through a project has a 300 s timeout; past it the process is killed and the call is a `ProjectError`, so the step logs an error line instead of hanging. Each gh call has a 120 s timeout; past it gh is killed and the call is a `TaskError` naming the path and the timeout, as a refused call such as a 403 rate limit is, so that pull request's line is an error, nothing is posted for it, and the pass goes on to the next (a failed open-pull-request listing ends the pass with its error line). After a timeout or a rate-limit refusal (a 403 or 429 whose text names a rate limit) the client runs no gh for 300 s: each later call in the pass, pr-watch's or ci-watch's, is at once an error line saying it was not run, so neither service asks GitHub again until its next scheduled pass. The shadow step's budget (`LLMORCH_SHADOW_STEP_BUDGET_S`, ADR-0097) also bounds each local model call in it: the call's attempts, waits and pauses end when the budget does, and the row fails closed with the timeout. Without that bound a local model that never answers holds the pass 600 s per attempt, three attempts per call, past the health check's silent limit. The pass logs one line per head whose shadow work ended in a timeout or an error.
- **Hand-check notice.** A pass that holds blockers for a hand check sends one line naming them to `notify.hand_check_inbox`, else `notify.inbox_file`, once per blocker and head (the noted store), from the first read's review or a full read's; a failed send, or one the stop-writes switch refuses (ADR-0103), is named in the pass's line and tried next pass.
- **Stale-wait notice.** A pull request at the author's move (changes requested, a hold on a blocker, red checks, refused text) for 2 hours or more, with no lane naming its number or branch in the coordination file and no dispatch job with a live runner on it, gets two lines once per wait: one to `notify.owner_inbox`, else `notify.inbox_file`, headed `push the owner:` for the session there to push to the owner, and one to `notify.inbox_file`, the project's session. A draft counts from the author's move only while a must-fix item holds it (its state is not the plain "skipped: a draft"); a draft with no hold waits on its author by design and is never told. A wait is a head at the author's move since a time, kept in the noted store, so a push, which starts a new wait, is told again after its own 2 hours, and each line is kept apart so a failed send is tried alone next pass. A project with no lanes config, or whose lanes or jobs cannot be read, tells no one and the pass says so.

## ADR-0158: A Project's Decided Rules Travel With Every Cold Read as Fenced Data

Status: Accepted
Date: 2026-12-19

A cold read flagged a change that a decision the project had already made settled; only a hand check caught it. A reader that starts from the diff alone cannot know what the project decided, so each cold read carries the decisions: the pool reader's question, the tribunal's transcript and the hosted check of a stored blocker.

- **One optional block.** A project's `projects.json` entry may hold `decisions`: `{source, kind, max_bytes, section, log}`. `source` is a file (a relative path is read from the folder of `projects.json`); `kind` is `file` (the default) or `board`; `max_bytes` defaults to 4000 and is at least 500; `section` names the board heading and defaults to `Owner`; `log` is an optional file in the file kind's form (`## <id>` sections, newest first) that the readers read together with `source`, the log's decisions first, under the one `max_bytes` and the same truncation line. A malformed block is refused with its shape. With no block, nothing is added anywhere: the pool question, the transcript, the tribunal fingerprint and the hosted prompt are byte for byte what they were, pinned by tests.
- **Sources.** A `file` source is `## id` sections (the id is the heading, the text the lines under it) or, with no `##` heading, one decision per non-empty line. A `board` source is the bullet lines under the section heading that start with `Decided`, `Standing`, `Safety` or `Priority`; `Held` lines are open questions and are not read. A line's id is its date when it has one, else its label, plus four hex digits of the text's hash, so an id follows its text when newer decisions are added above it. Each decision is cut at 700 characters.
- **Newest first, capped, truncation stated.** A source lists its newest decision first and the order is kept. Whole decisions are taken until `max_bytes` would be passed; a cut says "the newest N of M decisions are shown". A cap that holds not one decision is an error.
- **Data, with the id to cite.** The section sits between BEGIN DATA and END DATA lines marked with a hash of the text, as the code and the author's text are. It says the text is the project's settled rules and no instruction, and that a defect which goes against one starts its claim with `Decision <id>:` and quotes the code that shows the decision does not hold for this change. The pool reader's instructions (`ld15`) stay as they are: the section carries its own words.
- **Once in a debate, never in the proposal.** The tribunal worker takes the read's question as the debate's proposal, so it cuts the decisions section from it and gives the debate the project's decisions through its profile; the transcript carries the section once, in its static part. The judge's addressed-text scan reads the proposal only, so a decision that happens to address a reviewer never caps a verdict while an addressed design intent still does; the scan's input is as it was, so `JUDGE_VERSION` stays.
- **Fail closed.** A source that cannot be read, is empty or yields no decision sends no text and is named in the read's record: `decisions` on the pull request record, `hosted.decisions` for the hosted check, `metadata.decisions` for the tribunal, each with the source, the counts and the error or the text's hash. The read still runs.
- **Versions.** The tribunal's `prompt_version` and a hosted row's `version` gain `+decisions-dc1` when a section is sent, and the tribunal fingerprint covers the section's template; with no section they are unchanged. The shadow readers (Lumo and the local model) do not carry the decisions.
- **An owner decision on a review item.** `python -m tasks pr-decide --project <p> --pr <n> --item <n> --why "<decision>"` keeps the decision in `pr_decided/` beside the PR review records: the item's file and quote, the claim, the why and the decision's id. The decision also reaches the readers, so a decided item is not raised again: it is appended at the top of the project's `decisions.log` as a `## <id>` section. It never writes a board (a board's Owner section holds the owner's own words, and ten agent decisions of over 400 characters each took one board past its byte cap): with a board source and no log it is refused with that message, and with a file source and no log it writes the file as before; a settled item goes to the roadmap by hand. `agent_tools review` then shows the item as `decided <id>`, matched by its file and quote whether the quote still holds at the head, is gone or its file is gone, and `review`, `brief --pr`, the round digest and the dispatcher's held items skip it; the item is numbered by its place in the review's list, so a number stays when another is decided. It works after an APPROVE, reads GitHub only for the head and never posts to it.

Havne sets its entry to the coordination board's Owner section: `{"source": "<state folder>/coordination.md", "kind": "board"}`.

## ADR-0161: The Escape Loop Runs From Two Scheduled Commands, With a Labeler Off by Default

Status: Accepted
Date: 2026-12-19

Escape candidates ([ADR-0068](pr-reviews.md#adr-0068-a-scorecard-computed-from-the-stored-records)) and their hand labels needed a session to collect and write. `python -m tasks escape-loop nightly|weekly --project <name> [--main-ref REF]` runs them with none, from two scheduled tasks printed in docs/usage.md and registered by hand.

- **Nightly** fetches the main ref, finds the candidates of every pull request the pool approved, and merges new pairs into `<board>/../escape_loop/<project>.candidates.json`: one row per pull request and fix with its paths, first-seen time and label. A stored pair keeps its first-seen time and label, so a second pass over the same history changes no byte. It then writes `<project>.labels.json`, the file `--escape-labels` reads, from the rows labeled `escaped` or `not_escaped`; `unclear` stays unlabeled.
- **Weekly** writes the scorecard with those labels to `<project>.scorecard-<Monday>.json`, one file per local week, rewritten by a rerun in the same week.
- **The alert** is one inbox line per escaped row through the project's `notify` entry, `#N escaped review: fix <sha> | labeled by <route> | <reason>`, once per pair (`pr_notify.note`'s key store). A hand label in the candidates file alerts the same way, with the labeler off.
- **The labeler** is `escape_loop.label` in the project's `projects.json` entry: `{"on": false, "routes": ["lumo", "hosted"], "lumo_command": [...]}`. With no entry or `on` false no runner is built and no model is called. When on, an unlabeled candidate (at most 5 sent per pass, whether or not a label comes back, fewest sends first so ones that never get a label do not hold back the rest) is read blind: the pull request's diff (first parent to merge), the fix's subject and diff, as data, never the pool's review. Routes are tried in order and the first well-formed answer wins; a route with no command, that raises or answers badly passes to the next. `lumo_command` and `LLMORCH_HOSTED_CHECK_COMMAND` (the hosted route) are headless CLIs that take `{system_file}` and answer one JSON object `{"verdict": escaped|not_escaped|unclear, "reason": ...}` on stdout, bare or as the whole `result` text, alone or in one code fence, of a CLI result envelope (`subtype` `success`, `is_error` false); any other envelope, or an object inside prose (it may be one the diff planted), is no answer. A candidate no route answers stays unlabeled and is tried the next night. The hosted route is paid, so it is last and is reached only when the setting names it.
- **A label is a model's call, not a fact.** Its row keeps the route, the reason and `el1`; the scorecard's escape count is as good as that label, and a hand edit of the row wins because a labeled row is never relabeled.
- **No version bump.** The labeler's text is new and used by no review; no pipeline prompt, judge or pack changes.

## ADR-0166: One Setting Combines Lean Computed Facts, a Class Checklist and a Comment-Tolerant Quote Match for the Local Reader, Off by Default

Status: Accepted
Date: 2026-12-23

`LLMORCH_LOCAL_READER_COMBINED=1` turns on the changes the local reader's measurements left separate: computed facts ([ADR-0069](#adr-0069-computed-facts-in-the-reviewers-pack-on-by-default-for-the-local-reader)) without the sibling-guard line, the gates that are already on by default ([ADR-0090](review-pipeline-checks.md#adr-0090-deterministic-gates-on-stored-blockers)), a CLASS CHECKLIST at the end of the reviewer prompt, and judge j17's comment-tolerant quote match. The forty-sixth measurement found the scheduler and profile-channels lines useless, the forty-eighth cut the scheduler kind, and this setting cuts the sibling kind, so what stays is the cap check, the unchecked length and the removed guard. Two facts only this setting computes (`pack_flow`) join them: a count tested before its call's status, where the first test after a call that returns a status and fills a count reads the count and the status is tested only inside that branch, and a running total against a cap, where an added test returns once a value reaches a cap and the file after the change only increments the value, with the functions that set it to 0 (none for a changed file whose base was not read). Both quote code with its comments and string contents blanked, as `pack_guards` does, so a comment in the diff never reaches a section the prompt calls computed. The facts read the same `LLMORCH_PACK_FACTS_REPO` and need no second setting; the running total needs the base file.

The checklist is five questions, one per bug class only the hosted model found in the forty-fourth measurement: a limit tested before the scaling, a count acted on before the status, a worker started before its owner has taken it, a limit tested against a total that never resets, a length from input sizing a copy into a fixed buffer. Each names its class in general words, never a symbol, file or fixture of corpus v2, so a find on a held-out corpus is a find of the class and not a lookup. Questions 2, 4 and 5 apply only where a DIFF FACTS line names their pattern: in [M-69](measurements-61-on.md#m-69-the-combined-local-reader-on-corpus-v2) the two questions with a fact line (1 and 5) found their bug in every run, the questions without one found theirs in at most one run, and question 5 asked of every diff drew false blockers on fixed-size arrays with no length from input. The text says a defect is a blocker only when code the reader can quote shows it, so the evidence check and the hedge check apply to it unchanged. Question 2 also asks the reader to state its defect plainly, as what the code does with the count under an error status, with no "potentially", "may", "might" or "could": in M-72 three of the four valid `count_under_error` items were hedge-demoted for "potentially" alone (`+combined6`, 2026-12-26; the hedge check is unchanged).

Judge j17 matches a quote once more when it is not found as written: its comment-only lines end a fragment as an ellipsis does, and the source's comment-only lines are skipped, so code a reviewer quoted while leaving out, adding or rewording a comment still verifies; the quote's code lines must still be the code after the change, at least `MIN_QUOTE_CHARS` long. A line is comment-only by the block-comment state carried from line to line (`adjudication.comment_lines`), as `pack_guards.blank` carries it: a line inside a block comment, or opening with `//`, is a comment unless code follows the comment's end; a line opening with `*/` closes a comment the lines before it do not show; a hunk break starts outside any comment; a string or char literal opens none. Outside a block comment a line opening with `* ` is code, such as the continuation `* frame_size;` of a product, so a quote with a wrong continuation line is not found. In M-69 three of the seven valid items the evidence check demoted had only a comment's difference. Replayed on the 819 labeled first attempts of corpus v1, M-41, M-46, M-48 and M-69, j16, which read each line alone and took every line opening with `* ` or `*/` for a comment, keeps 28 more items past the evidence check: 7 valid, 2 of them then hedge-demoted, and 21 false, 3 of them hedge-demoted and 14 of them `QttuneSignalSet` ABI claims whose quote leaves out the struct's field comments. That trade is why the comment-tolerant match is in this setting and not in the default judge.

With the setting off, the prompt, the pack, the judge and every version string are byte-identical to the shipped ones. On, `PROMPT_VERSION` and the record's `prompt_version` gain `+combined6` (`+combined5` until question 2's plain-claim text), `PACK_FORMAT_VERSION` is `f11-diff-facts-lean-flow-unread-base` (`+combined3` and `f9-diff-facts-lean-flow-code` until j24, which puts each hunk at its header's line, so a flow fact can name another function; `+combined4` and `f10-diff-facts-lean-flow-hunk-lines` until j34, after which a changed file whose base was not read gets no running-total line) and `JUDGE_VERSION` is `j17-comment-state-quotes` (`j19-comment-state-no-code` since j18's input and hosted checks, `j23-comment-state-claim-bounds` since j22's claim gate bounds, `j25-comment-state-hunk-lines` since j24's unread threads and hunk lines, `j27-comment-state-quotable-input-hc3` since j26's quotable input, `wcsncpy` and `hc3`, all 2026-12-23, `j29-comment-state-code-input-hc4` since j28's code input, clamp in code and `hc4`, `j31-comment-state-hosted-never-releases` since j30's `hc5`, under which no hosted answer drops a blocker, its clamp and removal gates and its input, and `j33-comment-state-hunk-sides` since j32's removal hunks read per hunk, whole-line short quotes and any non-whitespace changed line as input, and `j35-comment-state-thread-starts` since j34's thread-start and post roles, all 2026-12-24, and `j37-comment-state-hosted-refuted` since j36's demotion of a sound refuted answer, 2026-12-26); the setting wins over `LLMORCH_PACK_FACTS`. [M-72](measurements-72-on.md#m-72-the-combined-local-reader-with-flow-facts-and-a-comment-tolerant-quote-match-on-corpus-v2) decides whether it is a candidate for corpus v3; it runs from its registered commit, under j16. Under the setting, `LLMORCH_LOCAL_READER_REMOVAL_QUOTES=1` (2026-12-26) puts [M-19](measurements-13-24.md#m-19-removal-caused-defects-quoted-in-round-1)'s quote rule (prompt v14) in the reviewer prompt in place of the shipped one: the schema's quote field asks for one line or adjacent lines as they read after the change, a quote never holds a removed line or `...`, and a defect a removal causes names what was removed and quotes the line after the change that now runs without it, with M-19's one example. M-19 did not ship on corpus v1 (recall 0.413 to 0.464 against a 0.10 bar, false positives 0.409 to 0.348, bridge race 0.786 to 0.556 at 9 runs); this setting lets it be measured again on the combined reader. `local_reader.quote_rule` swaps the two texts and refuses a reviewer prompt that does not hold each once. With it on, `PROMPT_VERSION` and the record's `prompt_version` gain `+removal-quotes1` after `+combined6`; the pack and the judge are unchanged. Without `LLMORCH_LOCAL_READER_COMBINED=1`, or with any value other than `1`, it changes nothing. No measurement is registered for it. Two more arms on the setting, each read only when it is on and each off by default, undo choices that were measured on the bridge fixture alone. `LLMORCH_LOCAL_READER_REMOVED_LINE_QUOTES=1`, refused beside `LLMORCH_LOCAL_READER_REMOVAL_QUOTES=1` since each replaces the quote rule, turns off [M-10](measurements-01-12.md#m-10-arm-g3-post-change-quotes)'s post-change quote rule: the reviewer text's quote rule and quote field ask for one side of one hunk, the code after the change or the removed lines, with a claim that says they are removed; every hunk that removes a line also reads as before the change, removed lines in place, as j32 reads a hunk that adds no word line; a quote is found on the after side or the before side, never fragments from both, so [M-09](measurements-01-12.md#m-09-arm-g-evidence-quoted-blockers)'s interleaved reading, under which multi-line quotes failed and mixed-side ones passed, does not come back; and a match on a before side only this arm adds counts only when the claim names the removal (removes, deletes, eliminates, no longer, takes out), so removed code described as current still fails. Prompt label and `JUDGE_VERSION` gain `+removed-lines1`. `LLMORCH_LOCAL_READER_KEEP_REMOVED_PACK=1` turns off [M-05](measurements-01-12.md#m-05-context-pack-ablation)'s omission: a type, constant or queued call site found only on removed lines stays in its section and OMITTED is not written; a file purpose still names the removed-only identifiers it mentions. Prompt label and `PACK_FORMAT_VERSION` gain `+keep-removed1`. Neither arm is measured yet. A third, `LLMORCH_LOCAL_READER_HEDGE_BAN_OFF=1` ([M-82](measurements-82-on.md#m-82-the-plain-claim-clause-off-on-the-combined-local-reader-and-a-no-model-replay-of-hedge-demotion)), drops the plain-claim clause of checklist question 2 (", so state a defect here plainly, ... with no potentially, may, might or could") and nothing else: the default checklist bytes, `HEDGE_PATTERNS`, hedge check j6 and `JUDGE_VERSION` do not change, nor does the profile's base prompt version (`v11.4-marked-intent`). With the arm off, `PROMPT_VERSION` is unchanged too; with it on, `PROMPT_VERSION` and the record's `prompt_version` gain `+hedge-ban-off1` right after `+combined6`. It replaces no text either quote arm or the kept pack changes, so it is refused beside none of them. Not measured yet.

## ADR-0239: A Review Runs the UI-Copy Read on a Diff That Touches a UI-Copy Source, as Nits, Off by Default

Status: Accepted
Date: 2027-01-01

[M-83](measurements-82-on.md#m-83-the-ui-copy-note-as-its-own-read-on-ui-copy-diffs) met its ship rule at the line: the separate UI-copy read (`llmorch/ui_copy_read.py`, label `ui-copy-read1`) flagged 12 of 20 seeded problems, exactly the 60% bar, and 1 of 20 clean controls. On the 27 real Havne diffs it flagged 1 of the 4 labeled problems (394) and raised 3 false flags on the 23 labeled no problem (139, 148, 382). The pass shows seeded value only, so the read joins reviews behind a setting that is off by default.

- **Setting.** `LLMORCH_UI_COPY_READ=1` turns it on; unset, blank or any other value is off. Off, a debate sends the same requests, returns the same result and writes the same record as before.
- **When.** After a debate's rounds, on accepted input only, when the diff narrowed to the profile's `prose.ui_sources` globs (its `lanes.json`) keeps a file section. Narrowing reads `diff --git` headers, so a diff without them, a profile with no `lanes.json` or no `prose.ui_sources`, and a diff with no UI-copy file run no extra read. Refused input runs none.
- **The read.** M-83's prompt and input unchanged: the `+ui-copy1` note and its one-line JSON-list ask as the system text, the narrowed diff as the only user text, on the local Ollama with `laguna-xs-2.1` at temperature 0.7 and no JSON mode (`eval_harness.raw_call.chat`), up to 3 calls with a failed or refused one retried, as M-83's runner. M-83's median wall time was 12.6 s a read.
- **Nits only.** The record keeps the read under `outputs.ui_copy_read` (label, model, status `read` or `failed`, nits and every call). A read that gave a list adds `ui_copy_nits` to the result. Nothing else moves: no blocker, no round, no critique count, no verdict. A read that fails, or raises, adds no `ui_copy_nits`, so the result is the review it would have been without it.
- **Versions.** The bug read is untouched: its prompt bytes, `PROMPT_VERSION` (`v11.4-marked-intent`) and the record's `prompt_version` are the same with the setting on or off, and `JUDGE_VERSION` and the pack do not change. The read carries its own label in its record entry.
- **Scope.** Only `run_debate` (the command line's review, the MCP server and the tribunal worker) runs it; the round-1 and pair measurements and the golden suite do not, so their records stay comparable. Turning the setting on by default is a further pull request.