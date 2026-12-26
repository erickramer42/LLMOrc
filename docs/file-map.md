# File Map

What each folder and module is for. The modules from `orchestrator.py` to `repo_context.json`
below live in `llmorch/`; the root `orchestrator.py` is a thin entry that runs `llmorch/orchestrator.py`.
Each module's docstring says its boundary; [design.md](design.md) says how the pieces fit.

| Path | Purpose |
|---|---|
| `orchestrator.py` | The review CLI: argument parsing and dispatch only |
| `config.py` | Models, `NUM_CTX`, the output cap, timeouts, temperatures; the one place to swap models |
| `agent_client.py` | The model client (Ollama and OpenAI-compatible) and the only core module that touches the network; fails closed |
| `gpu_guard.py`, `gpu_run.py`, `gpu_task.py` | The GPU quiet-window guard and the frame of a live-model command: wait by day, stop at the cap, unload the models at the end, and hold the project's tribunal worker task off while a measurement has the GPU ([ADR-0088](decisions/review-pipeline.md)) |
| `adjudication.py`, `diff_input.py` | The pure judge: schema, evidence, linkage and hedge checks, derived verdicts, `JUDGE_VERSION`; the changed lines the input check reads |
| `debate.py` | The debate loop and the decision record |
| `transcript_text.py` | The debate transcript's model-facing templates, its fenced code section and the next round's critiques |
| `blocker_gates.py`, `thread_roles.py` | The gates on stored blockers and the thread-role map they read; thread and claim on by default ([ADR-0090](decisions/review-pipeline-checks.md)) |
| `step_journal.py` | The step journal of a paid multi-step job: finished steps under an input hash, replayed after a restart ([ADR-0110](decisions/review-pipeline-checks.md)) |
| `hosted_check.py` | The hosted check of each stored blocker, off by default; the one module that starts a hosted model ([ADR-0091](decisions/review-pipeline-checks.md)) |
| `diff_reader.py` | The one unified-diff reader |
| `pack_facts.py`, `pack_arith.py`, `pack_guards.py` | The pack's computed DIFF FACTS section, off by default ([ADR-0069](decisions/pr-reviews.md)) |
| `pack_flow.py` | The lean pack's count-before-status and running-total facts ([ADR-0166](decisions/pr-reviews.md)) |
| `local_reader.py` | The combined local-reader setting: lean facts, the class checklist and the comment-tolerant quote match, off by default ([ADR-0166](decisions/pr-reviews.md)) |
| `ui_copy_prompt.py` | The UI-copy note at the end of the reviewer prompt, off by default (M-67) |
| `decisions.py` | A project's decided rules, read from a file or the board's Owner section, and the fenced data section every cold read carries ([ADR-0158](decisions/pr-reviews.md)) |
| `reviewer_prompt.py`, `profiles.py`, `file_metadata.py` | Prompts and `PROMPT_VERSION`, project profiles, a path's layer |
| `indexer.py`, `index_symbols.py`, `index_python.py`, `retrieval.py` | The repo context index and the review-time context pack (`PACK_FORMAT_VERSION`) |
| `golden_tests.py`, `review_fixtures.py` | The golden suite and its snippets |
| `llmorch/repo_context.json` | Havne's committed index, built from the bridge fixture's base `e0c4c31` |
| `profiles/` | Per-project model-facing texts and layers (`havne`, `toy`, `llmorch`), and a project's release and fix-pr configs |
| `mcp_server/` | The MCP server: review and board tools, HTTP with tokens, tenants, audit, metrics, traces, durable jobs, the web API |
| `tasks/` | The task board (`board.py`, `board_split.py`, `board_context.py`, `board_records.py`, `board_files.py`, `board_moves.py`, `board_handoff.py`, `board_worktrees.py`, `kinds.py`, `projects.py`, the coordination rule and its parsing in `projects_coordination.py`), pull request reviews (`pr_*.py`, the posted review body in `pr_body.py`, the hosted blocker check in `pr_hosted.py`, its shadows in `pr_shadow.py` and the release of a supported blocker from the hand check in `pr_release.py`), the worker pool and its budget (`worker_pool.py`, `pool_budget.py`, its call journal `pool_replay.py`, its kept unparsable replies `pool_parse.py`), cold reads of merged commits (`merge_review.py`), GitHub webhook events routed to the CI and pull request hooks (the blocking CI wait in `ci_block.py`, `gh_webhook.py`, `gh_webhook_service.py`, its Windows kill-on-close job in `job_object.py`), the land queue and its webhook hook (`land_queue.py`, `land_event.py`), the hidden-console creation flags for background children (`hidden_console.py`), the local tribunal as a worker (`tribunal_worker.py`), the repro of a blocker run at its head in shadow (`pr_repro.py`, `repro_runner.py`, its ctest reading `repro_ctest.py`, its socket guard `net_guard/`), the executable verifier of a head (`verify_run.py`, the unittest runner it places beside a probe `verify_unittest.py`), the route record of a pull request's class, reader and model (`pr_route.py`, `route_rules.py`, the default classes in `route_classes.json`), the reader router and its table (`router.py`, `router_data.py`, the margins in `router_rules.json`), the cost view, drafting a profile (`profile_init.py`), running a pull request's fix plan (`fix_pr_apply.py`, `fix_pr_resolve.py`, `fix_pr_prompts.py`), the Lumo desktop keeper (`keeper.py`, `keeper_policy.py`, `keeper_log.py`, `keeper_cdp.py`), the dispatcher that runs tagged roadmap items as headless jobs (`dispatch.py`, `dispatch_config.py`, `dispatch_queue.py`, `dispatch_state.py`, `dispatch_job.py`, `dispatch_env.py`, `dispatch_deny.py`, `dispatch_push_guard.py`, the refusal of a person's records under a job `job_guard.py`, `dispatch_run.py`, `dispatch_end.py`, `dispatch_hub.py`, `dispatch_budget.py`, `dispatch_admit.py`, `dispatch_cold.py`,
 `dispatch_done.py`, `dispatch_drop.py`, `dispatch_event.py`, `dispatch_gate.py`, `dispatch_hold.py`, the commit freeze in `commit_freeze.py`, `dispatch_leave.py`, `dispatch_m68.py`, `dispatch_mark.py`, `dispatch_nightly.py`, `dispatch_notify.py`, `dispatch_own.py`, `dispatch_pause.py`, `dispatch_prepare.py`, the read-back of a push that timed out in `dispatch_readback.py`, `dispatch_reprepare.py`, the prepare canary in `dispatch_canary.py`, `dispatch_requeue.py`, `dispatch_retry.py`, the resume of a job whose runner died in `dispatch_resume.py`, the runner's start outside the caller's process tree in `dispatch_detach.py`, `dispatch_runtime.py` with the snapshot's projects-entry and profile copies in `profile_pin.py`, `dispatch_stale.py`, `dispatch_stop.py`, `dispatch_suggest.py`, the queue from a roadmap file and its items' take and settle in `dispatch_source.py`, the batches of one area in `dispatch_batch.py` and `dispatch_batch_run.py`, the pull request actions taken under the user's own login in `dispatch_acts.py`, docs jobs in `dispatch_docs.py`, the warm worktree pool in `dispatch_pool.py`) |
| `agent_tools/` | No-model tools for coding agents: log digests, stale binaries, findings checks, mutants, `where`, `why`, `legibility`, `ci`, `ci-cost`, `run`, `review`, `affected`, `moves`, `conflicts`, `prs`, `release`, `fix-pr`, `flake-history`, `fuzz`, `restack`, `followups`, `prune`, `brief`, `board`, `precheck`, `pre-land`, `owner`, `round`, `roadmap`, `measure`, `rules-map`, `context-cost`, `mistakes`, `task-tokens`, `rule-check`, `grades`, `router`, `doc-check`, `config-check`, `features`, `turn` (the per-machine test lock), `ui-run` (an app tree built and run offscreen on offline transports), `mutate-changed` |
| `plugin/` | The installable plugin: its manifest, skill templates, the install into another repository, its coordination hooks (`plugin/hooks/`), their skills and output style (`plugin/skills/`, `plugin/output-styles/`) and its no-model check ([ADR-0119](decisions/repo-process.md), [ADR-0138](decisions/repo-process.md)) |
| `eval_harness/` | The measurement runners, scorers and hand labels behind ADR-0002 |
| `scripts/` | `run_tasks.py`, `main_pull.py`, `land.py` (lands a hand-checked branch on dev when its CI line is green, ADR-0144), `main_ref_guard.sh` (the main checkout's ref-guard hook and its installer), `approve_at_green.py` and its launcher `aag_launch.ps1`, `sign_approval.py` (the signed approval comment), `route_backfill.py` (the route record on recorded heads), `openai_chat_cli.py` (a pool command for an OpenAI-compatible endpoint), `token_burn.py`, `release_pr.py` (the body of the dev to main pull request, ADR-0173), `smoke.py` (the start check's compile and test set, ADR-0122), `test_run.py` (the local parallel test run, by default only the modules a change touches), `comment_check.py`, `ruff_staged.py`, `stop_writes_staged.py`, `adr_check.py`, `docs_size.py`, `docs_map.py` (the path-to-doc gate in `docs_map.json` and the gaps baseline `docs_gaps_baseline.txt`, ADR-0153), `docs_ref.py` (prints every command's help), the pr-watch alert |
| `tests/`, `tests_mcp/` | The regression suite (a fake model at the HTTP layer) and the server's tests |
| `docs/decisions/` | The ADRs, as area files, and their README index (`index-measurements.md` holds the measurements' part); `repo-process.md` holds how the repository records decisions; `dispatch.md` holds the dispatcher and the scheduled sweeps; the `measurements-*.md` files hold the measurements, M-01 on |
| `docs/approval-rules/` | Each project's standing approval rule, in a commit signed by the pinned key (ADR-0063) |
| `docs/fixtures/` | Fixtures behind committed records: the bridge diff, corpora, the 58th measurement's heads (`m58_heads.json`), red-team inputs, judge cases, recorded CI answers and job logs (`agent_ci/`, `agent_flakes/`), a fuzz crash's log (`agent_fuzz/`), webhook event payloads (`webhook/`), ninja and ctest logs from a Linux host and through a terminal (`agent_run_remote/`) |
| `coach_artifacts/`, `probe_logs/` | Decision and measurement records; git-ignored, with the ones a doc cites tracked |
| `examples/` | `toy/`, a small Python repo for the toy profile; `projects.example.json`, `prices.example.json` and `lumo_keeper.example.json`, the shapes of the git-ignored `projects.json`, `prices.json` and `lumo_keeper.json` |
| `web/` | The dashboard (React, TypeScript, Vite) |
| `deploy/` | `Dockerfile`, `compose.yaml` and a Kubernetes example |
| `.agent_tools/` | `start.example.json`, the template of the git-ignored local config for `agent_tools start`: notes file, trunk, smoke command and health project ([ADR-0122](decisions/agent-tools-fixes.md#adr-0122-one-session-start-check-before-new-work)) |
| `.github/workflows/` | CI, no model: Python 3.13 on a pull request, 3.11 and 3.13 on a push to dev or main; a job runs only when the change can break it (a Markdown-only change runs the tests that read the docs), and `ci-ok` passes when every job passes or is skipped; `release-pr.yml` keeps one pull request from dev to main and arms it when `ci-ok` passed on dev's head and no `hold` label is set (ADR-0173) |
| `pyproject.toml` | The core's one dependency, the `mcp`, `web`, `otel` and `dev` extras (pinned) and the ruff rules |
| `docs/*.md`, `README.md`, `STATUS.md` | The design, results, usage and guides; [design.md](design.md#roadmap) holds the planned directions |

**Dependency order (acyclic):** `local_reader`, `ui_copy_prompt`,
`decisions`, `diff_reader`, `review_fixtures`, `gpu_guard` and `transcript_text` are leaves,
`profiles` sits on the first three, then `pack_arith` and `pack_guards`, then `pack_flow`, then
`pack_facts`, then `reviewer_prompt` and
`file_metadata`, then `config`, then `agent_client` and `adjudication`,
then `retrieval`, then `thread_roles` (on `index_symbols`) and `blocker_gates`, then `debate`, then `golden_tests`, then
`orchestrator`. `gpu_run` sits on `agent_client` and `eval_harness.raw_call`, under `orchestrator` and the
measurement runners. `indexer` sits on `index_python`, `index_symbols`,
`profiles`, `retrieval` and `agent_client`, and only `orchestrator
--index` and `tasks profile-init` import it. `eval_harness`, `tasks` and `agent_tools` sit on
the core, and `plugin` on `tasks`, starting `mcp_server` only as a process; `mcp_server` on all of them, and nothing in the core imports
it. `tests/` sits on top.
