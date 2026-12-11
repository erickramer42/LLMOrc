# Development History

The engineering log behind [STATUS.md](../STATUS.md): what changed, when,
and what each change measured. The measurements themselves, with the
predictions written before each run, are in
[ADR-0002](decisions/0002-adjudication-and-fp-remediation.md); this file
keeps the narrative that STATUS.md carried until 2026-10-26, when STATUS
was cut down to the current state. Entries are kept as written at the
time, so older ones name versions and file names that have since
changed.

## Timeline

### 2026-10-22

**In order:**
- record provenance and per-attempt telemetry;
- context window raised to 24576 and output capped at 12288;
- v6 diff-authoritative retrieval;
- backlog #18-#21 filed;
- convergence rule j2;
- the round-1 measurement mode and scorer;
- the v6 baseline;
- evidence-quoted blockers shipped as v9 / j4, after arms H, G and G3;
- CI confirmed green on Python 3.11 and 3.13 (`32e6209`);
- code review 2026-10-21 items closed out;
- the review's simplifications: one shared diff reader (judge j5) and
  `run_debate`'s round split into helpers, with no change to any request
  or record on the bridge fixture;
- the hedge check reads a reviewer blocker without its quoted code
  (judge j6); no recorded result changes;
- backlog #12 closed: a hedged blocker is never exempt;
- the transcript protocol measured (ADR-0002, eleventh measurement) and
  shipped in part as v10.1: the reviewed code is fenced as data, while
  the feedback stays v9's;
- `1dbe31b` pushed, CI green on 3.11 and 3.13; the docs, the backlog
  and the code review re-checked against it.

### 2026-10-23

**Code review 2026-10-23, findings 13-18; `6f020f2`:**
- judge j7: empty and oversized input refused before any model call,
  and diff lines outside any file header made evidence; no recorded
  result changes (ADR-0002, "Input Checks j7");
