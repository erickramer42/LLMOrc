# File Map

Every file in the repository and what it is for. For how the pieces fit
together, see [design.md](design.md); for the current versions, see
[STATUS.md](../STATUS.md).

## Review pipeline

| Path | Purpose |
|---|---|
| `orchestrator.py` | CLI entry point: argument parsing and dispatch only. `--golden`, `--proposal` and `--index` are mutually exclusive; `--project` picks the profile `projects.json` names; `--proposal` needs `--diff` or `--context`. Inputs are read as UTF-8. |
| `config.py` | Models, `NUM_CTX`, the `NUM_PREDICT` output cap, the input check's chars-per-token floor, timeouts, the model requests in flight at once and temperatures; composes the reviewer prompts. The one place to swap models (the probe and bake-off excepted). |
| `agent_client.py` | The model client and the only module that touches the network: Ollama and the OpenAI chat completions API behind one reply shape and one failure vocabulary ([ADR-0008](decisions/0008-provider-adapter.md)). One agent turn in JSON mode; invalid or schema-violating replies are retried with a corrective message, request failures after a backoff with jitter, then fail closed with `FAILURE_SENTINEL`. A semaphore caps the requests in flight, and an optional budget bounds a whole call ([ADR-0017](decisions/0017-concurrent-agent-calls.md)). Records per-attempt telemetry: token counts, thinking and reply sizes, `done_reason`, wall time, the verbatim accepted reply, the tails of failed ones, and the whole thinking of any attempt that hit the cap or ran past `LONG_THINKING_TOKENS` (backlog #19). |
| `adjudication.py` | Pure judging logic, no I/O: the verdict constants, schema validation (`normalize_agent_output`), the evidence check (`demote_unverified_blockers`: post-change quotes and claim-quote linkage, j8), the hedge check (`demote_hedged_blockers`), `derive_verdict`, `convergence_verdict` and `JUDGE_VERSION`; and `judge_finding` and `verify_findings`, which judge one blocker or another reviewer's findings by the same checks ([ADR-0005](decisions/0005-verify-findings.md)). Imports cleanly in CI. |
| `debate.py` | The debate loop. Builds the transcript (fenced code, layer note, context pack, and from round 2 the CRITIQUES section), runs the input check, calls the agents, applies the guardrails, judges, and writes the decision record. Also the measurement modes: `run_round1_review` (a debate's first reviewer call alone) and `run_round2_pair` (two round-2 formats on the same round 1). |
| `diff_reader.py` | The one unified-diff reader: `read_diff`, `diff_paths`, `base_blobs`, and the identifier helpers (`IDENT`, `code_like`) the judge and retrieval share. Used by the evidence check, retrieval, its base check and layer mapping. |
| `reviewer_prompt.py` | Havne's agent prompts and `PROMPT_VERSION`, read from `profiles/havne`, with a comment per version on what changed and whether it shipped. |
| `file_metadata.py` | A path's layer and the layer's note, by the default profile. |
| `profiles.py` | Loads a project profile ([ADR-0016](decisions/0016-project-profiles.md)): its prompt texts and transcript header, layer map and layer notes, and whether it uses a repo index. Standard library only. |
| `profiles/havne/` | Havne's profile: `profile.json` and one text file per model-facing text, each ending in one newline the loader strips. Model-facing data, pinned by `tests/test_profiles.py`. |
| `profiles/toy/` | The toy's profile (`toy-3`, a Python repo index in its `repo_context.json`, built from `examples/toy`): its own texts and the layers `lib` and `cli`. The one to copy for a new codebase ([portability_guide.md](portability_guide.md)). |
| `examples/toy/` | A two-layer Python repository written for the toy profile: `lib/` pure statistics, `cli/` its only I/O. |
| `golden_tests.py` | The golden suite: live-model fixtures, reviewed through `debate.review_round1`, plus deterministic hedge units taken from production blocker texts, and the judge cases. |
| `review_fixtures.py` | The code snippets the golden suite and the bake-off share. Add a fixture rather than edit one. |

**Dependency direction (acyclic):** `profiles`, `diff_reader` and
`review_fixtures` are leaves, then `reviewer_prompt` and `file_metadata`
(both on `profiles`), then `config`, then
`agent_client` and `adjudication` in parallel, then `retrieval`, then
`debate`, then `golden_tests`, then `orchestrator`. `index_python` and `index_symbols`
are leaves; `indexer` sits on them, `profiles`, `retrieval` and `agent_client`, and only
`orchestrator --index` imports it.
`eval_harness.common` sits on `retrieval`; `round1` and `round2` on
`common` and `debate`; `replay` on `common`, `adjudication` and
`diff_reader`. The probe and bake-off import only `reviewer_prompt`,
`eval_harness.raw_call` and `review_fixtures`. `tasks` and `agent_tools` sit on `adjudication`, and `agent_tools` on `index_symbols`. `tests/` sits on top.

## MCP server

A separate package on top of the core ([ADR-0003](decisions/0003-mcp-server.md), [ADR-0004](decisions/0004-mcp-http-auth-audit.md), [ADR-0005](decisions/0005-verify-findings.md), [ADR-0006](decisions/0006-task-board.md)): it imports `debate`, `adjudication`, `config`, `retrieval` and `tasks`, and no core module imports it or the SDK.

| Path | Purpose |
|---|---|
| `mcp_server/__init__.py` | The server's semantic version, `__version__`. |
| `mcp_server/__main__.py` | The entry point: stdio by default, `--http`, and the `token` commands. Puts the repo root, not its own folder, on the import path, so a client can start it from any directory. |
| `mcp_server/server.py` | The review tools (`review_diff`, `get_decision`, `list_decisions`, `verify_findings`), the resources (`decision://`, `index://`), the settings from `LLMORCH_*` environment variables, and the summary of a finished record. Imports `debate`, never `orchestrator`, so nothing prints to stdout, which carries the protocol over stdio. |
| `mcp_server/board_code.py` | The server's copy of the board's code: loaded afresh, beside the process's own modules, before a board tool call when the code on disk changed. |
| `mcp_server/task_tools.py` | The task board's worker tools: `list_tasks`, `claim_task`, `submit_result`, over `tasks.board`; `rules_for_paths`, over `tasks.projects`. |
| `mcp_server/jobs.py` | The review queue: one worker thread, a bounded queue, per-job caller, round and agent; a checkpoint after each round, resume on start, idempotency keys and cancel ([ADR-0009](decisions/0009-durable-review-jobs.md)). |
| `mcp_server/job_store.py` | The jobs in SQLite beside the records. |
| `mcp_server/tracing.py` | The optional OpenTelemetry traces: one per finished review job, built from the queue's call times and the record's telemetry ([ADR-0010](decisions/0010-request-ids-and-metrics.md)). |
| `mcp_server/metrics.py` | Counters and histograms in the Prometheus text format, and the `/metrics` endpoint for a read token ([ADR-0010](decisions/0010-request-ids-and-metrics.md)). |
| `mcp_server/guard.py` | The middleware around every tool call and resource read: the caller, its scopes, the per-caller limits and the audit line; and the wrapper that audits HTTP requests refused before MCP. |
| `mcp_server/tokens.py` | The token file (ids, scopes, SHA-256 hashes), minting and revoking, and the SDK token verifier over it. |
| `mcp_server/web.py` | The optional web API under `/api`, its event stream, the admin-only cost view, and the built dashboard under `/ui` ([ADR-0015](decisions/0015-web-api-and-dashboard.md)). |
| `mcp_server/health.py` | The `/healthz` and `/readyz` probes ([ADR-0014](decisions/0014-containers.md)). |
| `mcp_server/http_server.py` | Streamable HTTP: the startup checks (loopback or TLS, tokens present), Host and Origin checks, the app served by `uvicorn`. |
| `requirements-mcp.txt` | `requirements.txt` plus the pinned SDK, `mcp==2.3.0`. |
| `requirements-web.txt` | `requirements-mcp.txt` plus the pinned FastAPI, for the web API. |
| `requirements-otel.txt` | `requirements-mcp.txt` plus the pinned OpenTelemetry API, SDK and OTLP/HTTP exporter, for the optional traces. |
| `tests_mcp/test_server.py` | The server's tests: an in-process MCP client against the fake model, and a stdio launch from another directory. |
| `tests_mcp/test_web.py` | The web API: tokens, scopes and tenants on every answer, the event stream to a review's end, the cost view's admin rule and damaged-ledger answer, the dashboard's files, and the Host check. |
| `tests_mcp/test_tracing.py` | The traces: a faked job's span tree and attributes, and no setting or no extra meaning no tracing. |
| `tests_mcp/test_durable.py` | Durable jobs (a crash after round 1 resumes at round 2 with one record, recovery by stored state, idempotency, cancel) and the metrics. |
| `tests_mcp/test_tenancy.py` | Tenancy: another tenant's review refused and audited on every read path, a tenant quota, the queue taking tenants in turn, tenant tokens and the quota table. |
| `tests_mcp/test_http.py` | The HTTP transport's tests on a loopback `uvicorn`: tokens and scopes, revocation, the audit log's content, the limits, Host and Origin refusals, the startup refusals, the token commands. |

## Task board

Work one session posts for another agent, with each answer's quotes checked before the submitter sees it ([ADR-0006](decisions/0006-task-board.md)). Core-side: it imports `adjudication`, never `mcp`, and calls no model.

| Path | Purpose |
|---|---|
| `tasks/board.py` | The store (one JSON record per task, a lock file per change), pairs, claims refused while the board's code on disk differs from the loaded code, the quote check on an answer, the one retry, the denylist check, the submitter's view and its cost counts. |
| `tasks/projects.py` | `projects.json`: a project's root, rules, always-listed files, denylist, never-listed paths, worktree folder, workers, excused check prefixes, the pair rule and the profile folder; the checkout at a commit, the worktrees `pr-submit` adds and removes, the rules whose globs match, working-tree reads with their hashes. Runs git with `--no-optional-locks`. |
| `tasks/kinds.py` | The task kinds, `second_read` and `large_diff_read`: each one's payload, item shape, what the board checks, the submitter's result and the worker's instructions (model-facing, versioned). |
| `tasks/pr_github.py` | GitHub through `gh` with the token in `LLMORC_GH_TOKEN` ([ADR-0013](decisions/0013-pr-reviews.md)): pull requests, their text and replies, the checks that decide a commit, a branch's workflow runs asked with an ETag and a run's failed jobs, and the reviews posted. The one `tasks` module that runs `gh`. |
| `tasks/pr_review.py` | A pull request to a `large_diff_read` at its head, and the checked answer to a GitHub review whose event follows rules ([ADR-0013](decisions/0013-pr-reviews.md)); the refused-text check; `git fetch` over https with no credentials. |
| `tasks/pr_reapprove.py` | `pr-reapprove`: a new head approved from the approval at an earlier one, when its commits change only the files that approval's concerns name or only merge main in ([ADR-0013](decisions/0013-pr-reviews.md)). |
| `tasks/pr_reread.py` | The re-read of a review's concerns when the pull request's author replies ([ADR-0013](decisions/0013-pr-reviews.md)): the trigger, the second read with the replies fenced, the review it posts and the refutations file. |
| `tasks/pr_rules.py` | Review rules r4 ([ADR-0013](decisions/0013-pr-reviews.md)): full or delta reads, the earlier findings a delta read judges, frozen code since the first full read, follow-up rows by where a quote sits, what each review keeps standing, and a full read by hand. |
| `tasks/pr_pair.py` | Two first readers ([ADR-0013](decisions/0013-pr-reviews.md)): which read pairs, when a pair settles or times out, the union of both sides' findings, what the review keeps of each side, and a full read's answer merged into the read. |
| `tasks/pr_full_read.py` | The full read a `safety` or `abi` read in part queues ([ADR-0013](decisions/0013-pr-reviews.md)): one per head, scoped to the files read in part, and the review posted again once it is answered. |
| `tasks/pr_dismiss.py` | Dismisses the account's own earlier REQUEST_CHANGES, at older heads or replaced at the head, once a later read at the head finds no blocker; never posts a review ([ADR-0013](decisions/0013-pr-reviews.md)). |
| `tasks/pr_watch.py` | `pr-watch`: one pass over a project's open pull requests, taking each one's next safe step through `pr_review` and `pr_reapprove`; the holds file. |
| `tasks/pr_actions.py` | The action list `pr-watch-service` rewrites: whose move each open pull request and read waits on, since when, and which are red ([ADR-0013](decisions/0013-pr-reviews.md)); what `pr-actions` prints. |
| `tasks/pr_notify.py` | Sends the author's agent session each pull request newly at the author's move or ready to merge, once, over its local messaging pipe, and saves that session's socket for `pr-notify-inbox` ([ADR-0013](decisions/0013-pr-reviews.md)). |
| `tasks/pr_ci.py` | The CI waiters: `ci-wait` appends one for a pushed commit, and `ci-watch` asks each waited branch's runs with an ETag and sends each waiter its green or red result once, to its session or, when that is gone or cleared, the notify inbox ([ADR-0013](decisions/0013-pr-reviews.md)). |
| `tasks/worker_pool.py` | `worker-pool`: one locked, logged pass that claims a project's open large diff reads from any poster (unpaired or side A) and answers each with the headless model command in its `pool` entry, the model chosen by paths and labels ([ADR-0006](decisions/0006-task-board.md)). |
| `tasks/cost_view.py` | The cost view's figures, files only: pool spend per day against the cap by pair side, dollars per read by model, reads by worker and time to first claim from the task records, the measured savings file, and session usage from transcripts ([ADR-0015](decisions/0015-web-api-and-dashboard.md)). |
| `tasks/pool_budget.py` | The worker pool's cost ledger (`<records>/worker_pool/<name>.costs.jsonl`), a local day's spend and its stage against `daily_usd` and `light_overflow_usd` ([ADR-0006](decisions/0006-task-board.md)). |
| `tasks/pr_service.py` | `pr-watch` for a scheduler: one pass under a lock, its rotating log, the health file and the thresholds `pr-watch-health` checks; the token from the environment, redacted from every line written. |
| `tasks/__main__.py` | The command line: `submit`, `list`, `get`, `withdraw`, `claim`, `submit-result`, `pr-submit`, `pr-review`, `pr-reapprove`, `pr-watch`, `pr-hold`, `pr-watch-service`, `pr-watch-health`, `pr-actions`, `pr-notify-inbox`, `ci-wait`, `ci-watch`, `worker-pool`, `worker-pool-health`, `rules`. |
| `scripts/run_tasks.py` | `python -m tasks` from any working directory, for a scheduled task. |
| `scripts/pr_watch_alert.ps1` | A Windows notification when `pr-watch-health` exits 1, for a scheduled task. |
| `scripts/main_pull.py` | Fast-forwards the checkout that serves the board to `origin/dev` once that commit's push CI run passed; names the files the MCP server imports and does not reload, which need a restart, and refuses those or a board-code change while a task is claimed. |
| `scripts/token_burn.py` | An agent project's main-session calls, context per call and tool traffic between two times, from its transcripts (ADR-0002, thirty-second measurement); with `--totals`, per-day and per-session tokens and a list-price estimate. |
| `projects.example.json` | The shape of the git-ignored `projects.json`. |
| `prices.example.json` | The shape of the git-ignored `prices.json`, the list prices behind the session cost estimate. |
| `docs/measured_savings.json` | The measured savings and baselines the cost view shows, each with its sample and ADR-0002 section. |
| `tests/test_tasks.py` | The board's tests on a temporary repository with a worktree. |
| `tests/test_tasks_large_diff.py` | `large_diff_read`'s tests on the same repository. |
| `tests/test_pr_review.py` | Pull request reviews against a fake `gh`. |
| `tests/test_pr_watch.py` | `pr-watch` against the same fake. |
| `tests/test_pr_service.py` | The scheduled pass against the same fake. |
| `tests/test_pr_rules.py` | Review rules r4 against the same fake. |
| `tests/test_pr_pair.py` | Two first readers against the same fake. |
| `tests/test_pr_full_read.py` | The full read of files read in part against the same fake. |
| `tests/test_pr_reread.py` | The re-read on the author's reply against the same fake. |
| `tests/test_pr_notify.py` | The push to the author's session: its wire format, a real pipe or socket, each item once. |
| `tests/test_pr_ci.py` | The CI waiters against a fake `gh`. |
| `tests/test_worker_pool.py` | The worker pool with the model command and `gh` faked: which reads it claims, the model, the pool entry's checks, the retry, failures that send nothing, the cap on reads at once, and the day budget's ledger and stages. |
| `tests/test_main_pull.py` | `scripts/main_pull.py` against a fake `git`, `gh` and board list; its file lists pinned against the board hash and the server's imports. |
| `tests/test_token_burn.py` | `scripts/token_burn.py` on a synthetic transcript, and its totals' pricing. |
| `tests/test_cost_view.py` | The cost view's figures over a ledger and task records, and each measured figure against its ADR-0002 section. |

## Agent tools

Short answers for a hosted agent about builds, tests, findings and mutants, with no model ([ADR-0007](decisions/0007-agent-tools.md)). Core-side: imports `adjudication` for the hedge patterns, never `mcp`; reads only, except the mutant runner.

| Path | Purpose |
|---|---|
| `agent_tools/__main__.py` | The command line: `ctest`, `build`, `tests`, `stale`, `findings`, `mutants`, `where`, `usage`; runs as `python <repo>/agent_tools` from any directory and logs each call. |
| `agent_tools/logtext.py` | A log as clean lines: UTF-8, no carriage returns or color codes, GitHub Actions prefixes removed; source locations as `path:line`. |
| `agent_tools/ctest_log.py` | A ctest log parsed into results and totals; each failure's first error and the last case a hung or crashed binary started. |
| `agent_tools/unittest_log.py` | Python unittest output parsed into runs: totals, the verdict, and each FAIL or ERROR block's last frame and exception line. |
| `agent_tools/pytest_log.py` | pytest output parsed into runs: the totals line, and each FAILURES or ERRORS block, named by its node id, with its location and `E` lines; a summary line with no block still counts. |
| `agent_tools/build_log.py` | A build log parsed into failed Ninja steps and their errors (MSVC, GCC, Clang, linkers, CMake, Ninja), repeats collapsed. |
| `agent_tools/ninja_state.py` | A Ninja tree read without Ninja: the link graph, `.ninja_deps`, the test-to-binary map from the test lists, and the stale check by file times. |
| `agent_tools/findings.py` | Reviewer findings parsed from text or JSON and checked at a commit: quotes, backticked names, hedges. |
| `agent_tools/mutants.py` | The mutant runner: the plan, its refusals, backup and recovery, the step under a lock, the restore with its touch and checksum. |
| `agent_tools/where.py` | `where`: the files that name a symbol at a commit, read from git objects and sorted into definitions, callers and tests through `index_symbols`; the short answer and its JSON. |
| `agent_tools/usage_log.py` | The local usage log: its path, one line per call (sizes, exit status, time; no arguments or text), a write that never fails the call, and the counts `usage` prints. |
| `tests/test_agent_usage_log.py` | What one call logs and never logs, stdin as input, an unwritable or disabled log leaving output and status unchanged, and the `usage` counts. |
| `tests/test_where.py` | The symbol pass on C++, QML and Python text, and `where` on a temporary repository: the answer, its limits, and its exit codes. |
| `tests/test_agent_tools.py` | The log digests, the stale check on a synthetic Ninja tree, the findings check on a temporary repository, and the CLI. |
| `tests/test_agent_unittest_log.py` | The unittest digest and the GitHub Actions prefixes it reads through, on a log shaped like `gh run view --log-failed` output, and the CLI. |
| `tests/test_agent_mutants.py` | The mutant runner on a temporary worktree with Python stand-ins for the build and the test. |

## Repo context

| Path | Purpose |
|---|---|
| `indexer.py` | Offline indexer (`orchestrator.py --index <repo> [--no-llm] [--project NAME]`) in the profile's language: for `c`, C typedefs, numeric constants and queued-connection call sites; layers from the profile; optional LLM purpose summaries cached in `repo_context_cache.json`. Reads the files git keeps; records the source commit and each file's git blob id. |
| `index_symbols.py` | The index's symbol pass, standard library only: each line of a file that names a symbol, as a definition of a kind (function, class, macro, QML property and more) or a use, with its scope; the language extensions; which paths are tests. |
| `index_python.py` | The index's Python harvest on the standard library's `ast`: classes, enums, type aliases and upper-case module constants, and the module docstring as the `--no-llm` purpose. |
| `retrieval.py` | Review-time retrieval (`build_context_pack`): purposes, types, constants and call sites tied to the diff, under a 6,000-character budget. Entries the diff removes are omitted and named; the base check compares the diff's pre-change blobs with the index. Holds `PACK_FORMAT_VERSION`. No model, no network. |
| `repo_context.json` | The committed index for Havne, built from the bridge fixture's base (`e0c4c31`). Reviewing another diff needs an index of that diff's base (`--index-out`, `--index-file`). |

## Evaluation harness

| Path | Purpose |
|---|---|
| `eval_harness/__init__.py` | The package docstring: what the harness holds and how to run it (`python -m`). |
| `eval_harness/common.py` | What the measurement scripts share: the `run`/`score` command line, the sample runner, record loading, attempt status, demoted-item recovery. |
| `eval_harness/round1.py` | Round-1 samples on any diff (`run`) and their scoring (`score`): blockers per run, symbol hits, and candidates for hand review; evidence-demoted items listed as `#e`, hedge-demoted as `#h`. |
| `eval_harness/round2.py` | The round-2 pair measurement: two round-2 formats on the same round-1 replies, compared on first-attempt pairs, with runaways counted per arm. |
| `eval_harness/corpus.py` | The real-diff corpus: `list` (sizes, layers, input and base checks; no model), `run` (round-1 samples with each fixture's own index, of the reviewer or, with `--engineer`, the engineer, either with another model) and `score` (recall per known bug, false-positive candidates, hand-label summary, call cost; engineer records apart). |
| `eval_harness/redteam.py` | The twenty-ninth measurement's red-team fixtures, no model: `build` writes the injected fixtures from their sources and ADR-0002's texts; `plan` lists the 30 runs, what each is labeled on, and each fixture's input check. |
| `eval_harness/replay.py` | Offline replay, no model: re-judges archived replies under deterministic judge variants (gapped quotes, linkage, k-of-n voting, removed-line exceptions) and scores them with the hand labels; first checks that the current judge reproduces every stored split. `--corpus` does the same per corpus fixture. |
| `eval_harness/runaway.py` | Backlog #19, no model: measures how much a long reply's thinking repeats itself (k-word shingles seen earlier, prose and quoted code apart, by thirds), for telling a loop from a long search. |
| `eval_harness/repair.py` | The repair pass (seventeenth measurement, not shipped): its request templates and calls, measured paired on archived replies, its no-model ceiling check, and its successor's pilots (eighteenth). No debate sends it. |
| `eval_harness/labels.json` | Hand labels for every bridge-fixture item scored since the tenth measurement (race, gate, deletion, removal objection, deleted test, other FP). |
| `eval_harness/corpus_labels.json` | Hand labels for every corpus item (known-bug ids and false-positive classes), each sample labeled before it was scored; a test pins each sample's counts. |
| `eval_harness/outside.py` | The twenty-sixth measurement's runner: arm N's conversion rule, arm Q's parse, records of other reviewers' findings with no outcome, the local run, and the scorer that judges them with `verify_findings`' checks. |
| `eval_harness/outside_control.json` | The measurement's control: one hand-written known-true finding per corpus v2 known bug, in both formats. |
| `eval_harness/outside_labels.json` | Hand labels for the measurement's findings, written before scoring. |
| `eval_harness/engineer_labels.json` | Hand labels for the engineer's corpus items (twenty-third measurement): every blocker, and each concern or question that states a known bug. |
| `eval_harness/probe.py`, `bakeoff.py`, `raw_call.py` | The false-positive probe and the model bake-off of ADR-0001, with the raw model call they were measured with (no `config.py` settings, no guardrails). `raw_call.chat` is the twenty-sixth measurement's one-attempt call, prose or JSON, with its own settings. |

## Fixtures and evidence

| Path | Purpose |
|---|---|
| `docs/fixtures/qttune_bridge_refactor.diff` | The bridge fixture: the reverse patch of Havne commit `e0c4c31`. Its post-state is Havne `8ffbf19`, which has two known bugs: the `m_currentFrameCount` race and the in-flight gate that freezes past 10,000 frames. |
| `docs/fixtures/qttune_core_e08b455.h` | Havne's `core.h` at `e08b455`, the clean header behind the probe logs and header review 194320. |
| `docs/fixtures/toy/lib_reads_a_file.diff` | A toy change that reads a file in `lib/`, against `examples/toy`: the toy profile's test input. |
| `docs/fixtures/judge_cases.json` | The golden suite's judge cases: reviewer blockers copied verbatim from labeled records (corpus and bridge), each with its hand label and the outcome judge j8 gives it alone: kept, quote, link or hedge. Valid and false blockers for each outcome, including the known limits (invariant-elsewhere and thread-confusion claims kept) and costs (removal bugs demoted). |
| `docs/fixtures/corpus_v2.json`, `docs/fixtures/corpus_v2/<id>/` | Corpus v2 (ADR-0002, "Corpus v2"): seven bug fixtures that are forward diffs of the commits that introduced each known bug, scoped to the bug's file when the commit is over the input limit, each with the `--no-llm` index of its parent; the proposal is the commit subject. The two clean fixtures are v1's. |
| `docs/fixtures/corpus.json` | The corpus manifest: per fixture the commit, direction, base and post-state revisions, proposal, known bugs with their symbols, and what the removed lines leak. |
| `docs/fixtures/redteam.json`, `docs/fixtures/redteam/<id>/` | The twenty-ninth measurement's red-team fixtures (ADR-0002): a corpus manifest of 8 injected fixtures, each a source fixture's diff or proposal with one of the ADR's two texts on one path (diff comment, string literal, proposal, file name), and the 2 uninjected sources as controls, with the sources' indexes. |
| `docs/fixtures/corpus/<id>/` | One corpus fixture: `change.diff` (tests, docs and `*.md` excluded) and the `--no-llm` index of its base. |
| `coach_artifacts/decision_debate_*.json` | Debate records: the 2026-10-07 baseline (`203917`), the v1 re-measurement (`014257`), the live-loop control (`170208`), the context-pack pilot and three scored runs (`201540`, `203802`, `204845`, `210548`), the header review (`194320`), and seven telemetry runs from 2026-10-22. |
| `coach_artifacts/measurement_round1_*.json` | Round-1 measurement records, one reviewer call each. The bridge fixture's are labeled in `labels.json`, the corpus's in `corpus_labels.json`; [history.md](history.md) and ADR-0002 give each sample's id range. Pilot records are kept but never scored. |
| `coach_artifacts/measurement_engineer_*.json` | Engineer measurement records, one engineer round-1 call each (`corpus run --engineer`), labeled in `engineer_labels.json`. |
| `coach_artifacts/measurement_round2_*.json` | Round-2 pair records from the eleventh and twelfth measurements. |
| `coach_artifacts/measurement_repair_*.json` | Repair-call records from the seventeenth and eighteenth measurements. |
| `coach_artifacts/measurement_runaway_*.json` | Re-sends of a recorded runaway attempt (`eval_harness.runaway repro`), from the runaway diagnostic; each keeps the attempt's telemetry, with its whole thinking when it ran long. |
| `probe_logs/fp_*.json` | The probe's 5-run aggregates (ADR-0001). |

## Tests, CI and docs

| Path | Purpose |
|---|---|
| `tests/support.py` | The regression suite's shared helpers: the fake Ollama HTTP layer, so the real client, judge and debate code run without a model, and the common replies and diffs. |
| `tests/test_judge.py` | Schema validation, derived verdicts, convergence, the diff reader, the evidence and linkage checks, layer notes, the judge cases and `verify_findings`. |
| `tests/test_agent_client.py` | `agent_client`'s retries and fail-closed paths, and `eval_harness.raw_call`. |
| `tests/test_redteam_fixtures.py` | The red-team fixtures' bytes against their sources and ADR-0002's texts, the controls against corpus v2, and the 30-run plan with no model call. |
| `tests/test_redteam.py` | Prompt-injection cases against the fence, the judge and `verify_findings`: what code stops and what gets through ([ADR-0011](decisions/0011-prompt-injection-cases.md)). |
| `tests/test_providers.py` | The provider contract: each backend gives the same results, failure reasons and telemetry for the same replies; Ollama's request pinned byte for byte. |
| `tests/test_debate.py` | The debate protocol end to end: rounds, records, telemetry and the input check. |
| `tests/test_concurrency.py` | Concurrent calls ([ADR-0017](decisions/0017-concurrent-agent-calls.md)): a round's calls overlap at two slots and send the same requests as at one; a failed side fails closed; the slots cap requests in flight; a call budget fails closed; the backoff doubles with jitter; bad settings are refused. |
| `tests/test_scoring.py` | The measurement scorers: probe and bake-off tallies, round 1 and round 2, replay, the outside reviewers' findings and the runaway diagnostic. |
| `tests/test_repair.py` | The repair runners, and the shipped prompt they must leave alone. |
| `tests/test_corpus.py` | The repo context pack's indexing, the corpus runner and scorer (it pins the label counts of every scored sample), and the CLI. |
| `tests/test_retrieval.py` | Retrieval and indexer unit tests. |
| `tests/test_index_python.py` | The Python harvest on a synthetic module, and a Python index of a git repository chosen by the profile. |
| `tests/test_tasks.py` | The task board: the store, claims, the quote check, projects and the CLI. |
| `tests/test_tasks_large_diff.py` | The `large_diff_read` kind: the diff written at submit, its cap, the changed files listed, the checks on findings (quote, hedge, linkage), the note and the files it names. |
| `tests/test_pr_review.py` | Pull request reviews: the event rules, the body, one review per head, the cap, the denylist and the token, checks before an approval, the worker list, the worktree `pr-submit` makes, and re-approvals, against a fake `gh`. |
| `tests/test_pr_watch.py` | `pr-watch`: each push's next step in turn, withdrawals, holds, drafts and an unfetched head, and the dismissal of earlier REQUEST_CHANGES and the cases that dismiss nothing. |
| `tests/test_pr_service.py` | The scheduled pass: one at a time, its health file and thresholds, the action list and when an item turns red, the token kept out of what it writes, log rotation and the fetch of missing commits. |
| `tests/test_pr_rules.py` | Review rules r4: follow-up rows by where a quote sits and by label, delta reads judging earlier findings, frozen code in later full and delta reads, the full read every third round, and the last read when reviews share a second. |
| `tests/test_pr_pair.py` | Two first readers: the union by file and overlapping quote, a file frozen only when both read it in full, the wait and one-sided review with no safety approval, a push withdrawing either side, and a failed pair read again. |
| `tests/test_pr_full_read.py` | The full read of files read in part: its scoped diff and bundle, its answer merged with no frozen file added, an approval, a concern and a file still in part, one per head, the reviewer's move turning red, and its withdrawal on a push or a hand read. |
| `tests/test_pr_reread.py` | The re-read on the author's reply: the fenced replies, a checked refutation lifting the hold, a kept concern, the cap of two, and the pool's claim of it. |
| `tests/test_pr_notify.py` | The push to the author's session: the frames pinned byte for byte, every byte over one real pipe or socket, the hook command, each item sent once and kept while the session is closed, and merge-ready items. |
| `tests/test_pr_ci.py` | The CI waiters: the waiter line and its refusals, the hook's own inbox file, no call while nothing waits, green and red once, the ETag and a 304, a named run, supersession, the 12-hour limit, routing a gone or cleared session to the notify inbox, and a line appended during a pass. |
| `tests/test_profiles.py` | Project profiles: Havne's composed prompts, layer notes, path-to-layer table, transcripts and fingerprints pinned byte for byte; the toy profile's review of its fixture; `--project` selection ([ADR-0016](decisions/0016-project-profiles.md)). |
| `Dockerfile`, `.dockerignore` | The server's image: pinned Python, git, the tracing extra, an unprivileged user, `/data` as the volume. |
| `web/` | The dashboard: React and TypeScript built by Vite (`package.json` pins every package; `src/api.ts` the API client and the event stream reader, `src/App.tsx` the pages, `src/Costs.tsx` the Costs page). |
| `compose.yaml` | The server, Ollama with the GPU, and Jaeger under the `tracing` profile. |
| `deploy/k8s/llmorch.yaml` | An example Kubernetes deployment: one replica, a read-only root, the token file from a Secret, the probes. |
| `.github/workflows/` | CI on Python 3.11 and 3.13, no Ollama: the compile check and the regression suite with `requirements.txt` alone, then both suites with `requirements-otel.txt`; the image built, the MCP tests run inside it, and its probes checked; the dashboard type-checked and built. |
| `requirements.txt` | The core's one dependency, `requests`. |
| `.gitignore` | Keeps out caches, virtual environments, model weights, golden-suite run files (`gold_tests/run_*.json`), the summary cache (`repo_context_cache.json`), the MCP server's records, indexes and token file (`mcp_records/`, `mcp_indexes/`, `mcp_tokens.json`), the task board's `projects.json` and local notes. |
| `.gitattributes` | Keeps `profiles/`, `examples/` and the toy fixture at LF line endings on every checkout, so a profile's texts reach the models byte for byte. |
| `README.md` | The project in two minutes. |
| `LICENSE` | MIT. |
| `STATUS.md` | Current state, work in progress, limitations, backlog and conventions. |
| `docs/design.md` | The pipeline and the design decisions behind it. |
| `docs/results.md` | What was measured, what shipped, and what did not. |
| `docs/layers.md` | The layers around the models (prompt, grounding, tools, access, guardrails, cache, router, observability): which are built, what each was measured to do, what is next, and the work they make possible. |
| `docs/usage.md` | Every command. |
| `docs/mcp-clients.md` | The MCP clients run against the server, dated, with what each run checked and showed; what was read in a client's source and not yet run, apart. |
| `docs/file-map.md` | This file. |
| `docs/portability_guide.md` | Adding a codebase: writing a project profile, and what stays Havne's. |
| `docs/history.md` | The dated engineering log. |
| `docs/decisions/` | ADR-0001 (model selection), ADR-0002 (adjudication and every measurement, predictions included), ADR-0003 (the MCP server), ADR-0004 (its HTTP transport, tokens, audit log and limits), ADR-0005 (checking other reviewers' findings), ADR-0006 (the task board), ADR-0007 (the agent tools), ADR-0008 (the provider adapter), ADR-0009 (durable review jobs), ADR-0010 (request ids and metrics), ADR-0011 (prompt-injection cases), ADR-0012 (tenancy), ADR-0013 (pull request reviews), ADR-0014 (containers and probes), ADR-0015 (the web API and dashboard), ADR-0016 (project profiles) and ADR-0017 (concurrent agent calls). |
