# Usage

Every command runs from the repo root, and `--help` on each is the reference for its flags. Output goes to `coach_artifacts/`, `probe_logs/`, `gold_tests/` and `mcp_records/` (git-ignored).

## Setup

Python 3.11+, a Bash-style shell, and for model runs
[Ollama](https://ollama.com) with the models in `MODELS` in
[config.py](../config.py) pulled.

```sh
pip install -r requirements.txt                 # core: requests
pip install -r requirements-mcp.txt             # the MCP server
python -m unittest discover -s tests; python -m unittest discover -s tests_mcp   # no model needed
python scripts/adr_check.py [--staged]          # ADR numbers, Status lines, supersede links, measurement shas, the README index (ADR-0067); CI runs it; --staged (pre-commit) lets `Registered: pending` pass
python scripts/docs_size.py check|count           # Markdown file and line caps and ratchet (ADR-0066); count prints files, lines, files over 300
python scripts/docs_map.py lint|check <base> <head>|gaps [write]   # a changed command-line file touches its doc (`Docs: none (<why>)` in the pull request body waives), and each command and script is named in a doc or listed in the baseline (ADR-0153); CI runs lint and gaps
python scripts/docs_ref.py                      # prints every command's and subcommand's help from the parsers (ADR-0153)
pip install -r requirements-dev.txt && ruff check .   # lint, pinned ruff, rules in pyproject.toml (ADR-0099); CI runs it
```

| Environment | Effect |
|---|---|
| `LLMORCH_OPENAI_URL`, `LLMORCH_OPENAI_API_KEY`, `LLMORCH_<ROLE>_PROVIDER=openai`, `LLMORCH_<ROLE>_MODEL` | A role on any OpenAI-compatible server, context at least 24576; Ollama's `/v1` ignores a request's context, so give it a model made with `PARAMETER num_ctx 24576` ([ADR-0008](decisions/review-pipeline.md#adr-0008-provider-adapter-ollama-and-the-openai-chat-completions-api)) |
| `LLMORCH_MAX_INFLIGHT_CALLS`, `LLMORCH_CALL_TIMEOUT_S` | Calls at once (default 1) and one call's budget ([ADR-0017](decisions/review-pipeline.md#adr-0017-concurrent-agent-calls)) |
| `LLMORCH_HOSTED_CHECK_COMMAND`, `_CAP_USD`, `_TIMEOUT_S`, `_RETRIES`, `_STEP_BUDGET_S`, `_JOURNAL` | The hosted check of each stored blocker: the headless command (a JSON list with `{system_file}`; unset is off), the spend cap per run (2.0), one call's timeout (300 s), the retries of a failed or skipped row per head (2) the seconds one pr-watch step may spend (600) and a journal file a debate keeps its decided rows in, replayed after a restart (unset is off; [ADR-0110](decisions/review-pipeline-checks.md#adr-0110-a-paid-multi-step-job-keeps-a-step-journal-and-replays-the-steps-that-match)) ([ADR-0091](decisions/review-pipeline-checks.md#adr-0091-a-hosted-check-of-each-stored-blocker-off-by-default)); `LLMORCH_SHADOW_CHECKERS=lumo,local`, `LLMORCH_SHADOW_LOCAL_MODEL`, `LLMORCH_SHADOW_STEP_BUDGET_S`: the same blockers checked in shadow on Lumo and the local model (unset is off; the reviewer's model; 60 s a pass) ([ADR-0097](decisions/review-pipeline-checks.md#adr-0097-shadow-checks-of-each-hosted-checked-blocker-on-cheap-routes-off-by-default)); `LLMORCH_VERIFY_COMMAND`, `LLMORCH_VERIFY_PASS_HOSTS`: the executable verifier's headless worker (a JSON list with `{system_file}`; unset makes no call) and the hosts it reaches past the dead proxy ([ADR-0111](decisions/review-pipeline-checks.md#adr-0111-an-executable-verifier-runs-a-heads-tests-and-one-worker-written-probe-off-until-m-58-clears)) |
| `LLMORCH_PACK_FACTS=1`, `LLMORCH_PACK_FACTS_REPO` | A DIFF FACTS section in the reviewer's pack (pack `f6-diff-facts`, prompt label `+diff-facts2`); the repository, if set, supplies changed files' base text for two of the facts ([ADR-0069](decisions/pr-reviews.md)) |
| `LLMORCH_BLOCKER_GATES=thread,claim,vote`, `LLMORCH_GATES_REPO`, `LLMORCH_GATE_VOTE=m/k` | Gates on stored blockers: `thread` and `claim` unless set (`none` turns all off); the repository (default: the `--project` clone) supplies changed files' base text; the vote takes `k - 1` more reviewer calls a round ([ADR-0090](decisions/review-pipeline-checks.md)) |
| `LLMORCH_RECORDS_DIR`, `LLMORCH_INDEX_DIR`, `LLMORCH_PROJECTS_FILE`, `LLMORCH_TOKENS_FILE`, `LLMORCH_TRANSCRIPTS_DIR`, `LLMORCH_PRICES_FILE` | Where records, indexes, the project file, the token file, the cost view's session folder and its prices (`prices.example.json` shows the shape) live |
| `LLMORC_GH_TOKEN` | The GitHub token pull request reviews run `gh` with |

## Install into another repository

```sh
pip install -r requirements-mcp.txt
python plugin install <repo> [--name <name>] [--client mcp-json,gemini-settings,codex-toml] [--commit] [--no-local-review] [--apply] [--adopt] [--user-attribution-off]   # --adopt rewrites an unmarked file at a plugin skill path with the marker line, listed under `adopted`; --user-attribution-off merges attribution-off into your user settings (backed up first); --apply also writes a commit-msg hook that refuses attribution trailers; its projects.json entry and drafted profile, skills and MCP entry; local by default (.git/info/exclude), --commit leaves the files showing
python plugin check <repo>                      # the installed commands and MCP entry on a fixture, no model
```

[plugin/plugin.json](../plugin/plugin.json) is the manifest: three skills (review a pull request, precheck, pre-land), the MCP server over stdio and `agent_tools` as the shell front end ([ADR-0119](decisions/repo-process.md#adr-0119-one-command-installs-llm-orchestrator-into-another-repository)). `install` drafts the repository's profile with `profile-init` when no `projects.json` entry has its root (the name defaults to the folder's), then writes each skill to `<folder>/llmorch-<skill>/SKILL.md` for each folder the chosen clients' `skills_dirs` name, seeds `precheck.checks` when the repository has no CI workflow, drafts an agent-instructions file when none exists, merges base permissions into the client's settings, and writes the `llmorch` server to each `--client`'s config file (default `mcp-json`: `.mcp.json`; `gemini-settings`: `.gemini/settings.json`; `codex-toml`: `.codex/config.toml`, a `[mcp_servers.llmorch]` table), with paths relative to the repository's root. `python plugin hooks <repo> [--project <name>] [--replace <pattern>] [--apply] [--uninstall]` merges the project's coordination hooks (a start gate, a deny list, a state-folder check, the session's inbox) into the `settings.json` in its `.claude` folder from its `coordination` block, as a dry run unless `--apply`; a rerun changes no byte, a hook it does not own stays unless `--replace` (or the block's `replaces`) names it, and `--uninstall` removes its own ([ADR-0138](decisions/repo-process.md#adr-0138-the-plugin-installs-a-projects-coordination-hooks-into-its-client-settings)). `python plugin coord <repo> [--project <name>] [--apply] [--uninstall]` writes the coordinator and lane skills and the silent-terminal output style from the same block, the same way: a dry run unless `--apply`, a rerun changes no byte, a file it wrote is refreshed and one it did not write is kept. A rerun changes nothing: a skill file `install` wrote carries a marker line and is rewritten when it differs from the plugin's copy (listed under `updated`); a skill file without the marker is kept and listed under `kept`, with a note naming `--adopt`; an entry or server entry that exists is kept. It prints JSON whose `next` names the step after: edit the profile's draft lines, then `check`. Exit status: 0 done, 1 refused or failed, 2 not a git repository or a name taken; a refusal writes nothing. `check` runs each client entry it finds and exits 1 on a failed step, naming it. It also lists under `skills.stale` each marked skill file that differs from the plugin's copy (fix: rerun `install`) and under `skills.unmarked` each unmarked file at a plugin skill path that differs (fix: rerun `install --adopt`).

## Reviews

```sh
python orchestrator.py --proposal "Describe the change" --diff change.diff [--project <name>]
python orchestrator.py --proposal "Describe the header" --context header.h --header
python orchestrator.py --golden                     # 3 model fixtures, 7 guardrail units
python orchestrator.py --index ../qttune --no-llm   # build the context index; --index-out PATH for another tree
python -m tasks profile-init <repo> --name <name>   # draft a profile, its index and its projects.json entry
```

Exit status: 0 approved, 1 blockers stand, 2 usage error, 3 no decision
(a person reviews it). A record goes to `coach_artifacts/`. Another
codebase takes a profile ([portability_guide.md](portability_guide.md)).
A reviewer reply takes a median of 83 s on a 12 GB GPU.

## MCP server

```sh
python <repo>/mcp_server                                  # stdio; register this absolute path with the client
python -m mcp_server token add laptop --scope review      # HTTP tokens: add, list, revoke; --tenant
python -m mcp_server --http                               # 127.0.0.1:8765/mcp; non-loopback needs --certfile/--keyfile
LLMORCH_WORKER_ID=a python <repo>/mcp_server              # servers on one records directory share its jobs; without the id each takes a free worker slot, so a restart resumes its jobs at once
docker compose up -d                                      # server and Ollama; --profile tracing adds Jaeger
python -m mcp_server.tracing_prs havne --console          # demo: the latest reviewed head as a trace; --pr, --head, --new; LLMORCH_OTEL=otlp sends it to Jaeger (without docker: the all-in-one binary, OTLP http on 4318, UI on 16686, and OTEL_EXPORTER_OTLP_ENDPOINT=http://127.0.0.1:4318)
```

Tools: `review_diff`, `get_decision`, `list_decisions`, `cancel_review`,
`verify_findings`, and the board's `list_tasks`, `claim_task`,
`submit_result`, `rules_for_paths`, `new_worker_name`. Over HTTP the server adds
`/metrics`, `/healthz`, `/readyz`, a REST API under `/api`, and the
dashboard at `/ui/` (build it with `cd web && npm ci && npm run build`; the server logs a warning when `web/dist` is older than `web/src`). `python -m mcp_server token add <id> --scope admin` prints how to paste the token into the dashboard's token box; the Costs page needs the `admin` scope.
Limits, scopes, tenants and the audit log are in [ADR-0004](decisions/mcp-server.md#adr-0004-mcp-server-over-http-tokens-audit-log-and-limits) and [ADR-0012](decisions/mcp-server.md#adr-0012-tenancy-for-the-mcp-server); clients tried are in [mcp-clients.md](mcp-clients.md).

## Task board

Copy `projects.example.json` to `projects.json` (git-ignored); it names each project's root, rules, `github`, `worktrees`, `pool`, `pair`, `notify`, the claim leases, `pool.stale_minutes` ([ADR-0096](decisions/task-board-claims.md#adr-0096-the-reader-queue-moves-with-no-session-online)), `split` and the review lists ([ADR-0006](decisions/task-board.md#adr-0006-a-task-board-for-work-between-agents), [ADR-0022](decisions/task-board-claims.md#adr-0022-claim-lease-one-claim-per-worker-the-pool-as-fallback)). A local MCP client works as `stdio-<id>`, or as `stdio-<worker>` when the task tools pass `worker`, and a pattern `stdio` matches both ([ADR-0029](decisions/task-board-claims.md#adr-0029-a-worker-name-per-local-client)). `new_worker_name` returns a fresh `stdio-<id>` to pass as `worker` ([ADR-0030](decisions/task-board-claims.md#adr-0030-a-new-worker-name-tool)). With `split`, a claim by a worker it names splits a pull request read past its size line into parts of a few files each ([ADR-0025](decisions/task-board-splits.md#adr-0025-split-reads-for-a-worker-that-reads-large-diffs-in-part)). A pull request over the size cap whose lines mostly move is read by its unmatched lines unless `"moves": false` ([ADR-0102](decisions/task-board-splits.md#adr-0102-a-mostly-moved-pull-request-is-read-by-its-unmatched-lines)). `"index_reads": true` (off by default, the Fortieth Measurement's F1 and F4 in [ADR-0002](decisions/measurements-37-47.md#m-40-do-deterministic-context-claim-checks-and-demonstrated-blockers-fix-the-pull-request-reads)) gives each pull request read the definitions and callers of the names its changed hunks call or define, from the symbol index, as files it may quote (24 at most, listed by name under `index_context` in the claim), and splits a read by connection: hunks that call each other share a part of at most 400 changed lines. `"tribunal_shadow": true` (off by default, [ADR-0056](decisions/pr-reviews.md#adr-0056-pr-watch-posts-shadow-copies-of-pull-request-reads-for-the-tribunal)) has pr-watch post a copy of each pull request read whose diff passes the debate's input check, held for `tribunal*` as `shadow-pr-<n>`, outside the review. `"shadow_readers": ["tribunal*", "stdio*"]` takes its place and posts one copy per worker pattern, withdrawn when the pull request moves on.

```sh
python -m tasks submit --project <name> --kind large_diff_read --commit <sha> --base <sha> [--workers <pattern>]
python -m tasks submit --project <name> --kind second_read --commit <sha> --findings findings.json
python -m tasks get <task_id> --wait 600
python -m tasks list --state open [--claimable-by <worker>] [--finished-since <UTC>] [--poster <pattern>]
python -m tasks claim <task_id> --worker <name>
python -m tasks submit-result <task_id> items.json --worker <name> --note "..."
python -m tasks withdraw|reserve <task_id> ...
python -m tasks stranded [--minutes 30]                  # claims and split parts no worker is moving
python -m tasks hand-off <task_id> --to <prefix>         # reserve a read's unfinished tasks, print a brief per worker
python -m tasks rules --project <name> <path> ...      # the rule files that cover those paths
```

Exit status: 0 done, 1 refused or failed, 2 usage error. `profile-init` exits 2 when the name is taken, and 1 on any other failure, leaving no files and no `projects.json` change. `tribunal-worker` exits 1 when the debate gave no answer and the claim was released ([ADR-0055](decisions/pr-reviews.md#adr-0055-the-local-tribunal-as-a-board-worker-in-shadow)). Output is JSON on stdout. By day a live-model command waits for a quiet GPU (the profile's `gpu_quiet` block; `tribunal-worker` exits 0 without claiming when it is busy; `LLMORCH_GPU_GUARD=off` skips the wait) and unloads its Ollama models when it ends ([ADR-0088](decisions/review-pipeline.md#adr-0088-a-live-model-run-waits-for-a-quiet-gpu-by-day-and-unloads-its-models-when-it-ends)). With `LLMORCH_TAKE_GPU=<project>` set, a live-model run disables the project's `tribunal_task` (a scheduled task name in `projects.json`) first and, however it ends, enables and starts it again after the unload, logging one `gpu-hold:` line. `LLMORC_GH_TOKEN` names the account `pr-review` posts as ([ADR-0013](decisions/pr-reviews-flow.md#adr-0013-reviews-of-pull-requests-from-the-board)). `python -m tasks stop-writes on|off|status [--project P] [--reason TEXT]` (or the `stop_writes` MCP tool) halts every outward write at once, one project's with `--project`, while reads keep running ([ADR-0103](decisions/repo-process.md#adr-0103-one-switch-stops-every-outward-write)). `python -m tasks dispatch plan|fill|status|job <id>|fix <pr> --project P [--dry-run]` runs the follow-ups tagged `[ready: <model> <effort> [safety] [area=<word>] [slug=<word>]]` as headless client jobs, each in its own worktree and ending at a draft pull request: `plan` and `fill --dry-run` print what would start and what blocks the rest, `fill` starts a detached runner per free slot (the project's `dispatch` block holds `client`, `settings_flag` (and `mcp_flag`), `worktree_root`, `max_jobs`, `max_open`, `fix_rounds`, `min_free_gb`, `allowed_tools`, `budgets`, `deny_file`), `job` is the runner `fill` starts, and `fix <pr>` is the event handler that arms a clear non-safety pull request (never a safety one) or starts a fix job for a red, held or conflicted one ([ADR-0143](decisions/repo-process.md#adr-0143-a-dispatcher-runs-queued-roadmap-items-as-headless-jobs-each-ending-merge-ready)).

## Pull request reviews

([ADR-0013](decisions/pr-reviews-flow.md#adr-0013-reviews-of-pull-requests-from-the-board))

```sh
python -m tasks pr-watch-service --project <name> --drafts   # one pass: read, review, re-read, dismiss stale reviews
python -m tasks pr-submit --project <name> --pr <n> [--pair] [--fresh]   # post a read of a pull request
python -m tasks pr-reapprove --project <name> --pr <n>   # approve fix commits that touch only an approval's concern files, or a head the approval carries to across a merge of main or a rebase (ADR-0095)
python -m tasks pr-actions --project <name> [--red] [--move author|worker|reviewer|owner|checks]   # whose move each pull request waits on; an approved head with no auto-merge set is the owner's (ADR-0034); a failed check also red on main is labeled main's (ADR-0082)
python -m tasks pr-scorecard --project <name> [--since YYYY-MM-DD] [--json] [--main-ref REF] [--escape-labels FILE]   # posted reviews, blockers and how they ended, cost, waits, lapsed reads, and later fix commits that touch an approved pull request's lines (fetches origin/<branch> first; candidates; escapes only from the labels file, labeled per pull request and fix)
python -m tasks pr-watch-health --project <name>             # exit 1 with the problems; ends and reruns a stalled `watch_task`, or a pass silent past --silent-minutes, once (ADR-0013, ADR-0106)
python -m tasks pr-review --project <name> --pr <n> --refuted "N=how" | --confirmed "N=how" | --comment "reason" | --read-in-full all --how "..."
python -m tasks pr-hand-check-blocker --project <name> --pr <n> --head <sha> --finding N --confirm|--refute --reason "..." --quote "<code>" [--file F]   # a blocker pr-watch holds, checked by hand; pr-hand-check-waiting --project <name> lists them
python -m tasks pr-hold --project <name> --pr <n> --reason "..."             # or --release; a hand hold, which an escalation never places. Per project, `pr_labels` in projects.json names labels pr-watch answers on its pass with one comment and takes off: reread (a read of the head now), reread_full, hold, release (ADR-0101); `pr_modes` names the labels that set a pull request's mode, which stay on: check (report only, post nothing), threads_only (answer replies, no new read), drive (the default) (ADR-0129)
python -m tasks worker-pool --project <name> [--max 2]                       # hosted reads under the pool's daily cap; worker-pool-health: exit 1 with the problems, the budget line
python -m tasks lumo-keeper launch|status|once|watch|shortcut [--config F] [--dry-run]   # keep the Lumo desktop app working the board: launch with a loopback debug port (`shortcut` writes a Start Menu entry that starts Lumo through `launch`), nudge a stalled chat by rule, kill switch keeper/STOP (ADR-0089)
python -m tasks tribunal-worker --project <name>                             # a local debate answers one read held for tribunal*
python -m tasks merge-review --project <name> [--since ISO] [--ref origin/main] [--dry-run]   # one cold read of each commit merged in the last day
python -m tasks verify --project <name> <task_id> ... [--caller verify]     # a second model's check of stored blockers
python scripts/run_tasks.py ci-wait --project <name> --session <inbox> --branch <b> --sha <sha> [--run-id <id>] [--dispatch]   # --dispatch right after gh workflow run: wait on the workflow_dispatch runs at the commit (ADR-0100)
python scripts/run_tasks.py ci-watch --project <name>                         # one pass: CI results to their waiters and copied to the project inbox; one inbox line for each main push, its red streak named (ADR-0082); prints skipped while the webhook service covers it and a pass ran within 15 minutes (ADR-0085)
python scripts/run_tasks.py gh-webhook --project <name> [--port 8775]          # listen on 127.0.0.1 for the events gh webhook forward delivers; each runs its hook at once, a push to an open pull request's branch registers its CI waiter, signed by GH_WEBHOOK_SECRET when set (ADR-0085); a project whose notify entry has "ci_line": true gets one inbox line per finished workflow run instead (ADR-0134)
python scripts/run_tasks.py gh-webhook-service --project <name> [--install [--apply]]   # keep the listener and gh webhook forward running with a stored secret, on Windows in one job that ends with the service; --install prints the schtasks commands, --apply runs them (ADR-0085)
python -m tasks pr-notify-inbox --project <name> [--to <inbox>]              # a session's SessionStart hook
python scripts/main_pull.py [--when-green --session <inbox>]   # CI-gated pull of the serving checkout; --when-green detaches: wait on CI, pull if green and unclaimed, tell the session
python scripts/land.py check <branch> <sha> --project <name> --lane <lane> [--lane-inbox <file>]  # record a hand check; its CI line lands the branch on dev and pulls (ADR-0144)
sh scripts/main_ref_guard.sh install [--apply]                           # dry run, or write the main checkout's ref guard hook (ADR-0086)
python -m tasks pr-hand-check --project <name> --pr <n> --head <sha> --body-file <f> [--blocker "..."]   # record a hand check
python scripts/approve_at_green.py <n> --head <sha> --body-file <f> --session <inbox>   # detached, after a recorded hand check: approve at green under the signed rule (ADR-0063)
scripts/aag_launch.ps1 <n> <sha> <body-file> <inbox> [-Project <name>]   # start approve_at_green from a fresh worktree of origin/main; `python scripts/sign_approval.py --repo R --pr N --head SHA --key K` prints a signed approval comment that pr-watch records (ADR-0108)
```

Finding numbers in `--refuted` are 0-based; a delta read's earlier
findings start at 100, side B of two first readers at 200, a scoped full
read at 400. A refutation carries to later heads while its quoted lines
are unchanged ([ADR-0026](decisions/pr-reviews-gating.md#adr-0026-a-refutation-carries-to-later-heads)).
With `"check_blockers": true` in the `pool` entry, a
blocker holds only when the pool's other model supports it; otherwise it
is a concern.

The pool's budget line names the cap (`daily_usd` plus
`light_overflow_usd`) and the day's three costliest pull requests; a pass
reserves each read it takes at that pull request's last full read, or the
model's median, before it takes the next
([ADR-0023](decisions/task-board-workers.md#adr-0023-the-pool-reserves-its-reads-estimates-the-budget-line-names-the-cap)).

pr-watch reads a pull request's later head once its checks finish or 15
minutes pass since it first saw the head; a head replaced before then is
skipped, one in three with an unposted light-model shadow read. A later
read is full only past 400 changed lines or half the pull request since
the last full read, and on every head of a `safety` or `abi` pull request
([ADR-0024](decisions/pr-reviews-gating.md#adr-0024-settled-heads-and-rare-full-reads)). `"pr_daily_usd"` in the `pool` entry flags a pull request whose pool
spend passes it in a day, once, in the pool log and to the project's
inbox; its reads go on ([ADR-0045](decisions/pr-reviews.md#adr-0045-a-per-pr-flag-not-a-cap)).
`"only_shadow_copied": true` in the `pool` entry, with `"sample_usd"` and
`"sample_since"` (a time with its UTC offset), claims only reads at heads
with a tribunal shadow copy until the done reads since then cost the cap
([ADR-0072](decisions/task-board-workers.md#adr-0072-the-pools-shadow-only-mode-reads-shadow-copied-heads-under-a-sample-cap)).
`"command": ["<python>", "<repo>/scripts/openai_chat_cli.py", "--base-url", "<url>", "--key-env", "<VAR>", "--model", "{model}"]`
with `"prices": {"<model id prefix>": {"input": 1.5, "output": 5, "cache_read": 0.3}}`
(dollars per million tokens) in the `pool` entry reads through any
OpenAI-compatible endpoint, the key coming from the environment variable and
each call priced from its tokens; `"estimate_from_prompt": true` prices a failed
call with no counts from the prompt's bytes and the command's `--max-tokens`,
which that field requires with a price table
([ADR-0074](decisions/task-board-workers.md#adr-0074-the-pool-can-read-through-an-openai-compatible-endpoint-priced-from-tokens)).
`"cache_order": true` (or `{"on_days": ["2026-12-24", ...]}`, the local dates it is on) in the `pool` entry puts a diff read's diff before its task lines and
runs one head's reads on one model in turn, so later ones hit the prompt cache; each ledger
row carries the call's token counts ([ADR-0130](decisions/task-board-splits.md)).

`"uncopied_route"` in the `pool` entry (`command` with `--max-tokens N`, `model`,
`prices`, `"estimate_from_prompt": true`, `daily_usd`) reads, while the shadow-only
mode is on, the heads with no shadow copy through a hosted endpoint under its own day
cap, never a copied head. A failed route read reopens at once for the next pass;
a head with two route failures, and every uncopied head once an HTTP 402 or 429
turns the route off for the local day (one inbox line), go to the pool
([ADR-0077](decisions/task-board-workers.md#adr-0077-the-pool-can-read-heads-with-no-shadow-copy-through-a-side-route)).
`merge-review` reads each merged commit once through that route's command and
model, whatever the shadow-only mode, under `"merge_review": {"daily_usd": 5}`
in the `pool` entry, its own ledger key; it posts nothing, keeps a record per
merge and a dated digest, and sends one inbox line when it finds anything
([ADR-0080](decisions/task-board-workers.md#adr-0080-each-commit-merged-to-the-main-line-gets-one-cold-read-through-the-side-route)).

Scheduled tasks on Windows (from `cmd.exe`; wrap the command in
`conhost.exe --headless` to hide the window):

```bat
schtasks /Create /TN "llmorch pr-watch <name>" /SC MINUTE /MO 5 /RU %USERNAME% /RP * /F ^
  /TR "\"<python.exe>\" \"<repo>\scripts\run_tasks.py\" pr-watch-service --project <name> --drafts"
schtasks /Create /TN "llmorch worker-pool <name>" /SC MINUTE /MO 2 /F ^
  /TR "\"<python.exe>\" \"<repo>\scripts\run_tasks.py\" worker-pool --project <name>"
schtasks /Create /TN "llmorch merge-review <name>" /SC DAILY /ST 02:30 /F ^
  /TR "\"<python.exe>\" \"<repo>\scripts\run_tasks.py\" merge-review --project <name>"
schtasks /Create /TN "llmorch ci-watch <name>" /SC MINUTE /MO 1 /F ^
  /TR "\"<python.exe>\" \"<repo>\scripts\run_tasks.py\" ci-watch --project <name>"
schtasks /Create /TN "llmorch pr-watch-health <name>" /SC MINUTE /MO 15 /F ^
  /TR "powershell.exe -NoProfile -WindowStyle Hidden -ExecutionPolicy Bypass -File \"<repo>\scripts\pr_watch_alert.ps1\" -Project <name> -Python \"<python.exe>\""
```

`/RP *` lets the pr-watch task run while logged off; new tasks start only
on AC power unless that condition is cleared. `gh-webhook-service --install --apply` creates the
logon and repeating tasks for the webhook listener and forwarder. `python -m tasks services-install [--config F] [--apply]` prints, or with `--apply` registers, the `llmorch lumo-keeper` and `llmorch mcp-http` tasks (task XML: at logon, every 5 minutes, one instance, restarted on failure, `conhost --headless`, started in the repository folder); run it from an ordinary prompt, and set the MCP server's variables in the user environment.

## Agent tools

Short answers with no model ([ADR-0007](decisions/agent-tools.md#adr-0007-deterministic-tools-for-hosted-agents),
[ADR-0027](decisions/agent-tools-github.md#adr-0027-a-pull-requests-failing-ci-jobs-for-agents),
[ADR-0038](decisions/agent-tools-github.md#adr-0038-each-failed-ci-jobs-first-error-with-its-context) and
[ADR-0071](decisions/agent-tools-github.md#adr-0071-every-common-ci-call-shape-answers) for `ci`,
[ADR-0039](decisions/agent-tools.md#adr-0039-run-a-build-or-test-command-keep-its-log-print-a-summary) for `run`,
[ADR-0040](decisions/agent-tools-github.md#adr-0040-a-pull-requests-open-review-items-checked-at-its-head) for `review`,
[ADR-0041](decisions/agent-tools.md#adr-0041-the-tests-a-change-names) for `affected`,
[ADR-0046](decisions/agent-tools.md#adr-0046-whether-a-change-only-moves-lines) for `moves`,
[ADR-0047](decisions/agent-tools-fixes.md#adr-0047-a-merges-conflicts-dry-run) for `conflicts`,
[ADR-0121](decisions/agent-tools-fixes.md#adr-0121-unslop-checks-a-ranges-added-lines-for-generated-text-tells) for `unslop`,
[ADR-0150](decisions/agent-tools-fixes.md#adr-0150-one-shared-prose-rule-module-serves-the-docs-lint-unslop-commit-messages-pull-request-text-and-posted-reviews) for `prose-check`, [ADR-0152](decisions/agent-tools-fixes.md#adr-0152-a-weekly-no-model-cleanup-gathers-a-projects-deterministic-findings-into-one-branch-and-one-pull-request-body) for `weekly-cleanup`,
[ADR-0049](decisions/agent-tools-github.md#adr-0049-every-open-pull-request-on-one-line) for `prs`, [ADR-0057](decisions/agent-tools-fixes.md#adr-0057-a-releases-trigger-and-steps-dry-run-first) for `release`,
[ADR-0058](decisions/agent-tools-fixes.md#adr-0058-a-pull-requests-fix-plan-dry-run-first) and [ADR-0059](decisions/agent-tools-fixes.md#adr-0059-a-pull-requests-fix-applied) for `fix-pr`,
[ADR-0060](decisions/agent-tools-github.md#adr-0060-a-tests-or-jobs-ci-history-on-a-branch) for `flake-history`,
[ADR-0061](decisions/agent-tools-fixes.md#adr-0061-restacking-a-branch-after-its-parent-squash-merged) for `restack`,
[ADR-0070](decisions/agent-tools.md#adr-0070-a-lanes-start-footer-and-one-coordination-row-without-a-model) for `brief` and `board`,
[ADR-0078](decisions/agent-tools.md#adr-0078-a-projects-cheap-ci-checks-run-locally-before-a-push) for `precheck` and `adr-next`,
[ADR-0079](decisions/agent-tools.md#adr-0079-which-lane-and-worktree-hold-a-pull-requests-branch) for `owner`, `lane-status` and `lanes`,
[ADR-0081](decisions/agent-tools.md#adr-0081-one-digest-of-a-coordinator-round) for `round`, [ADR-0098](decisions/agent-tools.md#adr-0098-which-roadmap-follow-ups-probably-landed-already) for `followups`, [ADR-0104](decisions/agent-tools.md#adr-0104-prune-removes-finished-worktrees-and-branches-by-their-pull-request) for `prune`, [ADR-0120](decisions/agent-tools-fixes.md#adr-0120-one-read-only-health-digest-of-the-review-loop) for `health`, [ADR-0122](decisions/agent-tools-fixes.md#adr-0122-one-session-start-check-before-new-work) for `start`, [ADR-0126](decisions/agent-tools-fixes.md#adr-0126-quality-grades-per-area-from-data-alone) for `grades`, [ADR-0128](decisions/agent-tools-fixes.md#adr-0128-a-router-picks-the-reader-per-class-from-measured-cells-in-shadow) for `router`, [ADR-0107](decisions/agent-tools.md#adr-0107-one-lines-history-its-commit-pull-request-review-cited-adrs-and-later-commits) for `why`, [ADR-0109](decisions/repo-process.md#adr-0109-a-codebases-legibility-to-agents-in-seven-pass-or-fail-metrics) for `legibility`, [ADR-0123](decisions/agent-tools-fixes.md#adr-0123-a-rule-to-enforcer-map-shows-which-rules-only-prose-holds) for `rules-map`, [ADR-0127](decisions/agent-tools-fixes.md#adr-0127-prose-rules-get-deterministic-checks-where-their-text-allows) for `rule-check`, [ADR-0124](decisions/agent-tools-fixes.md#adr-0124-the-open-work-list-is-data-that-lanes-take-and-finish-and-cannot-reword) for `roadmap`, [ADR-0125](decisions/agent-tools-fixes.md#adr-0125-a-doc-check-finds-claims-the-code-and-records-no-longer-back) for `doc-check`, [ADR-0132](decisions/agent-tools-fixes.md#adr-0132-a-feature-index-is-read-from-a-ref-by-rule-never-by-a-model) for `features`); each takes `--json` and runs as `python <repo>/agent_tools` from anywhere.

```sh
python -m agent_tools ctest <log>        # what failed, where, and whether its binary is stale
python -m agent_tools build <log>; python -m agent_tools tests <log>   # each failed step's first error; a pytest or unittest log
python -m agent_tools stale --build-dir <dir>; python -m agent_tools findings <file> --repo <clone> [--commit <sha>]
python -m agent_tools mutants <plan.json> --worktree <dir>   # --recover after a run that died
python -m agent_tools where <symbol> [--repo <clone>] [--commit <sha>]
python -m agent_tools why <file:line> [--repo <clone>] [--at <rev>]   # one line's history, read only: its blame commit, that commit's pull request through gh, the recorded review and its blockers, the ADRs cited and the later commits that rewrote the line
python -m agent_tools legibility [--repo <clone>] [--config <file>]   # 7 agent-legibility metrics from the tracked files, each PASS or FAIL with its file and fix; layout in agent_tools/legibility.json, then the checkout's .legibility.json
python -m agent_tools ci <N|#N|url|run id|sha> [--repo OWNER/NAME | --project P] [--superseded]   # failing jobs of each workflow's newest run, via gh; a run id or URL reads its pull request, or the run alone when it has none (a push to main); a sha (7 to 40 hex digits) or commit URL reads that commit's runs; from another checkout, the default project's
python -m agent_tools ci <pr>   # under each failed job, the lines naming its failure when the log is a flake gate, docs size, clang-tidy size baseline or gtest failure: case and stderr, FAIL line, baseline line, file:line with Expected and Which is; with --errors also each job's failing step and a few lines around its first error, about 1 KB
python -m agent_tools ci-cost <N|#N|url|run id> [--repo OWNER/NAME | --project P] [--json]   # one pull request's runner minutes per workflow and job, queue wait, canceled, superseded and red runs with the first failing step, review rounds, and time from the first push to merge-ready; `--since YYYY-MM-DD [--limit 20]` gives medians and the five worst over the merged ones; read only, no model (ADR-0148)
python -m agent_tools health [--project P]   # is the review loop working, read only and no model: each service's last pass and result (stale past its period), reads waiting and held for a down worker, the keeper STOP and the route it takes out, pool budget left, open holds; one OK/WARN/FAIL line, each problem naming its file and fix; exit 0, 1 or 2; periods in the project's `health` block; `python -m agent_tools health-digest --to P [--dry-run]` sends every project's health to one inbox only when a verdict or problem set changed, and warns of a running service with no scheduled task to restart it ([ADR-0155](decisions/agent-tools-fixes.md#adr-0155-one-health-digest-of-every-project-reaches-an-inbox-only-when-it-changes))
python -m agent_tools start [--project P] [--no-fetch]   # the first command of a session, read only and no model: where this checkout stands, stale shas, branches, pull requests and paths in the notes file's section, a smoke run (`scripts/smoke.py`), the health verdict; one OK/WARN/FAIL line (FAIL only for a smoke failure); exit 0, 1 or 2; config in the git-ignored `.agent_tools/start.json` (copy `start.example.json`) or the project's lanes.json `start` block
python -m agent_tools usage [--since YYYY-MM-DD] [--caller C]   # calls per caller; a tool's --caller C or AGENT_TOOLS_CALLER names it, else the git repository's name
python -m agent_tools run [--log <file>] [--cwd <dir>] [--timeout 1800] -- <command> [args]   # full log to a file, about 1 KB of summary; run -- ssh <host> "cd <build> && timeout 1700 ctest --output-on-failure": the digest is the same as on the host, with or without -tt; --timeout stops only the local ssh
python -m agent_tools turn [--queue <q>] [--whole|--build-only|--tests-only|--run|--build-lock] [--result <file>] [-- args]   # the profile's verify commands through the machine's test lock: the build in the machine-wide build slot (one build at a time across every queue, a priority run first in line; a waiter prints the line and the holder when they change), then the test command locked, first come first served; --run runs the command after -- locked; --build-lock runs the command after -- alone in the build slot, and a command nested inside a held slot (env AGENT_TOOLS_BUILD_LOCK, a nonce the holder wrote) runs at once and may not take the test lock; lanes.json turn.min_free_gb (GB, default off) makes a build wait for free memory, up to turn.min_free_wait_s (600), and names the biggest holder; the queue files are the shell turn scripts' own ([ADR-0116](decisions/agent-tools-fixes.md#adr-0116-a-per-machine-test-lock-runs-a-projects-verify-commands), [ADR-0139](decisions/agent-tools-github.md#adr-0139-one-machine-wide-build-slot-keeps-builds-from-running-beside-each-other))
python -m agent_tools mutate-changed [--project <name>] [--repo <checkout>] [--base <ref>] [--json]   # the project's CI mutation gate on the branch's changed lines before a push, one --run turn: the project's mut_gate selftest and plan (merge base of --base, default lanes.json mutate.base, and HEAD), mut_lines run in WSL, mut_gate judge; prints `plan: N lines`, a line per survivor (file:line, the mutant, the cases run) and the judge's summary; exit 0 clean, 1 a judged survivor, 2 cannot run with the reason (uncommitted tracked changes, vcan0 down with the fix command, a script failing, an unreadable verdicts file), 3 incomplete (a planned line not judged inside mutate.stop_after, default 4800 s, CI's four shards of 1200 s; the lines are listed), 130 interrupted; zero planned lines exit 0 at once; not in the pre-push hook (ADR-0136)
python -m agent_tools review <pr> [--project <name>] [--head <sha>]   # open review items, each holding at the head or not, about 1 KB
python -m agent_tools affected <base>..<head> [--repo <clone>]   # the ctest -R pattern and pytest node ids the changed files name, and each test line (any language or platform) still holding a literal the range removed
python -m agent_tools moves <base>..<head> [--repo <clone>] [--ignore-whitespace] [--max-new N]   # whether every removed line is added back, and the new lines, about 1 KB
python -m agent_tools unslop <base>..<head> [--repo <clone>] [--json]   # prose-rule findings in the added lines of Markdown files and in each commit message of the range, each as file:line, its rule and its fix (the rules of `prose_tells.py`, plus the repository's `prose_rules.json`); no model, report only
python -m agent_tools prose-check [--repo <clone>] [--range <base>..<head>] [--pr N | --title T --body-file F|-] [--json]   # the same rules over commit messages and a pull request's title and body (read through gh for --pr); exits 0 with findings, so a land script can call it; `precheck` adds the same as a `prose` warning
python -m agent_tools weekly-cleanup <project> [--days N] [--apply] [--body-file F] [--json]   # the project's trunk read in a worktree: prose, stale-pin and doc-check findings of the last N days (weekly_cleanup.trunk, days, branch; needs worktrees); --apply commits the keyboard-character fixes on a new branch and prints the push command, never pushing; the pull request body is printed or written
python -m agent_tools conflicts <pr|branch> [--onto main] [--repo <clone>] [--resolve-changelog]   # a merge's conflicts, dry-run, one line a file; a CHANGELOG union file
python -m agent_tools prs [--repo OWNER/NAME | --project <name>]   # one line per open pull request: head, whose move, merge state, red and pending checks, last review, hold
python -m agent_tools release [--project <name>] [--version X.Y.Z]   # a release's trigger and each step, a dry run: nothing written to git or GitHub
python -m agent_tools fix-pr <pr> [--project <name>] [--apply]   # one step per conflict hunk, red job and review item, each by a named rule or for a model with its input; a dry run; --apply runs that plan in the config's fix worktree: rules, one capped pool call per model step, the gate, then a push with no force
python -m agent_tools flake-history <case|job> [--branch main] [--runs 10] [--project P]   # each recent commit of the branch: pass or fail, the first red, whether pull request CI runs the job, one known-flakes line drafted and not written
python -m agent_tools restack <branch> [--onto main] [--name N] [--project P] [--apply]   # a stacked branch replayed onto main without the commits a squash merge already put there: kept and dropped commits, the first conflict's files, the old pull request; a dry run, and with --apply it pushes the replay to a fresh branch (no force, never main) and opens a pull request with the old title and body; never closes the old one
python -m agent_tools followups [--project <name>] [--no-fetch]   # each roadmap follow-up line as likely-landed, maybe or open, from the project's trunk history (merged pull requests it cites, commits touching its files and naming its symbols), the evidence commit under each; reads the project's followups.json; never edits the roadmap
python -m agent_tools roadmap list|take <id> --lane L|done <id> --sha S|check [--project <name>] [--json]   # the project's open-work list (the `roadmap` block's JSON file): lanes only take and finish items, `done` needs a sha the trunk holds; check exits 1 on a vanished item, a reworded one or a duplicate id or rank; `add`, `intake` (a new open item from --title, --size and --tags, the id from the title, last rank; a duplicate id or title is refused), `rank` and `snapshot` need --coordinator (ADR-0124, ADR-0133)
python -m agent_tools measure next|check M-NN [--root <checkout>] [--json]   # next: the next M-NN, its file and index section; check: exit 1 on a registration commit that holds more than the entry, its index bullet and STATUS.md, a sample file added before it or a result with no decision (ADR-0133)
python -m agent_tools grades [--project <name>] [--since YYYY-MM-DD] [--explain AREA] [--write [FILE]] [--json]   # one quality grade per area (config areas, route areas or top folders) from the stored records and git alone: blockers valid or refuted, escape candidates, churn and reverts per fixed thresholds in agent_tools/grades.json; --explain lists the records and commits behind a row, --write stores the nightly JSON beside the records; no model
python -m agent_tools router [--project <name>] [--since YYYY-MM-DD] [--explain CLASS] [--write [FILE]] [--json]   # per diff class and reader (pool model, Lumo, tribunal) the reads, valid blockers, escape candidates and cost from the stored records, the ledger and git, and the reader the router would pick for each today's reader; --write stores router/<project>.json, which a project with `"router": {"mode": "shadow"}` reads to record its pick beside each route; no model, changes no choice
python -m agent_tools doc-check [paths] [--project <name>] [--root R] [--json]   # claims in the project's committed docs that the code and records no longer back, no model: links and anchors, cited paths, `python -m` and script commands with their subcommands and flags (read from the parsers' syntax trees), ADR numbers (missing or replaced), calls and constants no source has, and the versions and counts the project's `doc_check` block in projects.json names; each finding is file:line, the claim, what is true now and the fix; exit 1 on any finding, 2 on a bad config
python -m agent_tools features [--project <name>] [--ref REF] [--root R] [--file F] [--write] [--check] [--touching PATH...] [--json]   # the project's feature index read from a git ref, no model and no fetch: each command word and page with its entry point, files, core files behind a command (include closure), tests, docs and ADRs, from the dispatcher table, the pages and the headers' Testing lines; --write stores features/<project>.json beside the records, --touching PATH... lists the features whose files or core files include those paths, --check exits 1 naming each feature missing, gone or changed since (2 on a bad config or ref)
python -m agent_tools rule-check [list|all|<name>] [--project <name>] [--root <checkout>] [--commits <range>] [--json]   # a deterministic check of a prose rule on a checkout, no model: list names them, a name or all runs them, each finding names the file, line and fix; the project's `rule_checks` file in projects.json sets the checks; a map entry names `python -m agent_tools rule-check <name>` as its enforcer
python -m agent_tools context-cost [--project P | --config FILE] [--root DIR] [--role R] [--json]   # bytes and estimated tokens (bytes/4) a session loads before its first turn, per role, one line per source biggest first, then the total; sources from the project's `context_cost` block: `file` (`imports` follows @path), `skills` (name and description only), `command` (its stdout); an unreadable source prints unread, not zero (exit 1); no model; ADR-0145
python -m agent_tools mistakes [--project P] [--since DATE] [--min N] [--limit N] [--json]   # repeated mistakes mined from what the project records, no model, nothing written: refuted blockers (hand checks and withdrawn concerns), red CI causes (the CI log), fix and revert subjects on the trunk, review follow-ups; grouped by cause (a file, job or scope plus the rarest phrase that repeats), a group at --min (default 3) or above is one line: count, first and last date, two example ids and a proposed check, the top 20 in text (`--limit`) and all with `--json`; sources from the project's `mistakes` block; ADR-0147
python -m agent_tools rules-map [list|check] [--project <name>] [--json]   # each rule of the project's agent doc and rules folder (bullets and table rows) with what enforces it, from the map file the project's `rules_map` block names: a check command, `test:<path>::<name>` or `prose` with a reason; list flags an enforcer that no longer exists; check exits 1 on a rule with no entry or a prose entry with no reason, each line naming the fix
python -m agent_tools brief --lane <name> (--task-file <file> | --pr <number>) [--project <name>]   # the lane's start footer from the profile's lanes.json: the template with the lane, the task and the tools checkout; no model; with --pr the task is built from an open pull request, read only: branch, head, the worktree holding it, holding review items as file:line, red CI jobs with their first error and whether main is red too; at most 2,000 bytes; exclusive with --task-file
python -m agent_tools fuzz <N|#N|url|run id> [--project <name>] [--harness H] [--out DIR] [--json]   # a red fuzz job's crash from CI's artifact, read only through gh: harness, unit size and hex head, the verdict, the harness's own stack frames and the command that reruns the saved unit; at most 1,300 bytes; reads the project's fuzz.json
python -m agent_tools fuzz <pr> --rerun [--checkout <dir>] [--timeout S]   # builds the harness in a checkout at the run's commit on WSL or Linux and runs the unit; names what is missing instead of building a toolchain
python -m agent_tools owner <pr> [--project <name>]   # five lines: the pull request's branch and head, the worktrees holding the branch or detached at the head (locked, dirty), the lanes naming it in the coordination file, the fix when a worktree blocks a checkout; read only
python -m agent_tools lane-status <lane> [--project <name>]   # one line per worktree the lane holds, newest commit first: the one its Sessions row names (branch, folder, @sha, else a pull request's branch through gh) and those stacked on it that no other row names, each with its last commit's age, ahead or behind its upstream, the verify-turn slot it holds or its queue place (lanes.json status.verify_dir) and a precheck or pre-push hook running in it; read only
python -m agent_tools lanes [--project <name>] [--all]   # the same for every Sessions row and each busy worktree no lane holds (--all: every one), a worktree's lane read first from agent_tools-lane in its git directory, plus uncommitted changes, the logs written in the last 10 minutes, else the newest (lanes.json status.log_dir) and the open pull request with its CI from one gh pr list; push state as of the last fetch; read only; lanes --cleanup [--apply] is a dry run classing each worktree by merge state, unpushed and uncommitted work and board row as remove or keep, never removing unpushed work
python -m agent_tools prune [--project <name>] [--branch <b>] [--apply] [--install]   # a dry run: each worktree and each local branch no worktree holds as remove or keep with its reason, judged by its pull request on GitHub (merged or closed, none open; detached board-claim-* and agent-* leftovers), kept when dirty, locked, named by a lane file or a Sessions row, a base or the default branch; --apply tags an unpushed tip as prune/<branch>-<date>, removes the tree and deletes the branch, logging under the records; --install prints the nightly task and a land-script line, registering nothing; `tidy [--project <name>] [--days N] [--force] [--apply]` is the same for the clutter agents leave: a dry run of the clutter agents leave: untracked, non-ignored files at the repository root and `tmp`, `temp` or `scratch` folders unchanged for N days (7) and named by no Sessions row, worktrees `prune` would remove plus those with no pull request, no commit for N days and no lane (a lane file older than N days no longer holds), and files past `tidy.out_days` (14) in the out folders (`tidy.out_dirs` or `status.log_dir` before `{tree}` in lanes.json); never a tracked file, a dotfile or a worktree a session wrote to in the last day; --force also removes dirty worktrees (the branch stays); --apply deletes, refusing while STOP_WRITES is set ([ADR-0156](decisions/agent-tools-fixes.md#adr-0156-agent-clutter-is-tidied-by-age-and-owner-and-kept-out-of-repository-roots))
python -m agent_tools round [--project <name>]   # one digest under 1.5 KB for a coordinator round: the coordination file's Now and Sessions, the action queue, each open pull request's head, review, holding items and first CI error, main's push CI, and the file's drift from GitHub, with an idle lane suggested for each pull request no lane holds that waits on its author; a failed part says so; read only
python -m agent_tools board set-row <key> <text> [--project <name>] [--apply] [--dry-run]   # one row of the coordination table, found by its first cell, replaced in place; refuses an unknown key or a file past its line limit; a tracked file is a dry run until --apply; board check [--hook] checks the board against its lanes.json rules (exit 2 naming each problem), board session <key> <text> [--cell C=T] and board replace <old> <new> edit it inside them, trimming the trim section first
python -m agent_tools precheck --install-hook [--project <name>] [--repo <checkout>] [--apply]   # prints the pre-push hook; --apply writes it, a hook this tool did not write is moved to pre-push.local and run first; LLMORC_DIR overrides the installing checkout's root; when the git push that ran the hook is gone before the precheck ends the lane gets one inbox line with the verdict and the sha, nothing having been pushed (ADR-0149); lanes.json precheck.compile_db (or --compile-db) points clang-tidy at a WSL build's compile_commands.json, a pre-push run skips clang-tidy that cannot run and fails when the checkout has no precheck
python -m agent_tools precheck [<base>..<head>] [--project <name>] [--repo <checkout>]   # no range: the trunk to HEAD (origin/main; the local main or master when there is no origin, with a note, ADR-0119); with no ci.yml it runs lanes.json precheck.checks and unslop on the range instead of ci.yml's lines; a local base behind its origin/ ref is read from the remote and said so; the project's cheap CI checks run locally: its docs, comment and file-length scripts from ci.yml's lines, and clang-tidy on the changed C++ (a linked worktree with no compile database borrows the main worktree's and skips a file that database cannot build, with the reason), and a `stale-pins` warning (exit 0) for each test line still holding a literal the range removed, and a `weakened-tests` warning (exit 0) with file:line and the fix for each test case the range deletes, each changed test file with fewer assertions and each loosened assertion (lanes.json precheck.test_paths names the test files; a `Tests-pruned: <reason>` line in a commit message of the range turns it into a note, ADR-0140), and a `generated-<name>` result for each generated file whose inputs or outputs the range touches (the project's own check for it from lanes.json precheck.generated: a warning when stale with the regenerate command, exit 1 only with generated.fail, skipped when a required build is missing, ADR-0141), and, with lanes.json precheck.parity, the CI-first checks: the affected suites built with coverage in the machine build slot and under the test lock (precheck.parity.jobs caps the build's -j, ADR-0149), the project's diff-coverage judge on their report and the mutation gate, each a warning for the section's warn window and a failure after it only when the log holds enough compared pairs with few false alarms, with each local result logged and `--parity-report` setting it beside CI's for the same sha (ADR-0142); one line per check after a `repo:` line; head is the checkout's HEAD; no --repo: the project's checkout holding this folder (a worktree or a clone of its origin), else its root; a docs-cap warning names each other open pull request editing a changed doc near its docs_size cap; agent_tools pre-land [--base origin/main] runs it against the trunk, then rebuilds the branch's last merge of the trunk (its conflicted files' targets through lanes.json preland.build) and runs the cases those files name; it never pushes
python -m agent_tools adr-next [--project <name>] [--repo <clone>] [--dir docs/adr]   # the next free ADR number: the highest heading on GitHub's main or added by an open pull request's diff, plus one; each claim and collision by pull request; read only
```

Exit status, by tool (an unreadable input, repository, range or `gh` answer is 2 for each):
- `ctest`, `build`, `tests`, `stale`, `findings`, `mutants`: 1 when a test failed, a binary is stale, a finding fails a check or a mutant survived; `tests` also exits 2 when the log holds no run; `mutants` exits 3 when a mutated file could not be restored.
- `where`: 1 when nothing at the commit defines the symbol; `why`: 1 when no pull request lists the line's commit; `legibility`: 1 when a metric fails; `affected`: 1 when a changed file names no test; `ci`: 1 when a workflow's newest run is red; 3 when the branch has no workflow runs yet.
- `run`: 1 when the command failed or timed out or the digest names a failure; 2 when it cannot start. `review`: 1 when an open item holds at the head; 2 when no review is posted. `turn`: the failing command's status, 130 when interrupted.
- `precheck`: 1 when a check fails or cannot run (clang-tidy missing or another version included; no compile database, or a file a borrowed one cannot build, is a skip), 2 when the repository or range cannot be read; the docs-cap warning never fails it. `adr-next`: 1 on a collision or an ADR diff GitHub sent no patch for, 2 when the clone lacks GitHub's main. `pre-land`: 1 when the precheck, the merge's build or a named case fails.
- `moves`: 1 when a removed line is not added back or more lines are new than `--max-new` allows; `unslop`: 1 when a rule hits, 2 when the range cannot be read; `prose-check`: 0, or 2 when an input cannot be read; `weekly-cleanup`: 0, or 2 when a setting or the checkout cannot be used; `conflicts`: 1 when the merge conflicts; `prs`, `followups`, `lanes`: 0, or 2 when `gh`, the records, the roadmap or the project cannot answer; `prune`: the same, and 1 when an action failed; `roadmap`: 1 when a take, done, add or rank is refused or check finds a problem, 2 when the config or file cannot be read; `rule-check`: 1 on a finding, 2 for an unknown name, a project with no `rule_checks`, a missing folder or an unreadable commit range; `mistakes`: 1 when a source is unread, 2 when the block or an option cannot be used; `context-cost`: 1 when a source is unread, 2 when the config cannot be used; `rules-map check`: 1 when a rule has no entry or a prose entry has no reason, 2 when the config or map cannot be read; `lane-status`: 1 when the row names no worktree, 2 for an unknown lane.
- `release`, `fix-pr`, `flake-history`, `restack`: ADR-0057, 0058, 0059, 0060 and 0061 give each one's. Every call but `usage` appends one line to the local usage log, naming its caller.

Output is short text on stdout, about 2,000 tokens at most, and says what it left out; `--json` gives JSON.

No tool calls a model but `fix-pr --apply`. `ci`, `why`, `review`, `prs`, `owner`, `lane-status`, `lanes`, `prune`, `tidy`, `release`, `fix-pr`, `flake-history`, `adr-next` and precheck's docs-cap warning read GitHub through `gh`, read-only; `restack --apply` also pushes a fresh branch and opens a pull request; `conflicts` fetches a pull request's commits and `followups` the trunk's, each writing no ref. `mutate-changed` copies the tracked tree to WSL and mutates that copy, writing nothing in the checkout. Only `mutants` writes in the project (the mutated file, always restored) and `prune --apply` changes the clone's worktrees, tags and local branches, and `tidy --apply` also removes untracked root files and expired out-folder files, and `precheck` keeps a marker in the checkout's git directory while it runs. `run` writes its log, `conflicts` a CHANGELOG union under `logs/`, `release` its state file and `fix-pr` a log line under the records; the rest only read.

## Measurements

The eval harness runs ADR-0002's measurements; each module's `--help` lists its subcommands.
```sh
python -m eval_harness.round1 run|score ...      # round-1 samples and their scorer; run --journal <file> keeps each finished sample and replays it on a rerun with the same inputs and versions (corpus run too)
python -m eval_harness.corpus list|run|score     # the corpus; --manifest docs/fixtures/corpus_v2.json for v2; --profile profiles/<name> for list and run on another codebase's prompts and layers; score reads engineer records as blockers #n, hedge-demoted #hn, concerns #cn and questions #qn: a blocker needs a label, a concern or question only when it states a known bug
python -m eval_harness.replay ...                # re-judge archived replies, no model; --corpus judges each fixture's records against its own diff, an item valid when a label is a known bug of the fixture or a class the labels call valid
python -m eval_harness.redteam plan|build|replay|scan   # the injection fixtures (--manifest docs/fixtures/redteam_m38.json for the 38th); replay <records> re-judges round-1 records under j10 and j11 and gives each one's verdict under j14 and j15; scan <prs.json> <dir> runs the addressed-text detector over gh pr bodies and <number>.diff files
python -m eval_harness.outside ...; python -m eval_harness.m40_replay --repo <clone> --tasks <board tasks dir>   # other reviewers' findings; the 40th's F2 and F3 over its audit fixture, no model
python -m eval_harness.gates_replay <records> --labels <labels> --repo <clone> [--vote m/k]   # the blocker gates over labeled corpus v2 records, no model
python -m eval_harness.shadow_score --labels <labels> [--records <dir>] [--board <dir>]   # the hosted check and its shadow routes against blind labels, no model
python -m eval_harness.m58_heads ...; python -m eval_harness.m58_verify run|score ...   # the 58th's heads (no model) and the verifier at each of them; run calls the model
python -m eval_harness.m60_replay run|score ...   # the 60th's replay of stored heads with a cheaper reader; run --dry-run lists heads, reads and cost, --go posts shadow reads
python -m eval_harness.m62_repro run|score ...   # the 62nd's repro of each buggy head's first known bug, run at the head and at the fix; run calls the model
python scripts/token_burn.py <transcripts> <from> [<to>] [--totals]   # session traffic; the $ is an estimate
```
