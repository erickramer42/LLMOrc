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
| `anchor.py` | A blocker's anchor: the hunk of the read's diff that holds its quote, stored with the blocker; the release's `rl6` and a delta read's fixed drop read it |
| `debate.py` | The debate loop and the decision record |
| `transcript_text.py` | The debate transcript's model-facing templates, its fenced code section and the next round's critiques |
| `blocker_gates.py`, `thread_roles.py` | The gates on stored blockers and the thread-role map they read; thread and claim on by default ([ADR-0090](decisions/review-pipeline-checks.md)) |
| `step_journal.py` | The step journal of a paid multi-step job: finished steps under an input hash, replayed after a restart ([ADR-0110](decisions/review-pipeline-checks.md)) |
| `hosted_check.py` | The hosted check of each stored blocker, off by default; the one module that starts a hosted model ([ADR-0091](decisions/review-pipeline-checks.md)) |
| `diff_reader.py` | The one unified-diff reader |
| `pack_facts.py`, `pack_arith.py`, `pack_guards.py` | The pack's computed DIFF FACTS section, on by default for the local reader ([ADR-0069](decisions/pr-reviews.md)) |
| `pack_flow.py` | The lean pack's count-before-status and running-total facts ([ADR-0166](decisions/pr-reviews.md)) |
| `local_reader.py` | The combined local-reader setting: lean facts, the class checklist and the comment-tolerant quote match, off by default ([ADR-0166](decisions/pr-reviews.md)) |
| `ui_copy_prompt.py` | The UI-copy note at the end of the reviewer prompt, off by default (M-67) |
| `ui_copy_read.py` | M-83's separate UI-copy read, and the review's run of it on a diff touching a UI-copy source, off by default ([M-83](decisions/measurements-82-on.md#m-83-the-ui-copy-note-as-its-own-read-on-ui-copy-diffs)) |
| `data_fence.py` | The hash-marked data fence: a prompt's data section closes only on a line carrying the hash of its bytes ([ADR-0011](decisions/review-pipeline-checks.md)) |
| `decisions.py` | A project's decided rules, read from a file or the board's Owner section, and the fenced data section every cold read carries ([ADR-0158](decisions/pr-reviews.md)) |
| `reviewer_prompt.py`, `profiles.py`, `file_metadata.py` | Prompts and `PROMPT_VERSION`, project profiles, a path's layer |
| `indexer.py`, `index_symbols.py`, `index_python.py`, `retrieval.py` | The repo context index and the review-time context pack (`PACK_FORMAT_VERSION`) |
| `golden_tests.py`, `review_fixtures.py` | The golden suite and its snippets |
| `llmorch/repo_context.json` | Havne's committed index, built from the bridge fixture's base `e0c4c31` |
| `profiles/` | Per-project model-facing texts and layers (`havne`, `toy`, `llmorch`), and a project's release and fix-pr configs |
| `mcp_server/` | The MCP server: review and board tools, HTTP with tokens, tenants, audit, metrics, traces, durable jobs, the web API |
| `tasks/` | The task board (`board.py`, `board_split.py`, `board_context.py`, `board_records.py`, `board_files.py`, `board_moves.py`, `board_handoff.py`, `board_worktrees.py`, `kinds.py`, `projects.py`, the model routes a project's text may go to, checked at each send, in `routes.py` and the block each project needs now in `routes_plan.py`, the coordination rule and its parsing in `projects_coordination.py`), pull request reviews (`pr_*.py`, the posted review body in `pr_body.py`, the hosted blocker check in `pr_hosted.py`, its shadows in `pr_shadow.py` and the release of a supported blocker from the hand check in `pr_release.py`, a coordinator's logged pass of one of Takkel's own checks at one head in `pr_check_pass.py`), the worker pool and its budget (`worker_pool.py`, `pool_budget.py`, its call journal `pool_replay.py`, its kept unparsable replies `pool_parse.py`), cold reads of merged commits (`merge_review.py`), GitHub webhook events routed to the CI and pull request hooks (the blocking CI wait in `ci_block.py`, `gh_webhook.py`, `gh_webhook_service.py`, its Windows kill-on-close job in `job_object.py`), the land queue and its webhook hook (`land_queue.py`, `land_event.py`), the hidden-console creation flags for background children (`hidden_console.py`), the local tribunal as a worker (`tribunal_worker.py`), a service started again through its scheduled task (`service_restart.py`), the repro of a blocker run at its head in shadow (`pr_repro.py`, `repro_runner.py`, its ctest reading `repro_ctest.py`, its socket guard `net_guard/`), a headless hand read's own test of a finding it suspects (`reader_repro.py`), the executable verifier of a head (`verify_run.py`, the unittest runner it places beside a probe `verify_unittest.py`), the route record of a pull request's class, reader and model (`pr_route.py`, `route_rules.py`, the default classes in `route_classes.json`), the reader router and its table (`router.py`, `router_data.py`, the margins in `router_rules.json`), the cost view, drafting a profile (`profile_init.py`), running a pull request's fix plan (`fix_pr_apply.py`, `fix_pr_resolve.py`, `fix_pr_prompts.py`), the Lumo desktop keeper (`keeper.py`, `keeper_policy.py`, `keeper_log.py`, `keeper_cdp.py`), M-90's Lumo reads of corpus v2 through the board (`lumo_dev_read.py`, `lumo_dev_score.py`), M-94's replay of merged fixes by two models (`replay_pilot.py`), the dispatcher that runs tagged roadmap items as headless jobs (`dispatch.py`, `dispatch_config.py`, `dispatch_queue.py`, `dispatch_state.py`, the job life cycle table in `dispatch_moves.py`, `dispatch_job.py`, `dispatch_env.py`, `dispatch_deny.py`, `dispatch_push_guard.py`, the free-memory read `dispatch_memory.py`, what a job's stream log says of its run `dispatch_stream.py`, a safety task's state-table step and first-push gate `dispatch_state_table.py`, the refusal of a person's records under a job `job_guard.py`, `dispatch_run.py`, `dispatch_end.py`, `dispatch_hub.py`, `dispatch_budget.py`, the headless client's command lines, stream events, result fields and capabilities `client_adapter.py`, `dispatch_admit.py`, `dispatch_cold.py`,
 `dispatch_done.py`, `dispatch_drop.py`, `dispatch_event.py`, `dispatch_gate.py`, `dispatch_hold.py`, the commit freeze in `commit_freeze.py`, a job's scratch scripts in `scratch_run.py`, the `run-queue` command's long local runs in `run_queue.py`, `dispatch_leave.py`, `dispatch_m68.py`, the step both it and the nightly report count in `dispatch_step.py`, `dispatch_mark.py`, `dispatch_nightly.py`, `dispatch_notify.py`, `dispatch_own.py`, `dispatch_pause.py`, `dispatch_prepare.py`, the pre-read of a job pull request while its CI runs in `dispatch_preread.py`, the read-back of a push that timed out in `dispatch_readback.py`, `dispatch_reprepare.py`, the prepare canary in `dispatch_canary.py`, `dispatch_requeue.py`, `dispatch_retry.py`, the resume of a job whose runner died in `dispatch_resume.py`, the runner's start outside the caller's process tree in `dispatch_detach.py`, `dispatch_runtime.py` with the snapshot's projects-entry and profile copies in `profile_pin.py`, `dispatch_stale.py`, `dispatch_stop.py`, the jobs built on a bad commit in `dispatch_built_on.py`, `dispatch_suggest.py`, the queue from a roadmap file and its items' take and settle in `dispatch_source.py`, the batches of one area in `dispatch_batch.py` and `dispatch_batch_run.py`, a batch rebuilt without a member that landed on the trunk and the files it conflicts with the trunk in `dispatch_batch_rebuild.py`, the pull request actions taken under the user's own login in `dispatch_acts.py`, docs jobs in `dispatch_docs.py`, the warm worktree pool in `dispatch_pool.py`, a job run inside WSL on a clone with no GitHub login in `dispatch_iso.py`, the runner's taking and pushing of its commits and its answers to the job's requests in `dispatch_relay.py` (ADR-0184), the reduced projects file that lets the precheck run in that clone in `dispatch_clone_precheck.py`, with the clone's own checks in `agent_tools/precheck_clone.py`, the fix-round cap in `dispatch_cap.py`, the cause every fix round records in `dispatch_cause.py` (its red CI read's steps kept by the CI line in `ci_read.py`), the batch fold cap in `dispatch_fold.py`, batches of different areas closed as one pull request in `dispatch_batch_areas.py`, the hand-check start of a fix round in `dispatch_hc.py`, the trunk merge into a pull request in `dispatch_merge.py`, the adoption of an orphan pull request in `dispatch_orphan.py`, a safety pull request's delta cold read at each push and its drafted fix note in `dispatch_safety_read.py`, the headless hand-check read kept sealed until the coordinator's findings are recorded in `dispatch_hand_read.py`, the branch prune in `dispatch_prune.py`, a project's own change of its dispatch settings and lanes.json slot counts in `dispatch_settings.py` with the one-value JSON edit in `json_edit.py`, the machine's share between projects in `dispatch_share.py`, the quiet-hours windows in `dispatch_quiet.py` (a job's build-slot wait for them is `agent_tools/quiet_hold.py`), the long-sleep and output-poll deny rules in `dispatch_sleep.py`, the notify level that keeps a coordinator's waits out of its inbox in `notice_level.py` and the lines it holds for the next one that needs a decision in `notice_hold.py`, the green CI line it sends only for a pull request that needs a hand check now in `ci_green.py`, the push of a job's stranded work in `dispatch_strand.py`, `dispatch_unpushed.py` and `dispatch_wip.py`, the hook-on push of a round's own unpushed commit at its end in `dispatch_round_push.py`, a job's web use and its diff's flags in `dispatch_web.py`) |
| `agent_tools/` | No-model tools for coding agents: log digests, stale binaries, findings checks, mutants, `where`, `why`, `legibility`, `ci`, `ci-cost`, `run`, `review`, `affected`, `moves`, `conflicts`, `prs`, `release`, `fix-pr`, `flake-history`, `fuzz`, `restack`, `followups`, `prune`, `brief`, `board`, `precheck`, `pre-land`, `owner`, `round`, `roadmap`, `measure`, `rules-map`, `context-cost`, `mistakes`, `task-tokens`, `outcome-report` (a window's time, tokens, fix rounds, escapes and refusals per merged pull request, one stored row), `asks-count` (what a project still asks its outside coordinator for, by kind, with the self-serve command that answers each), `gpu-stop` (who holds the GPU; with a reason it ends a run's tree and unloads its model), `rule-check`, `grades`, `router`, `doc-check`, `config-check` (with `--egress`, each route a project's text can leave the machine by, `agent_tools/egress_report.py`), `features`, `turn` (the per-machine test lock), `ui-run` (an app tree built and run offscreen on offline transports), `mutate-changed` |
| `plugin/` | The installable plugin: its manifest, skill templates, the install into another repository, its coordination hooks (`plugin/hooks/`), their skills and output style (`plugin/skills/`, `plugin/output-styles/`) and its no-model check ([ADR-0119](decisions/repo-process.md), [ADR-0138](decisions/repo-process.md)) |
| `eval_harness/` | The measurement runners, scorers and hand labels behind ADR-0002 |
| `scripts/` | `run_tasks.py`, `job_distro.py` (a WSL distro for dispatcher jobs alone: setup, check, renew of its installed job script and the steps a person does once, ADR-0184), `main_pull.py`, `land.py` (lands a hand-checked branch on dev when its CI line is green, ADR-0144), `main_ref_guard.sh` (the main checkout's ref-guard hook and its installer), `approve_at_green.py` and its launcher `aag_launch.py`, `sign_approval.py` (the signed approval comment), `route_backfill.py` (the route record on recorded heads), `openai_chat_cli.py` (a pool command for an OpenAI-compatible endpoint), `token_burn.py`, `token_split.py` (a week's list-price spend per project by kind: session, delegate, job, pool read, measurement, with the share above 200k context and each project's weekly spend before the limits doubled), `release_pr.py` (the body of the dev to main pull request, ADR-0173), `release_macos.py` (the `core-macos` result the nightly arm reads, ADR-0190), `smoke.py` (the start check's compile and test set, ADR-0122), `scheduler_smoke.py` (registers, lists, disables and removes one job with the real systemd, crontab or launchd in CI; no real timer firing is tested), `clean_install_check.sh` (the README's quick start in a fresh venv: the install, the plugin installed into a copy of `examples/toy` and checked, then `dispatch plan` on `examples/projects.example.json`; CI on Ubuntu and Windows only, as it writes `projects.json`), `test_run.py` (the local parallel test run, by default only the modules a change touches), `comment_check.py`, `ruff_staged.py`, `pyright_check.py` (`check <base> <head>`: the pinned pyright on the changed Python against the same files at the base, so only new errors count, a new one under a rule in its REFUSE set failing and any other a warning; `replay <range>` counts what it says on each past commit), `stop_writes_staged.py`, `adr_check.py`, `docs_size.py`, `docs_map.py` (the path-to-doc gate in `docs_map.json` and the gaps baseline `docs_gaps_baseline.txt`, ADR-0153), `docs_ref.py` (prints every command's help), `landing_check.py` (the landing rules' conformance runner over `docs/fixtures/landing/cases.json`, and the check that each test the rules cite is there) and `landing_adapter.py` (runs this repository's own decision code for it), the pr-watch alert (`pr_watch_alert.py`; a toast script on Windows) |
| `tests/`, `tests_mcp/` | The regression suite (a fake model at the HTTP layer) and the server's tests |
| `docs/decisions/` | The ADRs, as area files, and their README index (`index-measurements.md` holds the measurements' part); `repo-process.md` holds how the repository records decisions; `dispatch.md` holds the dispatcher and the scheduled sweeps; the `measurements-*.md` files hold the measurements, M-01 on |
| `docs/approval-rules/` | Each project's standing approval rule, in a commit signed by the pinned key (ADR-0063) |
| `docs/fixtures/` | Fixtures behind committed records: the bridge diff, corpora, the 58th measurement's heads (`m58_heads.json`), red-team inputs, judge cases, recorded CI answers and job logs (`agent_ci/`, `agent_flakes/`), a fuzz crash's log (`agent_fuzz/`), webhook event payloads (`webhook/`), ninja and ctest logs from a Linux host and through a terminal (`agent_run_remote/`) |
| `coach_artifacts/`, `probe_logs/` | Decision and measurement records; git-ignored, with the ones a doc cites tracked |
| `examples/` | `toy/`, a small Python repo for the toy profile; `projects.example.json`, `prices.example.json` and `lumo_keeper.example.json`, the shapes of the git-ignored `projects.json`, `prices.json` and `lumo_keeper.json` |
| `web/` | The dashboard (React, TypeScript, Vite) |
| `deploy/` | `Dockerfile`, `compose.yaml` and a Kubernetes example; `Dockerfile.job`, the image a dispatcher job runs in under `dispatch.run_in`, and `llmorc-job.sh`, its job-side script, with `job-distro-setup.sh`, the inside of a distro made for jobs alone (ADR-0184) |
| `.agent_tools/` | `start.example.json`, the template of the git-ignored local config for `agent_tools start`: notes file, trunk, smoke command and health project ([ADR-0122](decisions/agent-tools-fixes.md#adr-0122-one-session-start-check-before-new-work)) |
| `.github/workflows/` | CI, no model: Python 3.13 on a pull request, 3.11 and 3.13 on a push to dev or main; a job runs only when the change can break it (a Markdown-only change runs the tests that read the docs; a change to the README also runs the code jobs, the `plugin` job's clean-install check among them), and `ci-ok` passes when every job passes or is skipped; `ci.yml` and `macos.yml` run one path rule, `scripts/ci_changes.sh`; `macos.yml` holds the macOS job (a dev push the path rule flags, nightly on dev, by hand, and called by `ci.yml` on the way to main, where `ci-ok` needs it; ADR-0190); `rerun-no-runner.yml` reruns a run whose only failures are jobs GitHub's annotations say no runner took (`tasks/no_runner.py`, at most 5 times); `windows.yml` runs the dispatcher's test files (`tests/test_dispatch*.py`) on a Windows runner (a dev push that touches `tasks/`, the plugin hooks, a deny list or those tests, nightly on dev, by hand) and names each red test in an error line, after the clean-install check; a pull request that touches the README, `examples/`, `plugin/` or that check runs only the clean-install check, not the test files; `release-pr.yml` keeps one pull request from dev to main and arms it when `ci-ok` passed on dev's head, a `core-macos` pass carries to it (`scripts/release_macos.py`, which else asks for a macOS run on dev), and no `hold` label is set (ADR-0173) |
| `pyproject.toml` | The core's one dependency, the `mcp`, `web`, `otel` and `dev` extras (pinned) and the ruff rules |
| `docs/*.md`, `README.md`, `STATUS.md` | The design, results, usage and guides; [design.md](design.md#roadmap) holds the planned directions |

**Dependency order (acyclic):** `local_reader`, `ui_copy_prompt`,
`decisions`, `diff_reader`, `review_fixtures`, `gpu_guard` and `transcript_text` are leaves,
`profiles` sits on the first three, then `pack_arith` and `pack_guards`, then `pack_flow`, then
`pack_facts`, then `reviewer_prompt` and
`file_metadata`, then `config`, then `agent_client` and `adjudication`,
then `retrieval`, then `thread_roles` (on `index_symbols`) and `blocker_gates`, then `debate`, then `golden_tests`, then
`orchestrator`. `ui_copy_read` sits on `ui_copy_prompt`, and on `eval_harness.raw_call` when it reads, under `debate`. `gpu_run` sits on `agent_client` and `eval_harness.raw_call`, under `orchestrator` and the
measurement runners. `indexer` sits on `index_python`, `index_symbols`,
`profiles`, `retrieval` and `agent_client`, and only `orchestrator
--index` and `tasks profile-init` import it. `eval_harness`, `tasks` and `agent_tools` sit on
the core, and `plugin` on `tasks`, starting `mcp_server` only as a process; `mcp_server` on all of them, and nothing in the core imports
it. `tests/` sits on top.

## Adding a codebase: project profiles

The judging machinery is codebase-independent: derived verdicts, schema
validation, evidence-quoted blockers, the hedge check and fail-closed
handling work on any diff ([design.md](design.md)). What belongs to one
codebase is a profile ([ADR-0016](decisions/repo-process.md#adr-0016-project-profiles)): a
folder of data files under `profiles/` holding the reviewer's standards,
the engineer's domain, the transcript's header and the layer rules.
Adding a codebase means adding a folder and naming it in
`projects.json`; no Python changes. `profiles/havne/` is Havne's;
`profiles/toy/` reviews the small Python repository in `examples/toy/`
and is the template.

## Add a profile

1. Draft it, or copy `profiles/toy/` to `profiles/<name>/` and set `name`
   and `prompt_version` in its `profile.json`. Records compare only
   within one profile and version.

   ```sh
   python -m tasks profile-init <repo> --name <name>
   ```

   drafts the folder, the index and the `projects.json` entry with no
   network and no model ([ADR-0051](decisions/repo-process.md#adr-0051-a-drafted-profile-in-one-command)).
   The layer notes start generic, and the domain line carries a
   `[DRAFT: ...]` mark that reviews refuse until it is edited and the
   mark deleted. A layer's own rules are where reviews gain most.
2. Write the texts `profile.json` names under `texts`:

   | Text | What it holds |
   |---|---|
   | `reviewer` | The reviewer's standards: what to check in this codebase. Keep the output taxonomy and its rules: the `{claim, file, quote}` blocker schema is what the evidence check reads. |
   | `impl_scope`, `header_scope` | The clause appended for an implementation, or for an interface-only file (`--header`). |
   | `engineer` | The engineer's domain: the project's goals, risks and scope. Keep the output schema (blockers, concerns, questions, reasoning). |
   | `transcript_header` | The line that opens each transcript and names the codebase. |

3. Map paths to layers in `layers`: an ordered list of
   `{layer, patterns, note}`. A path is lowercased with backslashes
   turned to slashes, and the first layer with a pattern (a regular
   expression) found in it wins; `fallback` takes the rest. Each note
   is a file with that layer's rules. A layer whose rules differ (a
   library that must stay free of I/O or of a framework) is where this
   pays off; rules applied to the wrong layer were this project's first
   false-positive class, so check the mapping before anything else.
4. Set `index` to the language the repo indexer harvests for you:
   `c` (C, C++ and QML) or `python`; another language sets it to false
   and reviews without a context pack. Build the index with
   `python orchestrator.py --index <repo> --no-llm --project <name>`;
   it goes to `repo_context.json` in the profile's folder, or to the
   path `index_file` names. Index the commit your diffs start from.
5. Name the folder in the project's `projects.json` entry,
   `"profile": "profiles/<name>"` (relative to `projects.json`; the shape
   is in `examples/projects.example.json`), and review with `--project <name>`
   ([usage.md](usage.md)). The task board and the agent tools need no
   further change; the settings below are optional.

Each text file ends with one newline, which the loader strips; it
refuses a file without one. `.gitattributes` keeps `profiles/` at LF.
The texts are model-facing: every change to one bumps the profile's
`prompt_version`, and each record carries its profile, version and
fingerprint.

## Optional settings

| Setting | Where | What it does |
|---|---|---|
| `"comments": "forbidden"` | `profile.json` | The codebase takes no code comments: each board task for the project tells its reader never to ask for one, and a pull request finding that asks for one is dropped as a follow-up. Absent, comments are allowed. |
| `"owner"` | `projects.json` | A GitHub login, none by default: only its `settled <file:line>: accepted` comments are accepted, and a settled line of the other forms checks against the code; every form is context, never an approval alone ([ADR-0094](decisions/pr-reviews-approval.md#adr-0094-a-settled-comment-settles-a-blocker-with-no-session-online-only-when-code-verifies-it)). |
| `"hand_check_blockers"` | `projects.json` | True unless set false: pr-watch posts no review while a read's blocker has no hand check at the head ([ADR-0013](decisions/pr-reviews-flow.md#adr-0013-reviews-of-pull-requests-from-the-board)). |
| `"hosted_release"` | `projects.json` | Worker name patterns, none by default: with the hosted check on, a blocker one of them raised, whose hosted row is `supported` with its quote located in a changed file near the blocker's quote or naming an identifier of its claim, and a one-line reason, posts its REQUEST_CHANGES with no hand check, unless a safety label or glob, addressed text, a gate or a passing repro keeps it ([ADR-0167](decisions/review-pipeline-checks.md#adr-0167-a-blocker-the-hosted-check-supports-posts-without-a-hand-check-off-by-default)). |
| `"drafts"`, `"light_checks"`, `"order_bound"` | `projects.json` | `"drafts": "review_then_ready"` has pr-watch review draft pull requests and make one ready once its review holds nothing and every `light_checks` entry (a name, or `{"name", "skipped_ok"}`) passed and no lower-numbered open pull request into the same base that shares a changed file with it brings in a conflict with it on the base's current head (one the draft has with the base alone is the ready check's), has a merge with it that cannot be read, or shares a file an `order_bound` glob names (`**` any depth, `*` and `?` within one path part: generated files whose merge is clean and wrong); `"drafts": "review_only"` reviews them the same way and never makes one ready ([ADR-0135](decisions/agent-tools-github.md#adr-0135-a-projects-pull-requests-stay-draft-until-a-review-at-the-head-holds-nothing)). |
| `"coordination"` | `projects.json` | Needed by `python plugin hooks`: `lane_prefix`, `coordinator`, `state_dir`, and optionally `board` (`file`, `allowed` globs, `status_column`, `max_lines`, `max_bytes`, `file_bytes`), `deny_file` (a copy of `plugin/hooks/deny.example.json`), `role_env` and `role_value` (an optional override: with neither, the coordinator is the session in the project's main checkout with no lane mark, so launch it there and start each lane in its own worktree; with `role_env` set, only a session started with the variable at `role_value` is the coordinator, and a main-checkout session started without it gets a SessionStart notice naming the variable and its value), `replaces`, `report_lines`, `landing` (`lane`, `coordinator` or `merge_ready`), `scratch_dir` (a folder, `{"command": ...}` run in the repository at install, or `{"env": ...}` read then, so no machine path is committed), `safety_globs`, `safety_label`, `explain_in_full`, `coordinator_hand_check` and `coordinator_arms_non_safety` (see the example below); `python plugin coord` writes the coordinator and lane skills and the silent-terminal style from it; the hooks gate a lane's start on the board, refuse the denied commands and edits, keep the state folder small and save the session's inbox ([ADR-0138](decisions/mcp-web-and-deploy.md#adr-0138-the-plugin-installs-a-projects-coordination-hooks-into-its-client-settings)) |
| `"skills"` | `projects.json` | Per-skill values the plugin fills into its skills, an object of skill name to lower-case keys with text values ([ADR-0160](decisions/agent-tools.md#adr-0160-five-process-skills-are-plugin-skills-filled-from-a-projects-config-block)). `docs` takes `readme_file`, `status_file`, `docs_dir`, `roadmap_file`, `readme_sections`, `docs_branch` and `lint_cmd`; `review` takes `readme_file`, `status_file`, `docs_dir`, `findings_file`, `archive_file`, `id_scheme`, `review_branch`, `lint_cmd` and `check_cmd`; each has a default (`lint_cmd` and `check_cmd` from the repository's files) and an optional `extra` closing paragraph; `python plugin install` writes both ([ADR-0119](decisions/mcp-web-and-deploy.md#adr-0119-one-command-installs-takkel-into-another-repository)) |
| `"moves"` | `projects.json` | On by default; `false` turns it off, an object sets `build_files` (globs kept whole), `context` (10) and `min_block` (4): a pull request over the size cap is read by the lines no move matches, its moved blocks recorded as checked unchanged ([ADR-0102](decisions/task-board-splits.md#adr-0102-a-mostly-moved-pull-request-is-read-by-its-unmatched-lines)). |
| `"shadow_readers"` | `projects.json` | A list of worker patterns, `[]` by default: pr-watch posts a copy of each pull request read for each pattern, outside the review, and withdraws it when the pull request moves on ([ADR-0056](decisions/pr-reviews.md#adr-0056-pr-watch-posts-shadow-copies-of-pull-request-reads-for-the-tribunal)). It replaces `tribunal_shadow`; a project sets one or the other. |

A coordination block for a project that runs `merge_ready` landings, hand-checks every diff
and has the coordinator arm auto-merge on approved non-safety pull requests:

```json
"coordination": {
  "lane_prefix": "havne",
  "coordinator": "havne1",
  "state_dir": "../havne-state",
  "landing": "merge_ready",
  "coordinator_hand_check": true,
  "coordinator_arms_non_safety": true,
  "safety_label": "safety",
  "safety_globs": ["core/src/*flash*", "verification/tla/*"],
  "scratch_dir": {"command": "bash scripts/out_dirs.sh log scratch"}
}
```

`coordinator_arms_non_safety` is refused unless `landing` is `merge_ready`; a safety pull
request stays armed by the owner either way.

## GitHub host

A project's `github_host` in `projects.json` (optional, default `github.com`) names the server that holds its `github` repository, so a GitHub Enterprise Server works. It is a bare host name such as `git.example.com`: a scheme, a path, a user, a token or a port in it is refused when `projects.json` loads, and the message says which. One helper, `tasks/github_host.py`, builds the clone address, the page addresses (pull request, run, commit), the remote pattern and the `gh` environment from it; a test fails on a new `github.com` literal in code outside that helper. Every `gh` call a project's tools make carries the host (`GH_HOST` in its environment; `scripts/branch_rules.py` also passes `--hostname` to `gh api`), `run_in` jobs included; for `github.com` the command is exactly as before. A later second kind of code host (a `gitlab_host` beside `github_host`) takes its own key and helper the same way.

A token is for one host. The review account's token for `github.com` stays `LLMORC_GH_TOKEN`; for another host it is `LLMORC_GH_TOKEN_<HOST>` with the host upper-cased and every character that is not a letter or digit as `_` (`git.example.com` is `LLMORC_GH_TOKEN_GIT_EXAMPLE_COM`). A `gh` call for an enterprise host drops every token variable made for `github.com` (`GH_TOKEN`, `GITHUB_TOKEN`, the enterprise pair) and every review account's token from its environment before it sets the host's own, so a token for one host is never sent to another.

An enterprise server may lack features, and each gap shows at one step:
- The webhook forwarder (`gh webhook forward`, which needs the gh-webhook extension and a `webhook-forwarder.<host>` endpoint): when the server has none, the forwarder exits at each start, the supervisor backs off and reports it down (`ci-watch`'s outage line names it), and `ci-watch` stops waiting for events, so it runs its polling pass at each tick instead of only at the fallback interval. Nothing else stops; CI results arrive later than a webhook would give them.
- Rulesets (`scripts/branch_rules.py check --host <host>`): an older server may have none, so the check reports the live rulesets unreadable and fails; the GitHub Actions app id it pins (15368) is `github.com`'s and may differ, so the server's own id has to be set by hand.
- Auto-merge, `gh run` and `gh api` fields: a server older than the `gh` features in use answers with an error; the step that needs it says so and stops, and it never falls back to `github.com`.
- A `github.com` link or action in a workflow or a doc is not rewritten: the setting changes what the tools call, not the repository's own files.

## What stays Havne's

The models in `config.py` are shared by every profile. The fixtures and
the golden suite (`review_fixtures.py`, `CASES` in
`eval_harness/bakeoff.py`) are Havne's measurement set, and `--golden`
takes no `--project`. The corpus tools (`docs/fixtures/corpus.json`,
`eval_harness/corpus.py`) run Havne's profile unless `--profile
profiles/<name>` names another for `list` and `run`, with your manifest
under `--manifest`. For your own corpus, take the forward diffs of the
commits that brought in known bugs, which give recall, and one or two
clean diffs for a false-positive rate. A reversed bug fix is no
substitute: its comments name the bug. Havne's first corpus reversed
fixes, and its 64% valid share of stored blockers stands as leaked
beside the forward corpus's 31%
([M-41](decisions/measurements-37-47.md#m-41-the-corpus-v2-baseline)).

## Validating a new setup

1. Review a clean diff from your codebase several times with
   `python orchestrator.py --proposal "..." --diff clean.diff --project <name>`
   to see the false-positive floor.
2. Review real diffs that carry a known bug the same way, and label
   every stored blocker by hand. A new profile's texts are unmeasured,
   and clean fixtures are not enough: this project scored 100% on
   synthetic fixtures and 17% on its first real diff
   ([results.md](results.md)).

## Install into another repository

Run it from this checkout's venv (`python3 -m venv .venv && . .venv/bin/activate` first: pip into the system Python fails on Debian 12+, Ubuntu 23.04+ and Homebrew; `python` below means `python3` or the venv's python); it needs git, and `gh` for the commands that read GitHub.

```sh
pip install ".[mcp]"
python plugin install <repo> [--name <name>] [--client mcp-json,gemini-settings,codex-toml] [--commit] [--no-local-review] [--apply] [--adopt] [--user-attribution-off]   # --adopt rewrites an unmarked file at a plugin skill path with the marker line, listed under `adopted`; --user-attribution-off merges attribution-off into your user settings (backed up first); --apply also writes a commit-msg hook that refuses attribution trailers; its projects.json entry and drafted profile, skills and MCP entry; local by default (.git/info/exclude), --commit leaves the files showing
python plugin check <repo>                      # the installed commands and MCP entry on a fixture, no model; each run by the interpreter it names, found on PATH, and a missing one fails by name
```

[plugin/plugin.json](../plugin/plugin.json) is the manifest: five skills (review a pull request, precheck, pre-land, docs, review), the MCP server over stdio and `agent_tools` as the shell front end ([ADR-0119](decisions/mcp-web-and-deploy.md#adr-0119-one-command-installs-takkel-into-another-repository)). `install` drafts the repository's profile with `profile-init` when no `projects.json` entry has its root (the name defaults to the folder's), then writes each skill to `<folder>/llmorch-<skill>/SKILL.md` for each folder the chosen clients' `skills_dirs` name, seeds `precheck.checks` when the repository has no CI workflow, drafts an agent-instructions file when none exists, merges base permissions into the client's settings, and writes the `llmorch` server to each `--client`'s config file (default `mcp-json`: `.mcp.json`; `gemini-settings`: `.gemini/settings.json`; `codex-toml`: `.codex/config.toml`, a `[mcp_servers.llmorch]` table), with paths relative to the repository's root. The MCP entry, the hooks, the skills' commands and the allow rule name the interpreter found at install: the first of `python3`, `python` on PATH (`python` first on Windows, where `python3` can be the store's stub), else the installing interpreter's path, since stock macOS and Debian have only `python3`; `hooks --apply` refuses, writing nothing, when that command is not on PATH, because a client treats a hook it cannot start as a non-blocking error and the gate stops gating. `python plugin hooks <repo> [--project <name>] [--replace <pattern>] [--apply] [--uninstall]` merges the project's coordination hooks (a start gate, a message-shape check, a deny list (`plugin/hooks/deny.example.json` is the set to copy: git guards plus the Windows-shell traps, each refusal naming its fix), a state-folder check, the session's inbox; [ADR-0159](decisions/review-pipeline.md#adr-0159-a-start-a-brief-and-a-report-are-checked-for-their-shape-and-a-lanes-model-against-the-start-with-no-model)) into the `settings.json` in its `.claude` folder from its `coordination` block, as a dry run unless `--apply`; a rerun changes no byte, a hook it does not own stays unless `--replace` (or the block's `replaces`) names it, and `--uninstall` removes its own ([ADR-0138](decisions/mcp-web-and-deploy.md#adr-0138-the-plugin-installs-a-projects-coordination-hooks-into-its-client-settings)). `python plugin coord <repo> [--project <name>] [--role coordinator|lane] [--client <name>] [--apply] [--uninstall]` writes the coordinator and lane skills (into the skill folders of every client, or only of each `--client` or the block's `coordination.clients`, for example `mcp-json` for a repository with one client, and a marked copy in another client's folder is removed; with `--role`, that role's skill only, [ADR-0146](decisions/agent-tools.md#adr-0146-the-base-context-drops-text-a-role-never-uses)) and the silent-terminal output style from the same block, the same way (plus each of `dead-code`, `dedupe`, `prune-tests`, `sweep-guardrails` and `workflow` whose block the project's `skills` entry has, its values filled into the skill's placeholders, none written without a block, [ADR-0160](decisions/agent-tools.md#adr-0160-five-process-skills-are-plugin-skills-filled-from-a-projects-config-block)): a dry run unless `--apply`, a rerun changes no byte, a file it wrote is refreshed and one it did not write is kept. A rerun changes nothing: a skill file `install` wrote carries a marker line and is rewritten when it differs from the plugin's copy (listed under `updated`); a skill file without the marker is kept and listed under `kept`, with a note naming `--adopt`; an entry or server entry that exists is kept. It prints JSON whose `next` names the step after: edit the profile's draft lines, then `check`. Exit status: 0 done, 1 refused or failed, 2 not a git repository or a name taken; a refusal writes nothing. `check` runs each client entry it finds and exits 1 on a failed step, naming it. It also lists under `skills.stale` each marked skill file that differs from the plugin's copy (fix: rerun `install`) and under `skills.unmarked` each unmarked file at a plugin skill path that differs (fix: rerun `install --adopt`).

## Environment variables

| Environment | Effect |
|---|---|
| `LLMORCH_OPENAI_URL`, `LLMORCH_OPENAI_API_KEY`, `LLMORCH_<ROLE>_PROVIDER=openai`, `LLMORCH_<ROLE>_MODEL` | A role on any OpenAI-compatible server, context at least 24576; Ollama's `/v1` ignores a request's context, so give it a model made with `PARAMETER num_ctx 24576` ([ADR-0008](decisions/review-pipeline.md#adr-0008-provider-adapter-ollama-and-the-openai-chat-completions-api)) |
| `LLMORCH_MAX_INFLIGHT_CALLS`, `LLMORCH_CALL_TIMEOUT_S` | Calls at once (default 1) and one call's budget ([ADR-0017](decisions/review-pipeline.md#adr-0017-concurrent-agent-calls)) |
| `LLMORCH_HOSTED_CHECK_COMMAND`, `_CAP_USD`, `_TIMEOUT_S`, `_RETRIES`, `_STEP_BUDGET_S`, `_JOURNAL` | The hosted check of each stored blocker: the headless command (a JSON list with `{system_file}`; unset is off), the spend cap per run (2.0), one call's timeout (300 s), the retries of a failed or skipped row per head (2) the seconds one pr-watch step may spend (600) and a journal file a debate keeps its decided rows in, replayed after a restart (unset is off; [ADR-0110](decisions/review-pipeline-checks.md#adr-0110-a-paid-multi-step-job-keeps-a-step-journal-and-replays-the-steps-that-match)) ([ADR-0091](decisions/review-pipeline-checks.md#adr-0091-a-hosted-check-of-each-stored-blocker-off-by-default)); `LLMORCH_SHADOW_CHECKERS=lumo,local`, `LLMORCH_SHADOW_LOCAL_MODEL`, `LLMORCH_SHADOW_STEP_BUDGET_S`: the same blockers checked in shadow on Lumo and the local model (unset is off; the reviewer's model; 60 s a pass) ([ADR-0097](decisions/review-pipeline-checks.md#adr-0097-shadow-checks-of-each-hosted-checked-blocker-on-cheap-routes-off-by-default)); `LLMORCH_VERIFY_COMMAND`, `LLMORCH_VERIFY_PASS_HOSTS`: the executable verifier's headless worker (a JSON list with `{system_file}`; unset makes no call) and the hosts it reaches past the dead proxy ([ADR-0111](decisions/review-pipeline-checks.md#adr-0111-an-executable-verifier-runs-a-heads-tests-and-one-worker-written-probe-off-until-m-58-clears)) |
| `LLMORCH_UI_COPY_PROMPT=1` | A UI COPY note at the end of the reviewer prompt, label `+ui-copy1`; off by default, so the shipped prompt and `PROMPT_VERSION` are unchanged (M-67) |
| `LLMORCH_UI_COPY_READ=1` | A review of a diff that touches a `prose.ui_sources` file runs M-83's separate UI-copy read once after its rounds (about 13 s on the local Ollama); its flags are `ui_copy_nits` in the result, never blockers, and never move the verdict; off by default, the bug read and `PROMPT_VERSION` unchanged either way. On real diffs [M-83](decisions/measurements-82-on.md#m-83-the-ui-copy-note-as-its-own-read-on-ui-copy-diffs) found 1 of 4 labeled problems and raised 3 false flags in 23 |
| `LLMORCH_PACK_FACTS`, `LLMORCH_PACK_FACTS_REPO` | A DIFF FACTS section in the local reader's pack (pack `f6-diff-facts`, prompt label `+diff-facts2`), on unless the variable is `0` (off: pack `f3-diff-authoritative`, prompt `v11.4-marked-intent`); the MCP server, the tribunal worker and the golden suite get it only with `1`. The repository supplies changed files' base text for two of the facts; unset, the `--project` clone does, and with neither those two are left out ([ADR-0069](decisions/pr-reviews.md)); `LLMORCH_LOCAL_READER_COMBINED=1` wins over it: facts without the sibling-guard line (pack `f11-diff-facts-lean-flow-unread-base`) and a five-question CLASS CHECKLIST at the end of the reviewer prompt, label `+combined6` and judge `j37-comment-state-hosted-refuted`, off by default; under it `LLMORCH_LOCAL_READER_REMOVAL_QUOTES=1` puts M-19's removal-quote rule in the reviewer prompt, label `+removal-quotes1` ([ADR-0166](decisions/pr-reviews.md)) |
| `LLMORCH_LOCAL_READER_REMOVED_LINE_QUOTES=1`, `LLMORCH_LOCAL_READER_KEEP_REMOVED_PACK=1` | Read only with `LLMORCH_LOCAL_READER_COMBINED=1`, each off by default: a blocker may quote the lines a hunk removes, with a claim that names the removal (label and judge gain `+removed-lines1`; refused beside `LLMORCH_LOCAL_READER_REMOVAL_QUOTES=1`); pack entries found only on removed lines stay in their sections (label and pack gain `+keep-removed1`) ([ADR-0166](decisions/pr-reviews.md)) |
| `LLMORCH_LOCAL_READER_HEDGE_BAN_OFF=1` | Read only with `LLMORCH_LOCAL_READER_COMBINED=1`, off by default: checklist question 2 loses its plain-claim clause ("state a defect here plainly, ... with no potentially, may, might or could") and keeps the question; the label gains `+hedge-ban-off1` (right after `+combined6`), the pack, judge and `HEDGE_PATTERNS` are unchanged, and it can be read beside either quote arm or `LLMORCH_LOCAL_READER_KEEP_REMOVED_PACK=1`, since it changes no text they change ([M-82](decisions/measurements-82-on.md#m-82-the-plain-claim-clause-off-on-the-combined-local-reader-and-a-no-model-replay-of-hedge-demotion)) |
| `LLMORCH_BLOCKER_GATES=thread,claim,vote`, `LLMORCH_GATES_REPO`, `LLMORCH_GATE_VOTE=m/k` | Gates on stored blockers: `thread` and `claim` unless set (`none` turns all off); the repository (default: the `--project` clone, else `LLMORCH_PACK_FACTS_REPO`) supplies changed files' base text; the vote takes `k - 1` more reviewer calls a round ([ADR-0090](decisions/review-pipeline-checks.md)) |
| `LLMORCH_RECORDS_DIR`, `LLMORCH_INDEX_DIR`, `LLMORCH_PROJECTS_FILE`, `LLMORCH_TOKENS_FILE`, `LLMORCH_TRANSCRIPTS_DIR`, `LLMORCH_PRICES_FILE` | Where records, indexes, the project file, the token file, the cost view's session folder and its prices (`prices.example.json` shows the shape) live |
| `LLMORC_GH_TOKEN` | The GitHub token pull request reviews run `gh` with |