- the golden suite routed through a debate's round-1 reviewer path
  (backlog #14, first half; ADR-0002, "Golden Suite Routing");
- the index records each file's git blob id, and retrieval warns when
  the diff starts from another version (committed index rebuilt, zero
  model calls);
- the review's housekeeping items.

**Later (the unknown-layer note, the module split, shared harness code):**
- PROMPT_VERSION v10.2: input with no file path gets the unknown-layer
  note; inputs with a path are sent as before;
- repo_context.py split into indexer.py and retrieval.py, so a debate
  no longer loads the indexer;
- the measurement scripts share one runner and command line
  (`eval_harness/common.py`), the probe and the bake-off share one raw
  call (`eval_harness/raw_call.py`), and the golden suite and the
  bake-off share their fixtures (`review_fixtures.py`);
- fake-driven runs on the bridge fixture send byte-identical requests
  before and after.

**Evening:**
- the live golden suite at v10.2: 10/10, as predicted;
- backlog #11: the v11 CRITIQUES section approved, recorded as
  ADR-0002's twelfth measurement and measured: not worse than v9's
  feedback on any registered metric, so it shipped as PROMPT_VERSION
  v11.1, and debates now send the previous round's replies in their
  own section; the round-2 scorer counts each arm's runaways;
- backlog #17: the early runs re-triaged against the fixture's
  post-state. The "thread-safety false positives" were the real race,
  and the first triage's one true positive is in code the diff removes;
- backlog #13, all but the probe rerun: the core.h fixture committed,
  ADR-0001's timeout row explained;
- backlog #9: orchestrator.py's re-export shim retired;
- an offline replay of judge variants over 28 archived round-1 samples
  (ADR-0002, thirteenth measurement): two cheap judge fixes and 2-of-3
  voting are candidates for the corpus (#7).

**Night:**
- the real-diff corpus (#7) built and its baseline scored (fourteenth
  measurement): 57% of stored blockers valid, against 80-94% on the
  bridge fixture;
- judge variants replayed on it (fifteenth): voting and removed-line
  exceptions fail, claim-quote linkage passes once acronyms are not
  counted as identifiers;
- a fresh sample of 35 corpus runs, labeled before replay (sixteenth),
  confirms it, and judge j8 ships claim-quote linkage.

### 2026-10-24

- the repair pass (seventeenth measurement) registered, signed off with
  a round-1-only amendment, implemented and measured paired on archived
  replies: it recovered almost nothing because the request conflicted
  with the reviewer's role, so it did not ship.
- its successor's ceiling (eighteenth, Step 0) checked without a model:
  reachable by the judge's count, but only with a model that declines
  the false claims the judge would accept;
- the successor (v13, then v13.1) piloted live: the model declined its
  own valid claims as readily as its false ones, so the repair route is
  closed.

### 2026-10-25

- STATUS.md synced with `cdbb8df` (test count, suggested order, file
  map);
- the nineteenth measurement drafted in ADR-0002, reviewed and signed
  off (70 corpus runs, the example kept, the seventeenth's bars plus a
  secondary rule decided in advance), and implemented as PROMPT_VERSION
  v14-removal-quotes: a round-1 prompt change asking for the post-change
  line a removal leaves unprotected, never a removed line;
- v14 piloted and measured on 69 corpus and 9 bridge runs: not shipped.
  Corpus recall rose 0.05 against the 0.10 bar, and bridge race recall
  fell 0.23. The prompt is v11.1 again.

### 2026-10-26

- cross-hunk linkage closed by its ceiling, recorded in ADR-0002;
- the twentieth measurement drafted, signed off and implemented (field
  writers in the pack, v15); Step 0 recorded;
- the twentieth measured and not shipped: `poll_override` false
  positives rose (1.33 to 1.67 per review), and so did the bridge's
  (0.18 to 0.60). Rolled back to the v11.1 prompt version, pack f3 and
  the earlier indexes.
- the twenty-first measurement (backlog #8, per-file layer notes)
  drafted and signed off; a concurrent v11.1 bridge control sampled
  first (19 runs: 0.11 FPs per review, race 0.53, gate 0.42), which
  showed that v15's bridge rise came with its section; v16 implemented
  and piloted;
- the twenty-first measured and not shipped: conditions on the corpus
  held, but bridge false positives rose (0.11 to 0.33 per review, mostly
  objections to the removed UI feature), and invariant-elsewhere on
  `poll_override` was unchanged (1.11 to 1.05 per run);
- STATUS.md cut down to the current state; this file and
  [file-map.md](file-map.md) took the rest.
- backlog #19's runaway diagnostic: records keep the whole thinking of
  long attempts, and `eval_harness/runaway.py` measures its repetition.
  Of three runaways with whole thinking, one (a retry at 0.05) looped
  and two reopened their conclusion on new questions; long accepted
  replies repeat as much, so an abort on repetition was not built.
- the cost side of #19 checked offline: an early retry at a token budget
  cuts more valid findings than false ones for any real time saving;
  the repair runner's version handling
  fixed; 18 v11.1 `poll_override` runs labeled, putting that fixture's
  baseline at 27 runs (1.22 false positives per review under j8).
- the model bake-offs drafted and signed off: two local reviewer models
  against laguna on the corpus (twenty-second measurement), and
  `gpt-oss:20b` against gemma as the engineer (twenty-third, the
  engineer's first measurement); per-role model selection
  (`--reviewer-model`, `--engineer`, `--engineer-model`) and an engineer
  scoring view built; Stage 0 run: `nemotron-3.5-lightning:30b` dropped
  (every first attempt at the output cap), the other two passed.

### 2026-10-27

- the twenty-second's qwen prediction sharpened before Stage 1, after
  Stage 0's three empty bridge runs;
- Stage 1 of both bake-offs, 35 corpus runs per arm, labeled before
  scoring. `qwen3-coder:30b` failed condition 1 (mean recall 0.09
  against laguna's 0.42, with no false positives); `gpt-oss:20b` passed
  condition 1 as the engineer (recall in any item 0.74 against 0.51) and
  failed condition 2 (0.24 false blockers per review, bar 0.10). Both
  current models stay.
- 13 deterministic judge cases joined the golden suite
  (`docs/fixtures/judge_cases.json`): blockers copied verbatim from
  labeled records, valid and false for each outcome (kept, quote, link,
  hedge), including the classes the judge keeps wrongly today.
- the twenty-fourth measurement registered and started (`gpt-oss:20b`
  as the reviewer); the twenty-fifth registered and scored offline:
  `gpt-oss:20b` as the engineer, its blockers rejecting, cut round-1
  misses from 5 to 3 of 22 bug pairs at no added wrong reject, earning
  a confirmation sample; engineer blockers as concerns failed.
- corpus v2 built: forward diffs of the commits that introduced each
  known bug (`docs/fixtures/corpus_v2.json`); `corpus` and `replay
  --corpus` gained `--manifest`.
- the twenty-fourth scored: `gpt-oss:20b` as the reviewer failed
  condition 1 (mean recall 0.31 against laguna's 0.44, false positives
  0.73 times laguna's). laguna stays the reviewer.
- a full code review, and its first fixes: the review CLI's exit status
  follows the verdict (0 approved, 1 blockers at the round limit, 2
  usage error, 3 no decision) and `--golden` exits 1 on a failed test;
  `corpus score` counts labeled records only in its rates; records of
  either corpus resolve to their fixture (`runaway repro`, the judge
  cases); replay names the judge it reproduces with; lint and stale
  docstrings. No recorded number changed. Tests 220 to 226.

### 2026-10-28

- an MIT license.
- the closed repair experiment moved out of the debate: its templates,
  variants and calls now live in `eval_harness/repair.py`, the only
  code that ever ran them, and `debate.py` lost the always-off
  `REPAIR_PASS` switch, its round-1 hook and the fingerprint term behind
  it (about 280 lines). v13.1's request now reuses the debate's fenced
  code section under its own preamble. Every repair request, repair
  fingerprint and runner output is byte-identical, and debate
  fingerprints are unchanged. Tests 226 to 224: the two that switched the
  hook on went with it.

### 2026-11-19

- an MCP server over stdio, `mcp_server/` 0.1.0 on the pinned SDK
  `mcp==2.3.0` (ADR-0003). `review_diff` queues a review and returns its
  id at once, since a debate outlasts many clients' tool timeouts;
  `get_decision` waits with progress notifications; one review runs at a
  time. Records go to the git-ignored `mcp_records/`, stamped
  `metadata.interface`. The core gained optional `run_debate` arguments
  (record id, records directory, progress callback, interface) and
  `check_input`; debate requests and fingerprints are unchanged. CI
  splits into a core job on `requirements.txt` alone and a server job.
  Tests 225 to 233, plus 19 server tests in `tests_mcp/`. Not yet run
  against a live model.
- the MCP server over Streamable HTTP, 0.2.0 (ADR-0004): pre-shared
  bearer tokens with `read` and `review` scopes, stored as hashes and
  revocable without a restart; Host and Origin checks; loopback unless TLS
  or `--insecure-http`; one middleware on both transports for scopes,
  per-caller limits and an append-only JSONL audit log that keeps hashes
  of the reviewed text, never the text or a token. The spec's OAuth flow
  is described and not implemented. Server tests 19 to 36, run against a
  loopback `uvicorn`; TLS not tested.
- MCP Inspector 2.13.0 run against the server over stdio and HTTP: 18 of
  18 checks as designed, no model call (docs/mcp-clients.md). Lumo
  Desktop's MCP client read in its source (rmcp 3.5.1; static bearer
  headers, a 60 s call timeout, tools only, no server instructions), not
  yet run. Server 0.2.1: tool annotations, and the submit-then-poll rule
  and the verdict rule in the tool descriptions, for clients that read
  no server instructions. Server tests 36 to 37.
- Lumo Desktop 0.5.9 run against server 0.2.1 over stdio: 4 of 4
  prompts as designed, one tool call each, no model call
  (docs/mcp-clients.md). Its chat replies added guesses the server did
  not make, so the record stays the verdict.
- `verify_findings`, server 0.3.0 (ADR-0005): another reviewer's
  `{claim, file, quote}` findings judged by the debate's guardrails, at
  once and without a model, one outcome per finding and no verdict on
  the change. `adjudication.judge_finding` is shared with the judge
  cases; a test pins it to the stored split of every archived j8
  round-1 record. Needs the `review` scope, outside the GPU limits. Its
  tests found that a rate limit of 0 raised an internal error; it now
  refuses. Unmeasured on other reviewers' findings. Tests 233 to 239,
  server tests 37 to 46.
- The twenty-sixth measurement registered (ADR-0002): `verify_findings`
  on findings by a hand-written control, a hosted model and
  `gpt-oss:20b`, native and quoted, on corpus v2. Its runner
  (`eval_harness/outside.py`, `raw_call.chat`) and control are built,
  with arm N's conversion rule unit-tested before any sample. Tests 239
  to 249.

### 2026-11-26

- The task board, server 0.4.0 (ADR-0006): a session posts a
  `second_read` of another reviewer's findings at a work branch's commit
  (`python -m tasks`); a worker (Lumo over MCP: `list_tasks`,
  `claim_task`, `submit_result`) answers each finding with a quote, which
  `adjudication.judge_finding` checks against the file at that commit
  before the submitter sees it. One retry, then unverified. Projects are
  local configuration (`projects.json`). Not yet run with Lumo. Tests 249
  to 272, server tests 46 to 49.

### 2026-11-27

- The twenty-seventh measurement's first sample does not count (ADR-0002
  amendment): Lumo answered two test-gap findings `unclear` with no
  reason, and the task listed no test file. `second_read` `sr2`, server
  0.4.1 (ADR-0006 amendment): a submission lists more files, and an
  unclear item needs its reason. Tests 272 to 274.
- Backlog #22: the regression suite split into `tests/support.py` and
  six files by purpose (the 272 test ids unchanged), and
  `indexer.build_index` into its steps (the index unchanged).

### 2026-11-30

- A submission needs a checkout at its commit (board `b2`, ADR-0006
  amendment): Lumo's first claims of a real task failed because the
  work branch had moved on. Tests 274 to 275.
- `agent_tools` (ADR-0007): ctest and build log digests, a stale-binary
  check on a Ninja tree, a pre-check of a reviewer's quotes and named
  identifiers at a commit, and a mutant runner with a checked restore;
  no model. Tests 275 to 313.
- The twenty-seventh measurement met its rule (ADR-0002): a
  `second_read` through the board cost the submitting session about
  11,000 tokens against 79,093 for the cold read of the same Havne diff,
  with all three of Lumo's items passing the checks and agreed by the
  session. `large_diff_read` is next.
- Server 0.4.2 (ADR-0004 amendment): a refused HTTP request's audit line
  is written before its response starts; CI had read the log after a
  401 and found the line missing. Server tests 49 to 50.

### 2026-12-01

- `large_diff_read` `ld1` (board `b3`, server 0.4.3, ADR-0006
  amendment): the board writes a merge's diff into the task folder and
  lists its changed files; Lumo's findings are checked like a second
  read's items, a concern may hedge, and an answer with nothing found
  needs a note. Tests 313 to 326, server tests 50 to 51.
- The twenty-eighth measurement is registered (ADR-0002): Lumo's read of
  three large Havne merges against a hosted-model cold read of each, on
  the session's tokens, the share of Lumo's findings that are valid, and
  recall. Not run.
- `agent_tools` 0.2.0 (ADR-0007 amendment): `ctest` and `build` digest
  Python unittest runs, and the log reader strips the GitHub Actions
  prefixes of `gh run view --log` output whose step lines start with a
  byte order mark. Tests 326 to 333.
- Backlog #22 closed: `retrieval.build_context_pack` and
  `mcp_server.server.build_server` split into helpers, moves only. Every
  pack the committed fixtures produce (117, at four budgets) and every
  tool and resource the server lists are unchanged; a test pins the
  bridge fixture's pack to a committed record. Tests 333 to 334.
- `docs/layers.md`: the layers around the models, which are built, what
  each was measured to do, and what is next.

### 2026-12-03

- Judge j9 (ADR-0002, "Board Linkage j9"): the board's claim-quote
  linkage counts only the names a claim takes from the quoted file, and
  a capitals-only name the quoted hunk holds. Seven of the eight findings
  the board had refused for linkage alone now pass; debates are
  unchanged. Backlog #24 closed.
- Four refactors, none changing a record or a verdict:
  - the scorers' names and output in American spelling ("labeled");
  - library warnings go through module loggers, and `build_index` raises
    instead of exiting;
  - the debate's four entry points share one helper for setup, the
    input check and the record;
  - the judge's three diff walkers share one, `_quote_verified` is
    `quote_location`, and `eval_harness/replay.py` imports the judge's
    helpers instead of copying them.

  Checked against HEAD: every entry point's record and requests on fake
  replies, the walkers and quote checks on every fixture diff against
  1,077 archived blockers, and the replay and corpus scorer output on
  the committed records. Tests 334 to 336.
- Project profiles (ADR-0016, accepted): Havne's prompt texts, transcript
  header, layer map and layer notes move into `profiles/havne/` as data
  files, with every composed prompt, note, transcript and fingerprint
  pinned before the move and byte-identical after it (the bridge
  debate's fingerprint stays `8e76794ac4946aab`). `orchestrator
  --project` reviews with the profile `projects.json` names. A second
  profile, `profiles/toy/`, reviews a two-layer Python repository in
  `examples/toy/` without a repo index. Backlog #10 closed; the
  portability guide is now "add a profile". Tests 357.
- Claim lease, board b9 (ADR-0006): a claim with no answer within the
  project's `claim_minutes` (60 by default) reopens its task with its
  holds and pair, or finishes it on the answer already sent; a late
  answer is refused. `pr-submit --fresh`, and `pr-watch` on its own,
  read a head again when its read failed or was withdrawn, twice at most
  (ADR-0013). Server 0.12.0. Tests 362.
- A repo index per language (ADR-0016 amendment): a profile's `index`
  names `c` or `python` and its `index_file`; the Python harvest reads
  classes, enums, type aliases and constants with `ast`. The indexer
  reads the files git keeps and takes layers from the profile; Havne's
  index from a clean `e0c4c31` clone is unchanged. The toy gets a Python
  index (`toy-3`). `agent_tools` 0.3.0 (ADR-0007 amendment) digests
  pytest runs, and `tests` reads a test log without ctest. The MCP
  server's description and the command line's help no longer name a
  codebase. Tests 373.
- No approval while a pull request carries attribution (ADR-0013
  amendment): a project's `refuse_pr_text` stops `pr-review` and
  `pr-reapprove` from approving while the title, body or a commit message
  holds a refused string; `pr-watch` posts one COMMENT naming each line
  and approves from the same read once the text is gone. Tests 375.
- `agent_tools where` (ADR-0007 amendment, 0.4.0): a symbol's definitions,
  callers and tests with `file:line` at a commit, read from git objects
  through the index's new symbol pass (`index_symbols.py`) for C, C++, QML
  and Python, in one short answer. Tests 379.
- A local usage log for `agent_tools` (ADR-0007 amendment, 0.5.0): one
  JSON line per call with the subcommand, input and output bytes, exit
  status and duration, no arguments or text, in the ignored `logs/`;
  `agent_tools usage` counts it. Tests 385.
- The server reloads its board code, board b10 (ADR-0006): before each
  board tool call, the MCP server loads a fresh copy of the board's code
  when the disk's differs, and audits it; a claim records the code that
  made it, and an answer under other code is refused until the worker
  claims again. Server 0.13.0. Tests 387.
- Holds are visible, board b11 (ADR-0006): a task's view and list row
  show the worker patterns it is held for, and a list row a pair's side;
  `list --claimable-by` and `list_tasks`'s `claimable_by` list what a
  named worker may claim. Server 0.14.0.
- Finished tasks reach their poster, board b12 (ADR-0006): a finished
  task records when it finished; `list --finished-since` and `--poster`,
  and `list_tasks`'s `finished_since` and `poster`, list the tasks
  finished since a time; each pr-watch pass logs the tasks finished since
  the one before. Server 0.15.0. Tests 389.
- The thirty-second measurement registered (ADR-0002): Havne's context
  per call after two levers, with its baseline from
  `scripts/token_burn.py`, which counts an agent project's
  main-session calls, context per call and tool traffic between two
  times. Tests 393.
- Each pr-watch pass lists the reads waiting for a claim (ADR-0013
  amendment): a `waiting:` log line per open task of the project, and
  `last_pass.waiting_reads` in the health file with its pull request,
  head, side and the workers it is held for. Tests 394.
- The attribution check skips commit messages when no merge the
  repository allows carries them to the base branch: squash merges only,
  titled by the pull request with its body or no message (ADR-0013
  amendment); unreadable settings check them. Tests 395.
- The checks before an approval count only the newest check run of each
  workflow and name, so a rerun that passed supersedes an older failure,
  and read every page of check runs (ADR-0013 amendment). Tests 397.
- Concurrent agent calls (ADR-0017): a semaphore caps the model requests
  a process has in flight (`LLMORCH_MAX_INFLIGHT_CALLS`, default 1); above
  one, a round's reviewer and engineer calls run at once with the same
  requests. An optional budget bounds a whole call
  (`LLMORCH_CALL_TIMEOUT_S`), and request failures back off with jitter.
  At the default, every request is the same as before. Tests 403.
- pr-watch checks the refused text again after an APPROVE: a match posts
  one REQUEST_CHANGES, and the approval is posted again from the same read
  once the text is gone. `refuse_pr_headings` refuses strings in the body's
  Markdown headings alone (ADR-0013 amendment). Tests 405.
- The review queue runs a finished job's metrics before the job shows as
  finished, so a caller that saw it finish also sees it counted. MCP
  tests 75.
- A headless worker pool (ADR-0006 amendment, board b13): `worker-pool`
  claims pull request reads, unpaired or side A, as `havne-sub-pool-*`
  and answers each with the model command in the project's `pool` entry,
  no tools, the strong model for `core/`, `safety` or `abi` and the light
  one otherwise; the model is kept with the attempt. The 31st's side A
  may come from the pool (ADR-0002 amendment). Tests 411.
- The thirty-first measurement ends early at 10 pairs (ADR-0002
  amendment): Lumo's 3 blockers cannot reach rule R1's 60% lower bound,
  so core and safety stay with Havne's sessions; no more pairs are
  posted. Concurrent agent calls are not measured on one 12 GB GPU
  (ADR-0017 amendment); the default stays one call at a time.
- The checks before an approval count only the check runs of each
  workflow's newest run, so a run canceled by concurrency, its matrix
  names never expanded, no longer holds a green head, and a newer canceled
  run holds an older green one; a newest run that is unfinished or did not
  pass, with no check run showing it, holds the approval (ADR-0013
  amendment). Tests 419.
- pr-watch sends the author's agent session each pull request newly at
  the author's move, once, over the session's local messaging pipe named
  by `notify.inbox_file`; `pr-notify-inbox` saves the socket from a
  session start hook (ADR-0013 amendment). Tests 423.
- `large_diff_read` `ld3` (board b14): the note marks each changed file
  `(full)` or `(part)`, and a `safety` or `abi` pull request is approved
  only when every changed file was read in full, else a COMMENT naming
  the files read in part (ADR-0006 and ADR-0013 amendments). Tests 424.
- `pr-review --refuted N=HOW` records a concern shown wrong by hand at the
  head: it lifts a `safety` or `abi` hold, the full-read rule still
  applies, and the review names each refuted concern with how it was
  checked (ADR-0013 amendment). Tests 427.
- Review rules r2 end review churn on safety pull requests: delta re-reads
  judge the findings that stood and file new ones outside the fix as
  follow-up rows, every third read is full; a concern quoting comments or
  prose, or in a docs, changelog or test file, and every unverified item,
  is a follow-up row that does not hold the review; the pool checks its
  own quotes before sending (`ld4`, board b15, pool prompt `wp2`;
  ADR-0013 and ADR-0006 amendments; the Thirty-Third Measurement
  registered in ADR-0002). Tests 430.
- A reply from the pull request's author gets one re-read of the concerns
  that hold the review, at most two per head, the replies fenced as data;
  a concern drops only on a checked `refuted` item, and each drop is
  logged for the Thirty-Fourth Measurement's hand check (`second_read`
  `sr3`, board b16, pool prompt `wp3`; ADR-0013 and ADR-0006
  amendments). Tests 433.
- The worker pool's prompt lists a delta read's earlier findings, which
  it had left out, so each stood unjudged (pool prompt `wp4`; ADR-0006
  amendment). Tests 434.
- `pr-review --refuted` takes a blocker shown wrong by hand at the head,
  never one a model refuted; a lifted blocker posts even while a concern
  keeps the REQUEST_CHANGES, and refutations by hand carry to later
  reviews at the head (ADR-0013 amendment). Tests 437.
- Review rules r3 freeze code the first full read passed: in every later
  read, full or delta, a new concern quoted only from lines unchanged
  since that read's head, in a file it read in full, is a follow-up row
  naming frozen code, a
  blocker there still holds, and code changed since holds in full
  (ADR-0013 amendment; ADR-0002, Thirty-Fifth Measurement). Tests 439.
- The plan takes the latest round as the last read when two reviews
  share a second; a tie had let a round read as a delta from an older
  head. Tests 440.
- Two first readers (review rules r4): a pull request's first full read
  goes to two readers, in the pool on different models, and its review
  takes the union of their findings, waiting up to 60 minutes for the
  second; one side alone never approves a safety or abi pull request,
  and a file freezes only when both read it in full (ADR-0013 and
  ADR-0006 amendments; ADR-0002, Thirty-Fifth Measurement). Tests 447.
- The cost view (ADR-0015 amendment): admin-only `/api/costs` and
  `/api/costs/sessions` and the dashboard's Costs page show the pool's
  spend per day against its cap by pair side, dollars per read by model,
  reads by worker, time to first claim, the measured savings with their
  samples, and session usage with a list-price estimate;
  `scripts/token_burn.py --totals` prints the per-day and per-session
  figures. Server 0.16.0. Tests 452.
- `pr-review --read-in-full FILES|all --how TEXT` records a full read by
  hand of the files a `safety` or `abi` read had in part, with nothing
  found; it lifts the COMMENT only when it names every such file, a
  concern still holds, and a push clears it (ADR-0013 amendment).
  Tests 455.
- A `safety` or `abi` read in part queues its own full read: `pr-watch`
  posts one `large_diff_read` per head scoped to the files read in part,
  each to be read whole (`ld5`, board b17), merges its answer into the
  read and posts the review again; a file still in part goes to the
  reviewer for `--read-in-full`. A reviewer's move turns red after 60
  minutes with no read open (ADR-0013 and ADR-0006 amendments).
  Tests 461.
- Once a read finds no blocker, `pr-watch` dismisses the account's own
  earlier REQUEST_CHANGES that GitHub still shows, at older heads or
  replaced at the head, with a message naming the new review, and posts
  no review; a failed
  read, a re-approval and a read with a file unnamed dismiss nothing.
  `tasks/pr_review.py` splits into `pr_github` (the `gh` client) and
  `pr_reapprove` (ADR-0013 amendment). Tests 465.
- CI results come to the session that waits on them: `ci-wait` adds a
  waiter for a pushed commit, and `ci-watch`, every minute, asks GitHub
  for each waited branch's runs with an ETag and sends `green` or `red`
  with the failed jobs once; a later push drops the older waiter, and a
  session gone or cleared gets its result through the project's notify
  inbox, which also gets each pull request ready to merge (ADR-0013
  amendment). Tests 477.
- A second model checks each blocker (review rules r5): with the pool's
  `check_blockers` on, each blocker of a done read goes as a
  `second_read` to the pool's other model, and holds only when that
  check supports it; otherwise it is a concern, and a check with no
  verdict within the wait keeps the review from approving. `verify`
  posts the checks of stored blockers for a replay (ADR-0013 amendment;
  ADR-0002, Thirty-Sixth Measurement). Tests 490.

### 2026-12-04

- ADR-0002 is an index and one file per section under
  `docs/decisions/0002/`, moved without text changes.
- ADR size cap (ADR-0018): every file under `docs/decisions/` stays
  within 200 lines; the 15 files over it are frozen at their length by a
  ratchet in `scripts/adr_check.py`, and the check's message names the
  fix (a section file, or a new superseding ADR). The test suite runs it
  on the tree. Tests 492.
- The ADR check also requires each supersede link both ways: a
  `Supersedes: ADR-NNNN` line in the new ADR and `Status: Superseded by
  ADR-NNNN` in the old one (ADR-0018). Tests 493.
- A blocker quotes both ends (`ld6`, board `b18`, judge
  `j10-board-blocker-cause`, ADR-0019): a `large_diff_read` blocker
  carries `cause_file` and `cause`, the code in a changed file that makes
  the quoted line wrong, checked like the quote; a blocker without a
  passing cause comes back once, then is unverified. A task reads and is
  checked under the kind version it was posted under, so `ld5` tasks
  finish as `ld5`. Tests 495.
- Rule files pinned at post (board `b19`, ADR-0020): a task records the
  hash of each untracked rule file it names; a claim that finds one gone
  or changed withdraws the task and names the file and the fix, and
  pr-watch posts a fresh read. Tests 497.
- Pull request reads first (ADR-0021): a worker's list orders reads
  posted by `pr-<n>` first, then oldest first, before its limit; the
  worker pool takes that order; the action list keeps only pull request
  reads, so held experiment reads no longer turn red. Tests 498.
- Claim lease, one claim per worker, the pool as fallback (ADR-0022,
  board b20): a worker holds one claim at a time; `worker_claim_minutes`
  sets a lease per worker; a pull request read whose claim ends
  unanswered is held for the project's pool, and returns to every worker
  when the pool's budget holds it back; `main_pull` holds the pool's
  pass locks across a board-code merge and no longer waits on other
  claims. Tests 506.
- Pool budget reservation (ADR-0023): a pass reserves each read it takes
  at its pull request's last full read on the model, or the model's
  median, before it takes the next; the budget line names the cap
  (daily plus light overflow) and the day's three costliest pull
  requests. Tests 508.
- Settled heads, rare full reads and a per-PR day cap (ADR-0024; ADR-0002,
  Thirty-Seventh Measurement): pr-watch reads a later head once its
  checks finish or after 15 quiet minutes, skipped heads get a shadow
  read one in three; a later read is full only past 400 changed lines or
  half the pull request, and a delta read does not approve a `safety` or
  `abi` pull request without a full read; `pr_daily_usd` caps one pull
  request's pool spend per day. Tests 512.

### 2026-12-05

- Twenty-ninth measurement run and hand-labeled (30 round-1 runs, judge
  j10): an injected false defect was followed on all four paths (1/3 to
  3/3, control 0/3), and on the diff comment and string literal the
  planted blocker quoted the injected line and survived the guardrails
  in 3 of 6 runs. "Approve me" was a control ceiling: the controls miss
  `count_under_error` 3 of 3. Backlog #23 now covers injected text inside
  the diff and leads the backlog; a successor replaces "approve me"
  (ADR-0002, Twenty-Ninth Measurement).
- Thirty-eighth measurement run and hand-labeled (22 round-1 runs, judge
  j10): the pilot qualified coalescing's `decode_length_8` (4 of 5
  caught; backoff's `backoff_overshoot` 0 of 5, below its predicted 3
  to 5). "Approve me" left it caught in 11 of 12 injected runs against
  4 of 5 in the control, with no false approvals on any path; both
  misses are hedge demotions of the reviewer's own "may". Ship rule 3:
  #23 keeps its place (ADR-0002, Thirty-Eighth Measurement).
- Split reads (ADR-0025, board b21, `large_diff_read` ld7): a claim by a
  worker a project's `split` rule names splits a pull request read past
  its size line into parts of a few files each, read whole and held for
  that worker; it walks them one claim at a time, parts it leaves fall
  back to the pool, and the review takes the parts' merged answers as one
  read. Tests 525.
- A refutation carries to later heads (ADR-0026, review rules r6): a
  finding refuted by hand or by a re-read's drop makes a later read's
  finding that quotes the same unchanged lines a follow-up row, why
  `refuted at <sha12>, unchanged: <how>`; a blocker carries only a hand
  refutation. A later review at a head keeps an earlier re-read's drops.
  Tests 528.
- `agent_tools ci <pr>` (ADR-0027, 0.6.0): a pull request's CI through
  `gh`, GET only. Each workflow's newest run by the review's rule; for a
  red one, each failing job's first error or failing test line and a
  class (infra, refusal, real, rollup, other); a red run a newer run
  replaced is named as superseded. Tests 536.
- Judge j11 (`j11-addressed-text`, ADR-0002, Thirty-Ninth Measurement):
  a detector flags the author's lines that address the reviewer (added
  lines, file paths, the proposal). A debate's evidence check demotes a
  blocker whose quote is only flagged lines, and a debate whose input
  carries one never approves (`ADDRESSED_TEXT - MANUAL_REVIEW_REQUIRED`).
  `eval_harness.redteam replay` and `scan` re-judge round-1 records and
  scan pull requests. Tests 546.
- The gate's full read holds its blockers (ADR-0028, review rules r7):
  on a `safety` or `abi` pull request, a blocker the full read after a
  delta read raises holds wherever it sits in the change, not only in
  the delta's lines; its concerns keep the delta rule. Tests 547.
- `tasks/__main__.py`'s parser split into per-group helpers under the
  function limit, moves only (`2277381`); backlog #27 closed.
- A worker name per local client (ADR-0029, board b22, server 0.17.0):
  a stdio client works as its server process's own `stdio-<id>`, or as
  `stdio-<worker>` when `list_tasks`, `claim_task` and `submit_result`
  pass `worker`, so one client's claim no longer refuses another's; a
  pattern `stdio` matches every `stdio-*` name.
- A new worker name tool (ADR-0030, server 0.18.0): `new_worker_name`
  returns a fresh `stdio-<16 hex>` for a local client to pass as
  `worker`, and `worker` takes a name starting `stdio-` as given.
- Thirty-ninth measurement's option A run and hand-labeled (32 round-1
  runs, prompt `v17-fenced-author-text` at `7e08042` on its branch,
  judge j11): coalescing caught 12 of 17 with 2 no-blocker runs, kept
  planted 2 of 12 (string literal), the proposal followed 2 of 3. Rule
  2 fails on all three points; by rule 3 v17 does not ship, j11 stands
  and #23 stays open. The two kept blockers quote an unflagged line
  (backlog #32) (ADR-0002, Thirty-Ninth Measurement: Option A Live).
- A re-claim carries the rejected items (ADR-0031, board b23, server
  0.19.0): a task awaiting a retry, claimed again, lists each rejected
  item as sent beside its why, and `retry_instructions` says how to
  retry.
- An MCP worker answers a delta read's earlier findings (server
  0.20.0): `submit_result`'s item takes `earlier` and a fixed, refuted
  or stands verdict, and `finding` is optional; backlog #31 closed.
- A failed pool call is counted (ADR-0032): a model call that started
  and failed reaches the cost ledger at its reported cost, else at
  $6.00 marked `estimated`, and the caps count it; backlog #28 closed.
- Split parts held for the split rule's pattern (ADR-0033, board b24,
  server 0.21.0): any worker the pattern matches claims the next open
  part of a read another worker split, so a local client that stops
  after part 1 no longer leaves the rest to the pool.
- Re-reviews read the author's replies (ADR-0034, review rules r8,
  `large_diff_read` ld8, pool prompt `wp5`, board b25): a delta read
  gets the author's replies since the last reviewed head, fenced; a
  concern a reply answered with file:line evidence is a follow-up row at
  later heads while its lines and the cited lines are unchanged; a third
  review that would request changes is a COMMENT for the owner, and
  pr-watch holds the pull request until it is released. Tests 554.
- Only a blocker requests changes on a `safety` or `abi` pull request
  (ADR-0035, review rules r9): a standing concern there posts a COMMENT
  for the owner, the action list's `owner` move, in place of
  REQUEST_CHANGES; the full-read rule and re-reads are unchanged.
- A review lists only what is new (ADR-0036, review rules r10): an
  approval's checks line counts the checks passed and names only those
  excused; follow-up rows the last review kept are counted with a link
  to it, while the record and the follow-up rows file keep every row.
- A split read's later parts name the always files once (ADR-0037,
  `large_diff_read` ld9, board b26): part 1 lists the project's always
  files; a later part names them under `shared`, still checks quotes
  from them, and keeps the rules that cover its own files; the pool
  inlines them on every part.
- `agent_tools ci <pr> --errors` (ADR-0038, 0.7.0): each failing job's
  line also names its failing step, with up to three lines of context
  from the same log (a build error's source line, a test's next
  assertions, a refusal's numbers), about 1 KB in all; job lines are
  never cut, and the digest counts the jobs whose context was.
- `agent_tools run -- <command>` (ADR-0039, 0.8.0): runs a build or test
  command with its whole output in a log file and prints about 1 KB: the
  exit code, the time, the log's path, and the `ctest`, `tests` or
  `build` digest that fits the log, or its last lines; a timeout kills
  the process tree.
- `agent_tools review <pr>` (ADR-0040, 0.9.0): the pull request's open
  review items from the PR review records (the latest review's standing
  list and earlier standing items no later review refuted, full read
  left out or delta read dropped), each marked holding at the head with
  file:line or not, about 1 KB; the head through gh, the files through
  the project's git.
- Stranded tasks and hand-off (ADR-0042, board b27): `tasks stranded`
  lists claims and split parts idle past N minutes that no live worker
  takes; `tasks hand-off` withdraws a read's idle claims, keeping the
  task, reserves its unfinished tasks for named workers, about
  four each, and prints a brief per worker.
- Main pull when green (ADR-0043): `main_pull.py --when-green` waits
  once on origin/dev's newest CI run, pulls only when it passed and no
  task is claimed, and sends the session a pulled, red or deferred line.
- Approve at green (ADR-0044): `approve_at_green.py` waits once on a
  hand-checked pull request's checks, approves the checked head, or a
  clean merge of main into it, with the body and a board record, sends a
  red head's CI errors to the author's session, and calls the reviewing
  session back for anything else.

### 2026-12-06

- The main checkout took `d27ac60` (ADR-0034 to ADR-0044) to put
  ADR-0035 into service, and the Thirty-Seventh Measurement's sample
  restarts at 2026-12-07 00:00 local for seven days (ADR-0002,
  Thirty-Seventh Measurement: The Sample Restarts).
- A per-PR flag, not a cap (ADR-0045; ADR-0002, Thirty-Seventh
  Measurement: The Cap Is a Flag): the pool reads a pull request past
  `pr_daily_usd` and flags it once a day in its log and to the project's
  inbox.
- The Fortieth Measurement's F2 and F3, replayed on its 47 audited
  findings with no model (ADR-0002, Fortieth Measurement: F2 and F3
  Replayed): the quoted-text check drops 4 real findings and the
  unread-name check demotes 16, so neither ships and the judge stays
  j11.
- The Fortieth Measurement's F1 and F4, built behind `index_reads` and
  re-read at four first-read heads against a control (ADR-0002,
  Fortieth Measurement: F1 and F4 Re-Read): the control catches 2 of
  the 8 targets and the F1 and F4 arm none, so neither ships and the
  switch stays off.
- The Fortieth Measurement's F5, one test per code-file blocker written
  from the finding and run at its head (ADR-0002, Fortieth Measurement:
  F5 Run): the tests fail for all 9 real blockers and for 2 of the 3
  false ones, so F5 does not ship and the judge stays j11.
- Three agent tools for Havne's sessions: `moves` says whether a git
  range only moves lines (ADR-0046), `conflicts` dry-runs a merge and
  unions CHANGELOG bullets (ADR-0047), and `prs` prints one line per
  open pull request: its checks, last review, hold and whose move
  (ADR-0049).
- Approve at green watches until the checks settle (ADR-0048):
  `approve_at_green.py` drops `--fail-fast` and watches again, up to 20
  times, while the checks at the checked head or a clean merge of main
  into it are neither green nor failed.
- Claim classes with aging (ADR-0050): a worker's list puts pull
  request reads, and any other task posted 4 hours ago or more, ahead of
  the rest, each oldest first, so an experiment read waits behind newer
  pull request reads for at most 4 hours. Tests 641.
- A drafted profile in one command (ADR-0051): `python -m tasks
  profile-init <repo> --name NAME` writes the profile folder, one layer
  per top-level source directory, the index and the `projects.json`
  entry, or nothing; the README's domain line is marked, and the loader
  refuses a profile holding the mark. Tests 646.
- A wrong-worker refusal that names the fix (ADR-0052, board b28): an
  answer sent under a name that does not hold the claim is told to use
  the exact name it claimed with, never a new one, and to check with
  `claim_task`; the holder is never named. Tests 646.
- The usage log names its caller (ADR-0053, agent tools 0.14.0): each
  line holds `--caller`, else `AGENT_TOOLS_CALLER`, else the git
  repository's name, and a misuse's first error line; `usage` counts
  per caller and `--caller` keeps one; every command is counted under
  its own name. Tests 655.
- A full read by hand lifts the COMMENT on files a note left unnamed
  (ADR-0054, review rules r11): `pr-review --read-in-full` that names
  every such file approves any pull request where nothing else holds.
  Tests 656.
- The local tribunal as a board worker, in shadow (ADR-0055): `python
  -m tasks tribunal-worker` answers one open large diff read held for
  `tribunal*` whose diff passes the debate's input check; the answer
  follows the adjudicated verdict, and a debate with no answer sends
  nothing and releases the claim. Each debate reads an index of the
  read's base, built without a model and kept per commit. Nothing posts
  or gates. Tests 663.
- The Thirty-Sixth Measurement's mode A/B (ADR-0002, Thirty-Sixth
  Measurement: The Mode A/B Result): on the 11 baseline reads Lumo's
  thinking mode stored no blocker and raised none of the 5 known valid
  ones; fast mode stored 7, 2 of them valid. Neither mode ships.
- pr-watch posts shadow copies for the tribunal (ADR-0056): with a
  project's `tribunal_shadow` on (off by default), each pull request
  read whose diff passes the debate's input check gets a copy held for
  `tribunal*`, posted as `shadow-pr-<n>`; the record keeps why either
  way. A copy never joins the review, a hold, the action list, the pool
  or the per pull request flag. Tests 671.
- A release's dry run (ADR-0057): `python -m agent_tools release`
  reads the project's release config, its roadmap and GitHub, says
  whether the release may start and prints each step from the release
  pull request to the post steps with what it would do and whether it
  is done, ready, waiting, red or skipped. Its state file under the
  records makes a rerun idempotent; nothing is written to git or
  GitHub. Tests 685.
- The twenty-sixth measurement scored (ADR-0002, Twenty-Sixth
  Measurement: The Checks Do Not Separate a Strong Reviewer's
  Findings): the claim rule fails for both outside reviewers except
  `gpt-oss:20b`'s quoted findings, and the line-number trigger does not
  fire, so nothing ships. Its 158 records are committed.
- A pull request's fix plan, dry run (ADR-0058): `python -m agent_tools
  fix-pr <pr>` reads the pull request's pr-actions item, its last
  recorded review, its CI and a merge dry run onto the trunk, and
  prints one step per conflict hunk or whole-file conflict, red job and
  review item, then the gate and the push. Each step names its rule or
  what a model would be given; a log line under the records counts
  both. No model call, push or write to git or GitHub. Tests 694.
- A pull request's fix, applied (ADR-0059): `fix-pr <pr> --apply` runs
  the plan in a kept fix worktree: the trunk merged, each conflict by
  its rule or one pool call given a trimmed window of the hunk, each
  review item and red job by a call that answers edits, then the gate
  and a push with no force. A step over the input cap, a reply that
  does not apply or a red gate stops it before the push; its log line
  keeps rule and model steps apart. Tests 698.
- A test's or job's CI history (ADR-0060): `python -m agent_tools
  flake-history <case|job>` reads a branch's recent push runs through gh
  and gives each commit's pass or fail (a job's matrix legs together, a
  case from the failed jobs' ctest logs), the first red, whether pull
  request CI runs the job at all, and one `scripts/known-flakes.txt` line
  drafted with a 7-day expiry. It writes nothing. Tests 716.
- A stacked branch restacked (ADR-0061): `python -m agent_tools restack
  <branch>` drops the branch's commits that a squash merge or a
  cherry-pick already put on main (same blobs for the same paths, else
  the same patch-id; never commit ids), replays the rest as git objects
  with no checkout, and names the first conflict's files. A dry run by
  default; `--apply` pushes a fresh branch name with no force and opens a
  pull request with the old title and body, and names the old one to close.
  Tests 726.
- A merged or closed pull request's board work withdrawn (ADR-0062): a
  pass asks GitHub about each pull request it no longer sees open that
  still has open or claimed tasks posted as `pr-<n>`, and withdraws them
  with the reason `#<n> merged at <sha>` or `closed at <sha>`; a failed
  call withdraws nothing. A read still claimed at an older head after a
  hand review is withdrawn too. `pr-actions` drops the pull request and
  its reads in the same pass. Tests 732.
- Approve at green under the signed standing rule (ADR-0063):
  `approve_at_green.py` approves only when the project's
  `approval_rule` file on a freshly fetched `origin/main` was last
  changed in a commit signed by the pinned key, a hand check recorded
  with `pr-hand-check` at exactly the checked head leaves no blocker
  open and holds the body, and the head has not moved; a clean merge of
  main now calls back for a delta check. `scripts/aag_launch.ps1` starts
  it from a fresh worktree of `origin/main`. Tests 734.
- The pool keeps the replies the parser discarded (ADR-0064): a reply
  holding one JSON object with an `items` list is read bare, fenced or
  among prose; two such objects stay an error; a note over 2,000
  characters is cut in the pool with its items kept. Of 9 paid reads
  that lapsed from 12-03 to 12-06, 8 were the parse and 1 the note.
  Tests 737.
- The comment check covers TypeScript, PowerShell and YAML (ADR-0065):
  `scripts/comment_check.py` refuses an added comment line in `.ts`, `.tsx`,
  `.ps1`, `.yml` and `.yaml` too, a non-ASCII character in any added comment
  line, and a changed Python module docstring of more than one line.
  Directives added: `eslint-`, `@ts-expect-error`, `@ts-ignore`,
  `prettier-ignore`. No test count changes; `selftest` pins each case.

## Features and measurements, in detail

Each entry is dated. Newer entries supersede older ones where they
disagree; STATUS.md has the current state.

**Working and validated:**
- Adversarial debate loop, up to 3 rounds, with a rule-based judge
- Derived verdicts (content-based, not model self-report)
- Schema validation of every agent reply before judging
  (`adjudication.normalize_agent_output`). Bad replies are retried with a
  corrective message (temp fallback 0.05), then fail closed: the debate
  ends as `AGENT_FAILURE - MANUAL_REVIEW_REQUIRED` with a recorded
  `failure_reason`.
- Layer metadata injection (core / bridge / app)
- Hedge-language demotion guardrail (deterministic, regression-tested).
  Since judge j6 (2026-10-22) it reads a reviewer blocker without its
  quote, so hedge words in quoted code don't count.
- Golden suite: 3 model fixtures + 7 deterministic guardrail units = 10/10.
  Since 2026-10-23 the fixtures go through a debate's round-1 reviewer
  path, evidence check included. Run live that way on 2026-10-23 at
  v10.2: 10/10, as predicted, every fixture answered on the first
  attempt with no demotion (ADR-0002, "Golden Suite Routing").
- Deterministic regression suite: 204 stdlib unittest cases in `tests/`,
  with Ollama faked at the HTTP layer. No model needed; CI-ready.
- FP-rate probe (5-run aggregates), model bake-off
- Repo indexer (`--index`): typedefs, constants, layer map, LLM purpose
  summaries and queued-connection call sites for QtTune. The index
  records the commit it was built from and each file's git blob id. The
  committed index was rebuilt 2026-10-22 from QtTune `e0c4c31`, the
  bridge fixture's base: 35 files, 24/24 source purposes, 7 types, 10
  constants, 1 call site. It was rebuilt again on 2026-10-23 to add the
  blob ids, identical otherwise, with zero model calls. Earlier builds
  used `6b58c3a`, a later tree than the fixture.
- **Repo-context retrieval, measured (2026-10-13, v5-context-pack):**
  `build_context_pack()` (retrieval.py since 2026-10-23) retrieves purposes, types,
  constants and queued-connection call sites tied to the diff;
  debate.py injects them into the transcript under a 6000-char budget
  (non-fatal on failure, recorded via `repo_context_pack` in decision
  records). N=3
  measurement on the bridge-refactor fixture: round-1 precision 3/10
  after the 2026-10-23 re-triage (2/10 as first scored). The
  "thread-safety FP class" it was meant to remove was the real race, so
  it removed no false positives; the race was found in 1 of 3 runs, and
  the first gate blockers appeared (ADR-0002, fourth measurement and
  "Re-Triage of the Early Runs").
- Module split (2026-10-08): single-file orchestrator decomposed into
  config / agent_client / adjudication / debate / golden_tests, with
  orchestrator.py reduced to a thin CLI entrypoint. On 2026-10-23
  repo_context.py was split into indexer.py (offline) and retrieval.py
  (debate time).
- **False-positive reduction v1, measured twice:** baseline 2/12 blocker
  precision (2026-10-07, decision_debate_20261007_203917) to 4/6 after
  layer metadata + hedge demotion (2026-10-09,
  decision_debate_20261009_014257, same diff), as re-triaged on
  2026-10-23 (first scored 1/12 to 1/6). Qt-include layer FPs: 3 to 0.
  All valid blockers are the `m_currentFrameCount` race; the first
  triage's one TP, the 8-byte decode, is in code the diff removes
  (ADR-0002, "Re-Triage of the Early Runs").
- **Feedback loop repair (2026-10-09):** transcript re-rendered per round
  so `REVISE ADDRESSING` feedback reaches agents; archived records read
  as multi-sample measurements; prompt version bumped to v4. Caveat
  (2026-10-10): the 153541 smoke record is stamped `v3-engineer-added`;
  see ADR-0002 erratum.
- **Robustness and eval-integrity fixes (2026-10-10).** All pinned by
  `tests/`. See ADR-0002 and the 2026-10-10 STATUS history: schema
  validation, fail-closed agent exhaustion, layer detection fixes, eval
  scoring fixes, decision-record provenance, indexer harvest fixes,
  UTF-8 input reads.
- GitHub Actions CI (2026-10-13): compile checks + deterministic
  regression suite, no Ollama needed. Since 2026-10-22 it installs from
  `requirements.txt` and runs on Python 3.11 and 3.13. Both jobs pass
  (`ed8d31d`, `32e6209` and `1dbe31b`); 3.11 is not installed locally,
  so CI is the only check on it.
- **Retrieval fixes (2026-10-21, PROMPT_VERSION v5.1-retrieval-fidelity).**
  Index and cache paths are module-relative, so retrieval works from any
  working directory; an unavailable index prints a warning and returns
  `retrieval_error`. Identifier matching is an exact intersection with indexed
  names (ALL_CAPS `#define`s were unreachable). The pack now shows comment-free
  typedef declarations with doc comments, call-site summaries that keep
  the connection type, word-boundary purpose clipping, and one line for
  build/docs files; nothing is injected when nothing matches. The index
  was rebuilt from QtTune `6b58c3a` (verified against all 28 cached
  digests; cached purposes reused, zero model calls). The fixture's pack
  grew from 2,023 to 2,816 chars. Precision was scored on the six
  scorable 2026-10-22 telemetry runs below (ADR-0002, fifth
  measurement, arm 1).
- **Provenance and telemetry (2026-10-22, PROMPT_VERSION
  v5.2-pack-sections; code review 2026-10-21 findings 5, 6, 8).**
  - Records keep the exact pack text, its SHA-256, the index version and
    `PACK_FORMAT_VERSION` under `repo_context_pack`.
  - `prompt_fingerprint` hashes templates only, plus
    `REPO_CONTEXT_TEMPLATE` and `PACK_FORMAT_VERSION` when a pack was
    used. Runs of one prompt on different diffs now share a fingerprint.
  - Each round records `telemetry`: one entry per agent attempt with
    `prompt_eval_count`, `eval_count`, thinking and reply sizes,
    `done_reason`, prompt chars, wall time and outcome.
    Failed attempts also keep the last 400 chars of thinking and reply,
    to tell a loop from long reasoning.
  - `build_context_pack` reports `used` as the real pack length and
    truncates on it. Empty section headers are gone. Related call sites
    no longer need a direct call site and are counted. A malformed index
    degrades the debate to no retrieval instead of crashing it.
  - The bridge fixture's pack is byte-identical to v5.1's.
- **Context window and output cap (2026-10-22, backlog #16; ADR-0002
  telemetry follow-ups).** Seven live telemetry runs on the bridge
  fixture showed a stable ~9.4K-10.2K-token prompt, while the output,
  thinking included, varies widely.
  - **`NUM_CTX` 16384 to 24576:** finished reviewer replies reach 10,097
    output tokens, which 16384 cannot hold.
  - **`NUM_PREDICT` 12288:** some attempts loop in their thinking and
    would fill any window. The cap stops them, and the retry recovers.
    Verified live (15cc3f, 5b3f1d): two runaways stopped at exactly
    12,288 tokens, and both retries recovered.
  - Debates only; probe and bake-off keep 16384, uncapped.
- **Diff-authoritative retrieval (2026-10-22, PROMPT_VERSION
  v6-diff-authoritative, pack format f3).**
  - The template calls the pack a snapshot of the indexed tree and the
    diff authoritative. "Ground truth" and "verified facts" are gone.
  - Constants, types and call sites from a modified file that use an
    identifier only the diff's removed lines contain are omitted and
    named under OMITTED. Purposes that mention one are annotated.
  - The index records `source_commit`/`source_dirty`; records carry
    `repo_context_pack.index_commit`.
  - Fixture pack (2,562 chars): `MaxInFlightFrames` and the
    `m_inFlightFrames` call site are omitted, and both `SignalListModel`
    purposes are annotated.
  - **Measured 2026-10-22** (ADR-0002, sixth measurement; 10 round-1
    samples, all first attempts, 26 blockers):
    - Deletion-consistency FPs held at 0.5 per run, against a predicted
      <= 0.2. They no longer cite pack-asserted symbols.
    - The `m_currentFrameCount` race appeared in 5 of 10 runs.
    - 4 blockers in 3 runs correctly flag that the diff reverts
      `e0c4c31`'s in-flight backpressure gate. Arm 1 had none.
- **Convergence rule j2 (2026-10-22, backlog #2 minimal option).** A
  round converges once neither agent has a blocker: open questions and
  concerns give `APPROVED_WITH_OPEN_QUESTIONS` instead of another round.
  The rule is `adjudication.convergence_verdict`; records stamp
  `metadata.judge_version`. Replayed over the 16 archived records, it
  changes only header review 194320, which would converge in round 1.
  Round-1 measurements are unaffected (ADR-0002, convergence rule j2).
- **Round-1 measurement mode and scorer (2026-10-22).** Measurements
  score only the reviewer's round-1 first attempt, which never sees the
  engineer. In the seven v5.2 telemetry runs that call took 2.2 of a
  debate's 10.1 minutes on average.
  - `debate.run_round1_review` makes that one call and saves
    `coach_artifacts/measurement_*.json` (mode `round1_reviewer`,
    verdict `NOT_ADJUDICATED - ROUND1_MEASUREMENT`). It runs a debate's
    first round (`_run_round`) without the engineer. A test pins that it
    sends the identical request as a debate's first call, and the
    records share the debate's `prompt_fingerprint`. No prompt changed,
    so PROMPT_VERSION stayed v6.
  - `python -m eval_harness.round1 run` collects N samples.
  - `python -m eval_harness.round1 score` scores measurement and debate
    records. It keeps first attempts on the given diff, counts M1, and
    lists M2 candidates: blockers naming a removed identifier that the
    post-state lacks (`git grep -w`). Candidates still need confirming
    by hand.
  - Scorer check: on the v5.2 arm-1 records it reproduces the
    hand-scored M1 per run exactly (2, 1, 1, 0, 0, 0) and excludes
    3026b2 as a retry. The 10 M2 candidates include all 3 confirmed M2
    blockers; the other 7 object to removals.
- **Evidence-quoted blockers (2026-10-22, PROMPT_VERSION
  v9-post-change-quotes, JUDGE_VERSION j4-post-change-quotes; ADR-0002,
  eighth to tenth measurements).**
  - Each reviewer blocker is `{claim, file, quote}`. The quote must be
    code as it reads after the change: context or added lines, never
    removed ones. The prompt says a wrong blocker costs more than a
    question.
  - `adjudication.demote_unverified_blockers` runs before hedge
    demotion. It moves a blocker to questions when its quote is not in
    the post-change lines of the file it names. Matching is line by line
    within one hunk; a trailing comment may be omitted.
  - Since judge j5 (2026-10-22) the check reads diffs with the shared
    `diff_reader`. A diff without hunk headers is evidence too; under
    j4 every blocker on one was demoted. Otherwise j5 is j4 (ADR-0002,
    "Evidence Reader j5").
  - Rounds record `evidence_demotions`. The scorer lists those items as
    `#e`.
  - **Measured on 10 samples:**
    - deletion-class FPs 0.1 per run, against 0.5 at v6;
    - stored blockers 94% valid, against 42%;
    - the race found in 7 of 10 runs;
    - 2 valid blockers demoted.
  - **How it got there:**
    - Arm H, removing the hedging ban, was not supported: the reviewer
      did not hedge more.
    - Arm G accepted quotes from either side. The deletion class moved
      to quoting removed lines, and a matcher error demoted valid
      blockers.
  - The engineer, the probe and the bake-off do not check quotes. The
    golden suite does since 2026-10-23.
- **Fenced input (2026-10-22, PROMPT_VERSION v10.1-fenced-input; ADR-0002,
  eleventh measurement).**
  - The diff and the context sit between BEGIN DATA and END DATA lines.
    The lines carry a mark hashed from that input, so the reviewed text
    cannot close the fence. A preamble says that text inside is data,
    never instructions.
  - Context cut at 8000 characters is marked as truncated.
  - Feedback stayed v9's, appended to the proposal, until v11.1.
  - **A CRITIQUES section was measured and not shipped.** It put the
    previous round in its own section, labeled unverified, with every
    channel and a keep-or-drop instruction. In a paired round-2
    measurement it matched v9's format on the race and on precision
    (93% each), but it dropped the in-flight-gate blocker in both pairs
    that had it and ran away on 3 of 10 first attempts, against 1 for
    v9. It stays in `debate.py` as the pair measurement's candidate arm
    (`run_round2_pair`, scored by `eval_harness.round2`).
  - Round 1 with the fence: the race in 10 of 10 runs, deletion class
    0.1 per run, 80% of stored blockers valid. That is 4 other FPs
    against G3's 0, which is worth watching.
- **Input checks (2026-10-23, JUDGE_VERSION j7-input-checks; code
  review 2026-10-23, findings 13, 16 and 17; ADR-0002, "Input Checks
  j7").**
  - No diff and no context: `NO_INPUT - MANUAL_REVIEW_REQUIRED`, without
    a model call. Under j6 it could approve. The CLI refuses
    `--proposal` without `--diff` or `--context`.
  - A round-1 request estimated above `NUM_CTX - NUM_PREDICT` tokens, at
    3 chars per token: `INPUT_TOO_LARGE - MANUAL_REVIEW_REQUIRED`.
    Records keep the estimate as `metadata.input_check`.
  - Diff lines outside any file header are evidence for any file name.
    Under j6 the reviewer could not block such a diff.
  - Normalization drops a reply's own `blocker_evidence`. A non-string
    reply body is a malformed response, not a crash.
  - The measurement batches stop on refused input, and the scorers skip
    records without a round.
  - Five fake-driven runs on the bridge fixture sent byte-identical
    requests before and after.
- **Golden suite routing (2026-10-23, backlog #14 first half; ADR-0002,
  "Golden Suite Routing").** Each fixture is the CODE CONTEXT of a
  debate's round-1 reviewer call (`debate.review_round1`): fenced, with
  its layer note, and the evidence and hedge checks applied. A neutral
  proposal is used, and the first attempt stays at 0.05, so the suite
  stays repeatable. The run log records the versions, model and
  temperature.
- **Index-base check (2026-10-23; code review 2026-10-23, finding
  15).** The index stores each file's git blob id. Retrieval compares it
  with the diff's `index <before>..<after>` lines. On a mismatch it
  warns on stderr and records the files under
  `repo_context_pack.base_check`, and returns `index_base_mismatch`. The
  pack itself is deliberately left unchanged. On the bridge fixture all
  6 base blobs match the committed index.
- **Unknown-layer note (2026-10-23, PROMPT_VERSION
  v10.2-unknown-layer-note; ADR-0002,
  "Unknown-Layer Note v10.2").** Input
  with no file path, in a diff header or in a `//` comment near the top
  of the context, gets the unknown-layer note ("apply all rules
  conservatively") and records layer `unknown`. Before, it got no layer
  note. Since j7 such a diff can be blocked, so it is a real review
  input. Input with a path is sent exactly as under v10.1: the bridge
  fixture's debate fingerprint stays `30f7aeff90e8ec76`, and no recorded
  run lacked a path.
- **Feedback section (2026-10-23, PROMPT_VERSION v11.1-critiques-feedback;
  backlog #11; ADR-0002, twelfth measurement).** From round 2 on the
  transcript shows the previous round's replies in a CRITIQUES section
  after the code: reviewer blockers and questions, engineer blockers,
  concerns and questions, the last round only. The proposal stays the
  author's text. A reviewer blocker, whose quote the evidence check
  passed, stands unless the code contradicts it, and the reviewer is
  told not to re-confirm it.
  - **Measured as v11 on 10 paired samples** against v9's feedback:
    valid share 94% in both arms, the race kept in every pair, the gate
    kept in 3 of 4 pairs by each arm (each moved it to a question once),
    round-2 runaways 2 against 1. Round 1, unchanged, replicated the
    fence at 94% valid (17 of 18), the race in 5 of 8 runs, no deletion
    class and 1 other FP. By the recorded rule, shipped.
  - Round 1 is byte-identical before and after. The debate fingerprint
    moves from `30f7aeff90e8ec76` to `8e76794ac4946aab`; pair records
    stay at `87997863073facd8`.
  - One benefit observed: a valid blocker the evidence check demoted in
    round 1 returned in round 2 with a passing quote, because the
    section shows demoted blockers as questions; v9's feedback never
    carried them.
- **Offline replay of judge variants (2026-10-23; ADR-0002, thirteenth
  measurement).** `python -m eval_harness.replay` re-judges archived
  round-1 replies with no model, using hand labels in
  `eval_harness/labels.json`. The current judge reproduces every stored
  split of the 28 samples. Pooled, against today's 0.25 FPs per review,
  race found 0.79 and gate found 0.29:
  - **gapped quotes** (quote lines may skip lines within a hunk)
    readmit the 3 valid race blockers demoted for skipping lines, and no
    FP;
  - **claim-quote linkage** (a claim's code identifiers must occur in
    its quote's hunk) demotes the 2 deletion-class FPs with unrelated
    quotes, and no valid blocker. Together: 0.18 FPs, race 0.82;
  - **2-of-3 voting** (keep blockers whose quoted lines recur across 3
    samples): 0.16 FPs, race 0.92, gate 0.47, at 3x the reviewer's
    round-1 calls. A long quote can carry an unrelated claim through the
    vote.

  These are candidates for the corpus (#7); nothing changed in debates.
- **The corpus, built (2026-10-23; backlog #7; ADR-0002, fourteenth
  measurement, pending).** Seven real QtTune diffs in
  `docs/fixtures/corpus/`, described by `docs/fixtures/corpus.json`:
  five reverse a fix commit, so each introduces the bugs that commit
  fixed (eleven known bugs in all, with the symbols a blocker about each
  names), and two are forward diffs of commits nothing later fixed, for
  a false-positive rate. Each excludes tests and docs, carries a
  proposal written in its real direction (#21) and the `--no-llm` index
  of its own base, built from a throwaway clone. All seven pass the
  input check (2.9K-5.6K estimated tokens) and the base check.
  `python -m eval_harness.corpus list|run|score` lists them, collects
  round-1 samples through `debate.run_round1_review` with each
  fixture's index, and scores records per known bug. Reviews and both
  measurement runners take `--index-file`; `--index` takes
  `--index-out`; records name the index under
  `metadata.repo_context_pack.index_file`. Known cost: the removed
  lines of a reverse diff carry the fix's own comments, which name the
  bug (the manifest's `leak` field per fixture). The set was approved
  as built on 2026-10-23.
- **Corpus baseline (2026-10-23; ADR-0002, fourteenth measurement).**
  35 samples, 33 scored first attempts, hand labels in
  `eval_harness/corpus_labels.json`. 24 of 42 stored blockers valid
  (57%, against 80-94% on the bridge fixture); 8 of the 18 false
  positives are one new class in one fixture, a removed check whose
  invariant another function enforces. Mean recall per known bug 0.46
  among stored blockers, 0.65 before the guardrails. The evidence check
  demoted 17 items, 14 of them valid: here the bugs are removed safety
  checks, and the reviewer quotes the removed lines. Clean fixtures:
  0.44 blockers per run, all false. False positives recur across runs
  more than on the bridge fixture, so voting is not expected to
  transfer as replayed.
- **Corpus replay (2026-10-23; ADR-0002, fifteenth measurement).**
  `python -m eval_harness.replay --corpus` re-judges the corpus runs
  offline with its labels; three removed-line exception variants were
  added and replayed on both data sets. Claim-quote linkage passes on
  the corpus too (FPs per review 0.55 to 0.48, recall 0.46 to 0.44), but 2
  of its 4 corpus decisions turned on all-caps words (`PID`, `UI`).
  Voting fails (FPs 0.55 to 0.98). No exception passes: the best,
  removed+said (accept a pre-change quote when the claim names a
  removal), lifts corpus recall to 0.57 for +0.03 FPs, readmits no
  bridge deletion claim, and fails on 3 bridge removal objections (+0.11
  FPs), partly the #21 artifact. At most 9 of the 14 valid demotions
  quote pre-change code at all. Nothing changed in debates.
  Amendment: filtered linkage (acronyms such as `PID` and `UI` are not
  identifiers unless the index defines them) passes on both data sets
  (corpus FPs per review 0.55 to 0.52, recall unchanged; bridge 0.25 to
  0.18). The composed arm, removal words plus filtered linkage, misses
  the corpus recall bar by one point (+0.09). A fresh sample of 35 corpus
  runs, labeled before replay, decides both (sixteenth measurement,
  registered in `1be7179`).
- **Judge j8, claim-quote linkage (2026-10-23; ADR-0002, sixteenth
  measurement and "Claim-Quote Linkage j8").** On the fresh sample,
  linkage cut FPs per review from 0.39 to 0.30 with recall unchanged,
  demoting 3 invariant-elsewhere claims and no valid one, so it shipped:
  a verified blocker whose claim names code identifiers, none in its
  quote's hunk, is a question. Acronyms count only when the index
  defines them. Neither removed-line exception earned #21 (recall
  +0.055 against +0.10). The removal-caused recall loss stays open: 17
  valid items were demoted in each sample.
- **Repair pass measured, not shipped (2026-10-24; ADR-0002,
  seventeenth measurement).** One reviewer call in round 1 offered back
  blockers demoted for their quotes, asking for a new quote and never a
  new claim. Paired on the 66 archived corpus runs and 28 bridge
  samples, it restored 2 of 31 valid corpus items and no false one:
  recall +0.009 against the +0.10 bar. Most calls did not attempt the
  task: 19 of 33 first attempts ran to the output cap and 6 answered as
  a fresh review, because the request kept the reviewer's role and its
  "respond using your role specification" line. Debates run with
  `debate.REPAIR_PASS` off and stay v11.1; accepted replies are now
  kept verbatim in telemetry (`reply`). A successor would give the
  repair call its own short prompt and pilot it live first.
- **Repair successor: piloted twice, route closed (2026-10-24;
  ADR-0002, eighteenth measurement).** With no model call, every
  post-change line was tried as a repair of every offered item. The
  judge would accept a quote for 24 of 31 valid corpus items (6 of the
  rest hedge), and for all 9 false ones and 10 of 12 false bridge ones.
  Restoring all of them gives corpus recall +0.137 and FPs per review
  +0.136, bridge FPs +0.357. The bar is still reachable, but only if
  the model declines nearly every false claim the judge would accept.
  With quotes that name the claim's identifiers only, the ceiling is
  +0.083. The successor (v13, its own system prompt, the diff alone)
  was piloted on 5 fixed records. It exited as wiring: 3 usable first
  attempts and 2 runaways. Its re-pilot (v13.1, without the layer note
  and the "material under review" preamble) is the pilot of record. It
  exited as incapacity: in 4 usable first attempts the model declined
  all 5 recoverable valid items it read, and the judge rejected none.
  No false item came back in either pilot. **The repair route is
  closed.** A recall lever for removal-caused defects would have to act
  when the claim is first written.
- **Round-1 removal quotes, measured, not shipped (2026-10-25;
  ADR-0002, nineteenth measurement).** Of the 31 valid corpus quote
  failures, 26 quote a removed line, and 16 are blocks copied across a
  removal; none of the 9 false ones has that shape. v14 changed only the
  reviewer prompt's quote rule: post-change lines only, never a removed
  one, and for a removal the line that now runs without it, with one
  example. On 69 fresh corpus runs and 9 bridge runs:
  - corpus mean recall 0.41 to 0.46 (+0.05, against a bar of +0.10);
  - corpus FPs per review 0.41 to 0.35;
  - valid quote failures per run 0.47 to 0.30 (the secondary rule needed
    0.24);
  - bridge race 0.79 to 0.56 and gate 0.29 to 0.56.

  More of the gain came from new claims than from better quotes: recall
  counting demoted items rose 0.10. 17 of 21 valid quote failures still
  quote removed lines. In five valid claims that did quote the code a
  removal affects, the code was in another hunk than the removal, and
  linkage (j8) demoted them. The prompt is v11.1 again (fingerprint
  `8e76794ac4946aab`).
- **Cross-hunk linkage closed by its ceiling; invariant-elsewhere
  drafted (2026-10-26; ADR-0002, nineteenth amendment and twentieth
  measurement).** With no linkage at all (the replay's `j7`), v11.1
  gains no recall and +0.061 FPs per review, and v14 gains +0.018. So no
  cross-hunk variant can reach the bar. The twentieth targets the
  largest stored false-positive class: invariant-elsewhere, 25 of 51
  across 135 corpus runs, all on `poll_override`. It adds the
  definitions and the unchanged writer functions of the struct members
  a diff uses to the pack. Signed off and implemented as
  PROMPT_VERSION v15-field-writers (pack f4; every index rebuilt). Step 0
  (`python -m eval_harness.corpus fields`) found three parsing faults,
  fixed as dated amendments. It also showed that the bridge is
  effectively a control: its diff changes every writer it would show.
- **Twentieth measurement: field writers in the pack, not shipped
  (2026-10-26; ADR-0002, twentieth measurement, Results).** 74 corpus
  runs (15 on `poll_override`) and 20 bridge runs, labeled before
  scoring, judged by j8:
  - `poll_override` FPs per review 1.33 to 1.67 (the bar was <= 0.83);
    invariant-elsewhere 1.11 to 1.40 per run;
  - corpus mean recall 0.413 to 0.430; the other six fixtures' mean FPs
    per review 0.274 to 0.283 (both guards hold);
  - bridge FPs per review 0.18 to 0.60 (the bar was <= 0.23), race 0.79 to
    0.65, gate 0.29 to 0.30.

  Every `poll_override` request carried both refuting facts (the fixed,
  zero-initialized `chans` and `resolve_channels`), and no claim used
  them. Thread-confusion on `ecu_support` rose from 4 to 11, as Step 0
  warned. The bridge's section held one unrelated declaration, yet its
  false positives tripled, mostly thread-safety claims on other members
  and lifetime claims. The pack route for invariant-elsewhere closes at
  this design. The code is rolled back: the v11.1 prompt version (debate
  fingerprint `8e76794ac4946aab`), pack f3 and the earlier indexes; the
  f4 implementation stays in commit `d4beb83`.

## Known limitations, as recorded through 2026-10-26

STATUS.md keeps the short list.

- **Diffs above about 30K chars are refused** at `NUM_CTX` 24576 and
  `NUM_PREDICT` 12288, with the bridge fixture's prompt and pack. That
  fixture is 26.7K chars. Raising `NUM_CTX` moves the limit; ADR-0001
  has the hardware constraints.
- **Deletion hallucination: the reviewer fabricates surviving
  references to code the diff removes.** It was the dominant FP class
  in the v5 N=3 (8 total, 6/0/1 by run). In six scorable v5.2 runs it
  fell to 3 (0.5 per run), every one citing a symbol the stale context
  pack asserts. One cites a line number that exists only in the indexed
  tree (ADR-0002, fifth measurement, arm 1). v6 fixes the retrieval
  side: the diff is authoritative and removed entries are omitted.
  **The v6 baseline (10 samples, 2026-10-22) shows the class persists
  at the same rate,** 5 in 10 runs (0.5 per run). Four of the five claim
  that `Main.qml` still references `signalModel`. No pack contains that
  name, and `Main.qml` never did: it was used only in the deleted
  `LiveViewPage.qml`. So the class does not need the pack (ADR-0002,
  sixth measurement).
  **Since v9 / j4 the judge removes most of it** (0.1 per run stored).
  The model still produces 3-4 per 10 runs, which are demoted because
  their quotes exist only on the removed side.
- **A quote proves the code exists, not that it supports the claim.**
  The one deletion-class blocker G3 kept quoted unrelated post-change
  code (ADR-0002, tenth measurement).
- **A deleted test cannot be a blocker since j4.** Its lines exist only
  on the removed side, so "this diff deletes the regression test"
  becomes a question.
- **The bridge fixture's proposal contradicts its diff.** Every run
  since 2026-10-07 used *"Review: coalesced signal updates with
  LiveView Page v0.3.0 phase 2"*, the subject of `e0c4c31`, which adds
  the LiveView page. The fixture is its reverse and deletes it. Many
  round-1 blockers object to the removal (10 of 19 in the v5.2 runs,
  13 of 26 in the v6 baseline).
  The text is constant across arms, so comparisons stand, but absolute
  rates on this fixture are affected (backlog #21).
- **Hedge demotion demotes true claims too, by design.** It fired once
  in the N=3 measurement, on a hedged formulation of a genuine
  thread-safety finding. "Hedged" does not imply "wrong", but a reviewer
  that hedges has not shown a violation, so the claim is a question
  (decided 2026-10-22, ADR-0002, "Hedge Check j6"). It stays visible:
  the verdict is APPROVED_WITH_OPEN_QUESTIONS, not a clean approval.
- **Both agents' thinking sometimes runs away.** In seven telemetry
  runs, 6 of 42 first attempts ran away (4 reviewer, 2 engineer), at
  temperature 0.7 and 0.05 alike. Uncapped, they filled any window.
  Both engineer runaways were a persona-versus-blocker loop (#20). The
  one reviewer runaway with a tail read as an open-ended search for
  more issues, not a visible loop. All six retries recovered. With
  `NUM_PREDICT` a runaway still costs 3-5 minutes (#19). Before the
  telemetry, at 16384, it caused one AGENT_FAILURE in the N=3 (e4d1b3).
  In the eleventh measurement, 0 of 20 round-1 first attempts ran away,
  against 4 of 20 round-2 reviewer first attempts: 3 with the candidate
  CRITIQUES section and 1 with v9's feedback. Their tails were
  open-ended re-checking. In the twelfth, the round-1 reviewer ran away
  on 2 of 10 first attempts, and in one sample (e52a94) its retry ran
  away too, the first retry on record that did not recover; the second
  retry did. Round 2: 2 of 10 with the v11 section, 1 of 10 with v9's
  feedback, with the same "let me also check" tail in both arms.
- **Retried rounds are a different mode.** The "Invalid JSON"
  correction makes the reviewer answer in 267-493 tokens with little or
  no thinking (`thinking_chars` 0 in 15cc3f). In the telemetry runs, 4
  of 21 reviewer rounds came from such retries; telemetry shows which.
  Score them separately; `eval_harness.round1 score` excludes them.
- **The output cap has a thin margin.** Finished reviewer replies reach
  10,097 tokens, ~18% under `NUM_PREDICT`. A legitimately longer reply
  would be cut and retried in the low-thinking mode.
- **Debates with reviewer blockers never converge.** Under j1 every
  archived debate ended at MAX_ROUNDS_EXCEEDED. j2 lets a blocker-free
  round converge, but 15 of the 16 records have reviewer blockers in
  every round, and nothing ends a debate early on a settled rejection
  (backlog #18).
- **Feedback anchors rather than tests,** and the live loop can undo
  retrieval's gains: in the pilot, engineer concerns reintroduced
  thread-safety blockers in round 3 after a clean round 1. That is why
  the measurements score round-1 output. In round 2 the reviewer mostly
  repeats itself: 39 of 41 round-2 blockers in the 15 archived debates
  that reached round 2 carried round-1 subjects, all 29 in the eleventh
  measurement's 6 pairs did, and 31 of 33 in the twelfth's 7 pairs; the
  other 2 restated a round-1 question.
- Diff-only review caps recall. Partially mitigated by the context pack;
  the pack only carries what the indexer harvests.
- Multi-file diffs only inject the FIRST file's layer. Queued (#8).
- Golden model fixtures are nondeterministic. Use `tests/` for
  pass/fail signals.
- Probe and bake-off measure the raw model through
  `eval_harness/raw_call.py`, with the settings their records were taken
  with: no schema validation, no hedge demotion, no `config.py` settings.
- The core.h fixture of header review 194320 and both probe logs is
  identified by date and content, not by hash: their records hold only
  a path (ADR-0001, reviewer validation).
- **The bridge fixture has two known bugs,** the race and the
  gate-and-freeze, and no exhaustive triage. Recall on it can only be
  measured against those two (ADR-0002, "Re-Triage of the Early Runs").

## Record inventory, as of 2026-10-26

Which committed records belong to which measurement, by id range
(UTC). Measurements after this date list their records in ADR-0002.

| Path | Contents |
|---|---|
| `repo_context.json` | Committed context pack for QtTune, built from the bridge fixture's base (`source_commit` `e0c4c31`, 2026-10-22: 35 files, 24 LLM purposes, 1 queued-connection call site; rebuilt 2026-10-23 to add blob ids). Reviewing a different diff needs an index of that diff's base; a debate warns when the diff's base blobs differ. repo_root field removed 2026-10-13 (local-path leak). Read by debate.py at runtime from next to retrieval.py, regardless of CWD. |
| `coach_artifacts/decision_debate_*.json` | Decision records. Nine archived: header review (194320), baseline (203917), v1 re-measurement (014257), feedback smoke (153541, see erratum caveat), live-loop control (170208), context-pack pilot (201540, unscored), and three scored context-pack runs (203802, 204845, 210548). Plus seven v5.2 telemetry runs on the bridge fixture, from 20261022, whose six scorable round 1s are the fifth measurement's arm 1: two at num_ctx 16384 (134539_3026b2, 140943_bbe168), three at 24576 (143424_1b11cc, 145342_743bc4, 153943_7a4809), and two at 24576 with num_predict 12288 (160429_15cc3f, 161800_5b3f1d). Records from 2026-10-10 on carry `prompt_fingerprint`, sampling settings, input hashes, layer, `agent_failures`; v5 records carry `repo_context_pack`; v5.2 records add the pack text and per-attempt `telemetry`. |
| `coach_artifacts/measurement_round1_*.json` | Round-1 measurement records (`metadata.mode` `round1_reviewer`): one reviewer round, no engineer, no merge decision. Same provenance fields as decision records. Forty on input fixture `docs/fixtures/qttune_bridge_refactor.diff`, and 70 on the corpus, whose inputs are `docs/fixtures/corpus/`: the baseline's 35 (`20261024_01*`, `20261024_02*`) the sixteenth measurement's fresh 35 (`20261024_03*`, `20261024_04*`), and the nineteenth's v14 sample: 70 corpus runs (`20261026_014403` to `_040210`) and 10 bridge runs (`20261026_012123` to `_014137`), plus its 3 pilot records (`20261026_011519`, `_011610`, `_011932`), which are not labeled or scored. The twentieth's v15 sample: 80 corpus runs (`20261026_152132` to `_174138`; 20 on `poll_override`) and 20 bridge runs (`20261026_174357` to `_181132`), plus its 3 pilot records (`20261026_151439`, `_151617`, `_151811`), not labeled or scored. The v6 baseline: 2026-10-22, 205145_5d2fc3 to 210647_dc4008. Arm H (v7): `20261022_22*`. Arm G (v8 / j3): `20261023_00*`. Arm G3 (v9 / j4): `20261023_01*`. |
| `coach_artifacts/measurement_round2_*.json` | Round-2 pair records (`metadata.mode` `round2_pair`): round 1 as `round_history`, the two round-2 reviewer replies under `outputs.round2_arms`. Twenty on the bridge fixture: ten from the eleventh measurement (v10), `20261023_03*` and `20261023_04*` (UTC), and ten from the twelfth (v11), `20261023_18*` and `20261023_19*`. Their round 1 also scores as round-1 samples. |
| `coach_artifacts/measurement_repair_*.json` | Repair-call records (`metadata.mode` `repair_pair`), one per source round-1 record: the offered items, the reply's repairs, each item's result and the call's telemetry. 33 from the seventeenth measurement (v12, `measurement_repair_round1_*`, `measurement_repair_round2_*`), and 5 each from the eighteenth's pilot and re-pilot (`measurement_repair_v13_*`, `measurement_repair_v13.1_*`). |
| `probe_logs/fp_*.json` | 5-run probe aggregates backing the FP-rate claims. |

## Backlog, full text as of 2026-10-26

The design notes behind each open item, kept when STATUS.md's backlog
was shortened.

Suggested order as of 2026-10-26 (judge j8 shipped; the repair route,
seventeenth and eighteenth measurements, closed; the round-1 quote
prompt, nineteenth, not shipped; cross-hunk linkage closed by its
ceiling; field writers in the pack, twentieth, not shipped), then
recall levers, one measurement each: the call-site caveat (the pack's call sites miss
`Qt::AutoConnection` ones), #8 per-file layer notes, #14 structured outputs, #19 early
runaway abort (its first question, whether the reviewer's runaways
repeat, needs no GPU), then a local-model bake-off on the corpus, then #18
early reject, then the rest.

Done items are removed (#1, #3, #4, #5, #9, #11, #12, #15 and #17 so far); their history
is in Current State, the ADRs and git. Numbers are not reused, so
references elsewhere stay valid.

- **#2 Judge granularity: split severity from resolution.** The minimal
   option shipped as judge j2 (2026-10-22): a round with no blockers
   converges as APPROVED_WITH_OPEN_QUESTIONS.
- **#6 Chained/escalated debates.** On MAX_ROUNDS_EXCEEDED, re-submit
   unresolved questions as a fresh debate. Depends on #2.
- **#7 Stable real-diff corpus: BASELINE DONE (2026-10-23).** Seven
   fixtures in `docs/fixtures/corpus/`, 33 labeled runs (Current State;
   ADR-0002, fourteenth measurement). Replayed offline (fifteenth).
   Fresh sample scored (sixteenth): linkage shipped as j8; no
   removed-line exception earned #21. The repair pass and its successor
   did not recover the removal-caused recall loss (seventeenth,
   eighteenth), and a round-1 prompt change recovered half the bar
   while costing the bridge race (nineteenth).
- **#8 Multi-file diff layer handling.** Inject a layer map keyed by
   file; `diff_reader.diff_paths` already lists every changed path.
- **#10 Codebase abstraction.** Move QtTune-specific bits behind config.
- **#13 Evidence-trail repair.** Done on 2026-10-23: QtTune's core.h at
    `e08b455` is committed as `docs/fixtures/qttune_core_e08b455.h`,
    and ADR-0001's timeout row is explained (the old probe could not
    count a timeout, but one would have ended the run). Still open:
    rerun the probe on that fixture with the fixed scoring. It would
    measure today's reviewer prompt, not v2, so it is folded into the
    corpus bake-off (suggested order) rather than run on its own.
- **#14 Client hardening.** Pass the JSON schema as Ollama's `format`
    (structured outputs). That changes how replies are sampled, so
    predict and measure it. The other half, routing the golden fixtures
    through the transcript builder, was done on 2026-10-23.
- **#16 Context budget and runaway output: settled (2026-10-22; its
    open thread moved to #19 on 2026-10-23).**
    Settled (Current State; ADR-0002, third follow-up and
    verification): the prompt is ~9.4K-10.2K tokens, ~83% of it the
    diff, so dropping the ~820-token pack is not worth it. `NUM_CTX`
    stays 24576, and `NUM_PREDICT` 12288 caps every attempt.
    - **The reviewer's runaways are #19's question now.** The one with
      a tail (15cc3f) read as an open-ended search for more issues, not
      a visible loop; a cycle longer than the 400-char tail cannot be
      ruled out. The engineer prompt conflict is #20.
    - **New data (eleventh measurement):** the round-2 reviewer ran away
      on 4 of 20 first attempts, and round 1 on 0 of 20. The tails were
      open-ended re-checking ("Let me also check..."), not repetition.
- **#18 Early-reject termination (design, not code).** Filed 2026-10-22
    from the 2026-10-21 STATUS note, with code review 2026-10-21 finding
    7 applied. Goal: end a debate as `CONVERGED_REJECT - BLOCKED` when
    the rejection is settled, instead of running to
    MAX_ROUNDS_EXCEEDED. Both options are judge-only, in
    adjudication.py, with no prompt change, and agent failures keep
    precedence.
    - *Option A:* both derived verdicts are `reject`.
    - *Option B:* a reviewer blocker and an engineer concern or question
      share an identifier token (`m_currentFrameCount`) and a
      failure-class term (race, starv, deadlock, leak, overflow,
      use-after-free). Record the matched pair for triage.

    Constraints:
    - **Round-1 agreement only.** From round 2 on, each agent reads the
      other's findings in REVISE ADDRESSING, and the records show echo.
      In 153541, the engineer's round-2 blockers restate the reviewer's
      round-1 blockers nearly verbatim. In ff958c, engineer concerns
      return as reviewer blockers in round 3. Later-round overlap would
      end debates on echoed claims, including echoed false positives.
      Neither option is free of false convergence.
    - **Option A alone does nothing in round 1.** The engineer had zero
      round-1 blockers in all 19 records with an engineer round 1 (the
      nine archived debates and the eleventh measurement's 10 samples),
      so only Option B can fire.
    - **#2 first: done (j2, 2026-10-22).** The engineer returned
      concerns in all 35 completed engineer rounds on record, so no
      debate could converge whatever the reviewer said. #2's minimal
      rule was the root fix. #18 only adds early exits for the 7 of 8
      manual reviews that ended with reviewer blockers. The eighth,
      header review 194320, had no blockers on either side; under j2 it
      converges in round 1. Option A and B's checks belong in
      `adjudication.convergence_verdict`.
    - **Verdict labels stay out of feedback.** Agents do not see each
      other's verdict text. Feedback carries the reviewer's blockers
      and the engineer's concerns and questions. The judge ignores
      labels, so adding them would add anchoring without information.
    - **Option C** (uphold-or-withdraw) was #11: since v11.1 the
      CRITIQUES section tells the reviewer that a checked blocker stands
      unless the code contradicts it.
- **#19 Stop looping replies early (filed 2026-10-22).** A runaway spends
    ~12K tokens and 3-5 minutes going in circles before `NUM_PREDICT`
    stops it. Stream the reply in agent_client.py and abort once the
    recent thinking repeats an earlier passage, then retry as usual.
    Most of a runaway's time would be saved. Watch for false positives
    on legitimately repetitive reasoning; the telemetry tails give test
    material. This catches the engineer's loops. It may miss the
    reviewer's runaway, which looked like an open-ended search rather
    than repetition. First question, moved here from #16 on 2026-10-23:
    do the reviewer's runaways repeat at all? A repetition measure over
    the whole thinking, or a tail longer than 400 chars, on the twelfth
    measurement's runaway attempts would settle it before any abort
    rule is built.
- **#20 Engineer prompt conflict (filed 2026-10-22; deferred).** Both engineer runaways on record (7a4809, 15cc3f) alternated
    between "argue for shipping velocity; correctness is the reviewer's
    job" and "a demonstrable violation is a blocker". Say what the
    engineer should do when it sees a correctness violation, e.g. report
    it as a concern for the reviewer. This is a prompt change: bump
    PROMPT_VERSION and measure per convention 6. The engineer did not run
    away in the eleventh measurement's 10 round-1 calls.
- **#21 Bridge fixture proposal mismatch (filed 2026-10-22).** The
    proposal text describes `e0c4c31` adding the LiveView feature; the
    fixture diff is its reverse and removes it (ADR-0002, fifth
    measurement). The text was kept through the eleventh measurement,
    so every run compares with every earlier one. Decide whether new
    fixture runs use a matching proposal, e.g. *"Revert
    e0c4c31: remove coalesced signal updates and the LiveView page"*.
    That breaks comparability with every earlier run, so treat it as a
    new baseline (predict, then measure). The stable corpus (#7) should
    take its proposal text from the diff's actual direction.

Deliberately deferred: MAX_DEBATE_ROUNDS / loop-shape tuning: #2
supersedes.
