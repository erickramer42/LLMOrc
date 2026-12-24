# MCP Deployment and Web API

How the MCP server is packaged and probed, the web API and dashboard it serves beside the MCP endpoint, the job leases that let several servers share one store, and how one command installs LLMOrc into another repository with its coordination hooks.

## ADR-0014: Containers, Probes and Example Deployment

Status: Accepted
Date: 2026-12-02

Running the server for several teams needs an image, probes and a model server
reached by name. Nothing here is run on a cluster.

- **One image** (`deploy/Dockerfile`): a pinned Python base, git for the task board,
  the server with the tracing extra, an unprivileged user (uid 10001).
  Records, indexes and the token file live in the `/data` volume. It serves
  HTTP on all interfaces with `--insecure-http`: TLS ends at the ingress or
  the compose host, and `deploy/compose.yaml` publishes the port on loopback only.
- **Model server by name.** `LLMORCH_OLLAMA_URL` points the Ollama provider
  at another host (`http://ollama:11434/api/chat` in compose); the default is
  unchanged.
- **Probes without a token.** `GET /healthz` answers while the process
  serves. `GET /readyz` answers 503, one line per problem, when the job store
  cannot be read or a role's provider does not answer its model listing
  (`agent_client.provider_ready`, so the network rule holds); 200 otherwise.
  Neither reveals review data, and both sit outside the Host check so an
  orchestrator can call them by pod address. A deployment that must hide its
  provider's reachability puts them behind the ingress.
- **Compose** (`deploy/compose.yaml`): the server, Ollama with the GPU, and Jaeger
  under the `tracing` profile. **Kubernetes** (`deploy/k8s/llmorch.yaml`): one
  replica with the `Recreate` strategy (the job store is SQLite on one volume
  and one worker drives one GPU), a read-only root filesystem, the token file
  from a Secret, the probes above. More than one replica needs the leases of
  ADR-0009.
- **CI** builds the image, runs the MCP tests inside it, and starts it to
  check that `/healthz` answers and `/readyz` reports the missing model
  server. The compose file and manifests are examples: CI checks the image,
  not a cluster.

## ADR-0015: A Web API and Dashboard Beside the MCP Endpoint

Status: Accepted
Date: 2026-12-02

People watching reviews and tools that speak plain HTTP get the same server,
not a second service with its own queue, job store and audit log.

- **One process, one queue.** With the web extra (the `web` extra,
  FastAPI 0.165.0) the HTTP server also serves `/api` and the built dashboard
  under `/ui` through the same `Tribunal`: job store, worker, records, tenants
  and audit log. Without the extra the server is unchanged. MCP stays the
  agent interface and the API answers the same questions.
- **Endpoints.** `POST /api/reviews` (202), `GET /api/reviews`, `GET
  /api/reviews/{id}` (`?record=true` adds the record), `POST
  /api/reviews/{id}/cancel`, and `GET /api/reviews/{id}/events`, Server-Sent
  Events: a `status` event per change of state, round or agent, a keep-alive
  comment every 15 s and a `done` event with the final state.
- **The same rules.** A bearer token from the token file; the guard's `admit`
  decides scope, call rate and the caller and tenant limits for MCP and the
  API alike, so they cannot drift. Another tenant's review is a 404 with the
  unknown-review text, audited with `cross_tenant`. Every request writes an
  audit line with `transport: web`. `/api` and `/ui` take the MCP endpoint's
  allowed Host list, and the API allows no cross-origin calls.
- **Submit is shared.** `Tribunal.submit` holds the input checks, the at-once
  record of refused input and the queueing, for the MCP tool and the API.
- **Dashboard** (`web/`, React 19 and TypeScript, built by Vite): a token
  field kept in the tab's session storage, the review list, a submit form and
  a live view of one review that follows the event stream, then shows the
  verdict, the rule that set it, each blocker's claim with its quoted code
  and file, and the open items. Read-only but for submit and cancel. The
  browser `EventSource` cannot send a bearer token, so the page reads the
  stream with `fetch`. CI type-checks and builds it; the image builds it in a
  Node stage. There are no browser tests.
- **First run.** The token box shows every keystroke but the page sees the
  token only after 600 ms without typing, so a pasted or typed token makes one
  set of requests, not one per character. A token the server rejects (401,
  from any call, and one check of the review list when a token settles, which
  every scope allows) shows an error beside the box on every page; the Costs
  page says a 403 needs the `admin` scope. `python -m mcp_server token add`
  prints where to paste the secret. At start the server logs a warning when
  `web/dist` is older than the newest file in `web/src`, since `/ui` would
  serve an out-of-date page. Served from a loopback address the page keeps the
  token in the browser's local storage, so it is pasted once; served from any
  other host, only for the tab. Any page in the browser can send requests to
  a loopback port, so the token stays required there.
- **Cost view, admin only.** `GET /api/costs?project=<name>&days=N` (N 1 to
  60, default 14) and `GET /api/costs/sessions?days=N` (default 7) answer 403
  without the `admin` scope, since the figures span every tenant and the
  pool's spend. Each request is audited, tool `cost_view`.
  - `/api/costs` reads `tasks.cost_view`, files only: spend per local day
    against the pool's `daily_usd` and `light_overflow_usd` from
    `projects.json`, split by the ledger's `side`, with the day's stage;
    dollars per read by model and side, reads not done counted apart; reads
    by worker (the name without its per-read suffix: 6 or 16 hex digits, or
    digits) and time to first claim (lapsed claims included), with open
    tasks' wait so far; reads done per local day of finishing by worker
    family; an estimated saving per day; and the savings
    and baselines in `docs/measured_savings.json`, each with its sample and
    ADR-0002 section. A test checks each figure against its section.
  - **The estimated saving** covers days the pool is off: its spend alone
    shows $0 while other readers keep reading. Each day's free
    reads, the done tasks not answered by a worker named with the pool's
    `workers` prefix (Lumo over stdio, the tribunal, other workers), times
    the median cost of the pool's done reads in the window. The response
    carries the basis (the median, how many pool reads priced it, the rule in
    words) and `estimate: true`; the page labels it an estimate, not a bill.
    A window with no done pool read has nothing to price against: the
    dollars are null and the page says so, never a guess. A task counts as a
    read as the worker view already counts it, by its finishing day.
  - `GET /api/projects` (admin) lists the names in `projects.json`, each with
    whether it has a pool, and a default: the first with a pool, else the
    first. It returns no paths. The Costs page's project is a dropdown of
    these, the stored choice kept while it is still listed.
  - A damaged ledger line or unparsable task record answers 400 naming it,
    never skipped; the pool's budget check refuses the same ledger.
  - `/api/costs/sessions` reads the transcript folder in
    `LLMORCH_TRANSCRIPTS_DIR`, and each project folder directly under it, so
    the agent's projects folder covers every project, through
    `scripts/token_burn.py` (main sessions only, none from deeper folders): calls and tokens by billing bucket per local day and the ten
    costliest sessions with their project folder. With no session call in
    the range the page says how many transcripts it found and where. Dollars are a list-price estimate, labeled as one:
    per-token prices from the git-ignored `prices.json`
    (`LLMORCH_PRICES_FILE`; `examples/prices.example.json` shows the shape), cache
    writes at 1.25 times input for five minutes and 2 times for an hour, fast
    mode at twice the rates, no plan, discount or batch pricing. A model with
    no listed price is counted, not priced. No folder setting answers 404; no
    prices file, 400. Parsed calls are cached until a transcript's size or
    modification time changes. `token_burn.py --totals` prints the same on the
    command line; on one Havne session it matched ccusage on every token
    bucket and the estimate.
  - A view costs the server about 0.2 s over 800 task files; the first
    session read parses every transcript (about 2 s for 370 files) and is
    cached after, so the slow part of a first visit is that read, and a
    request per keystroke was what made it feel worse. Pages show a loading
    line and drop an answer for a project or range no longer chosen.
  - The dashboard's Costs page (`#costs`) has a project dropdown, a 7, 14 or 30
    day range, tiles (today's spend against the cap, the window's spend and
    dollars per read, median time to claim), spend per day as bars stacked by
    side under the cap (with any spend, a cap line over 4 times the tallest bar is left off
    the scale and named in a note under the chart, so a small spend stays
    readable), session usage per day, and tables for every chart's
    values, reads done per day stacked by worker family (the five most
    frequent, the rest as one), the estimated saving per day with its basis,
    the per-read dollars, reads by worker, time to claim and the measured
    figures. It refreshes each minute.
- **Not a bill.** The session estimate says what the tokens cost at list
  prices, whatever was charged for them.

## ADR-0073: Job Leases so Several Servers Share One Job Store

Status: Accepted
Date: 2026-12-11

Servers started on one records directory (each stdio client starts one) run
each job exactly once, and a job whose server died is resumed by another from
its last round.

- **Lease row.** `jobs` has `lease_holder`, `lease_expires` (epoch seconds),
  `lease_gen` and `cancel_requested`. A server takes a job with one
  conditional UPDATE: the job is queued, or running with a lapsed lease, no
  lease (a row from before leases) or a lease held under the server's own
  name. The same statement sets the holder and expiry and adds one to
  `lease_gen` and to `starts`. SQLite serializes writers, so of any number of
  claimers one changes the row.
- **Reclaim only after expiry.** A lease lapses when `lease_expires` is not
  after the claimer's clock, so the servers' clocks must agree to a small
  fraction of the lease (one host, or synced hosts). The lease is
  `LLMORCH_LEASE_SECONDS` (900), longer than one model request with the
  pause after it (600 s and at most 120 s) and than one hosted check (300 s).
  An agent call of three attempts can run past it, so the lease renews per
  request, not per call.
- **Heartbeat.** Each round checkpoint, each agent call's progress event,
  each model request as it takes its slot and each hosted check as it starts
  moves the expiry to now plus the lease. The debate's engineer thread
  carries the job's renewal with it. No thread renews it, so a stuck server
  stops renewing and its job lapses.
- **Fencing token.** `lease_gen` is the token. A holder's every write
  (heartbeat, checkpoint, finish) names its holder and token in the WHERE
  clause, and zero changed rows means the lease is lost. A stale holder's
  late checkpoint is refused and raises, which stops its debate at that
  round; its finish is refused too, so its result reaches no store row,
  `on_finish` or caller. No checkpoint follows the last round, so a stale
  holder can still write the record of a full run; the new holder finds it on
  claim and marks the job done.
- **Fail closed.** A lost lease writes nothing and reports nothing. The job
  stays with the new holder, which resumes after the last stored round under
  the version rule of [ADR-0009](mcp-server.md#adr-0009-durable-review-jobs)
  or, past `MAX_STARTS`, fails with no verdict. Nothing defaults to approve.
- **Other servers' jobs.** Between jobs the worker reads the store every 2 s:
  it takes in rows submitted elsewhere and learns what others ran and ended,
  and a stored job with a lapsed lease counts as queued. Status, limits and
  queue length follow the shared store within that poll. A running job's
  `round` and `agent` are known to its holder only; a finished job's result
  is read from its record.
- **Restart under a name.** A server takes back at once the jobs leased to
  its name, so a lone server's restart does not wait out its lease. A server
  started with `LLMORCH_WORKER_ID` uses that name, which must be unique among
  live servers. Without it, `start` takes the lowest free worker slot of the
  store (`worker-slot-N.lock` in the records directory, held with an OS
  file lock) and is named host, store path digest and slot. The OS drops the
  lock when the process ends, so a restart gets the same slot and name and
  two live servers never share one; a server that finds a lower slot held
  logs a warning. With every one of 16 slots held the name is random per
  process, a warning is logged, and a restart's jobs wait for the lease.
- **Cancel.** A queued review is canceled by an UPDATE that applies only
  while it is still queued. Otherwise `cancel_requested` is set and the
  holder reads it at its next checkpoint, so a cancel reaches a job another
  server runs and survives a crash.
- **Not built.** Several jobs at once in one server (one GPU); a lease
  renewed while a model call is in flight; a store on a network filesystem,
  whose locking SQLite does not promise.
- **Tests.** `tests_mcp/test_leases.py`, two stores or queues on one
  database: of eight concurrent claims one wins; a live lease is not
  reclaimed and an expired one is, under a new token; a stale holder's
  checkpoint and finish are refused and its job is never finished by it; a
  job whose holder died resumes from its checkpoint after the lease, and a
  restart with no worker id resumes it at once under the same slot name; live
  servers get distinct slots; two
  running servers run each job once; a cancel reaches another server's job
  and does not end a job another server claimed.

## ADR-0119: One Command Installs LLMOrc Into Another Repository

Status: Accepted
Date: 2026-12-16

A profile (ADR-0016, ADR-0051) lets the tribunal read another codebase, but wiring it into that codebase's agents took hand edits: a `projects.json` entry, the MCP server registered with each client, and instructions naming the right commands. `plugin/` packages that wiring, and `python plugin install <repo> [--name N] [--projects-file F]` applies it.

- **The manifest.** `plugin/plugin.json` names three skills (review a pull request, precheck, pre-land), the `llmorch` MCP server over stdio (`python {llmorch}/mcp_server`), `agent_tools` as the shell front end, and where an install puts them: each skill in the `skills_dirs` of each chosen client (the shared `.agents/skills/` for the clients that read it, the one folder a widely used client reads instead, since a skill a client cannot find is never offered), and the server in each chosen client's own config file (below). Skill templates hold two placeholders, `{llmorch}` (the checkout, relative to the target's root, else absolute across drives) and `{project}`. They name no machine path and no client, and are model-facing data, so the Markdown cap (ADR-0066) leaves `plugin/skills/` out.
- **The entry.** An install looks for a `projects.json` entry whose root is the target's git top level. Found, it keeps that entry and its name. Else it runs ADR-0051's `profile-init` with `--name` or the folder's name lowercased; a name or profile folder already taken exits 2 and writes nothing.
- **Never overwrite.** Each skill file is written when absent, reported `unchanged` when byte-identical and `kept` when it differs. The `llmorch` server is added to `.mcp.json` beside any other server, `unchanged` when equal and `kept` when not. An unreadable `.mcp.json` is refused before the profile is drafted, so a refusal writes nothing and a rerun of a finished install changes no byte. A `--projects-file` other than the checkout's goes into the server entry's env as `LLMORCH_PROJECTS_FILE`.
- **Clients.** The manifest's `clients` table maps a name to a config file (repo-relative) and a format, and `install --client a,b` (or repeated) writes the `llmorch` server into each named client's file; with no `--client` the install writes `mcp-json` only. `mcp-json` is `.mcp.json`, JSON `mcpServers` with `"type": "stdio"`; the editor extension that reads the workspace-root `.mcp.json` shares it. `gemini-settings` is `.gemini/settings.json`, JSON `mcpServers` merged into a general settings file (other keys stay) with no `type` key, which that format does not list. `codex-toml` is `.codex/config.toml`, a `[mcp_servers.llmorch]` table with `command`, `args` and an `env` sub-table; the format applies to trusted projects only. A TOML file is never parsed and rewritten: the install appends its own table after the file's text (line endings and comments stay), reparses the result and refuses unless the table reads back equal. A file that is not valid TOML, an `mcp_servers` that is not a table, or an existing `[mcp_servers.llmorch]` that differs is refused (JSON keeps a differing entry instead). Every client's file is planned before the profile is drafted, so one refusal writes nothing for any client. A client whose file path or schema the current vendor docs do not confirm stays out: the editor config `.cursor/mcp.json` (its docs did not load from the vendor's own host), `.vscode/mcp.json` (a different top-level key, `servers`, and marked deprecated for new setups), and `.devin/mcp_config.json` (the docs found describe a renamed product, not the IDE). A user-level file is used only when a client has no project file; none of the three needs one.
- **Client docs read 2026-12-16.** Part of each page was read through an extracted summary rather than verbatim, so a client's table is the first thing to recheck when a client changes its format.
- **The next step.** The JSON answer's `next` names the drafted profile's files holding the draft mark, which the loader refuses until a person edits them, then `python {llmorch}/plugin check`.
- **The check.** `plugin check <repo>` runs through what the install wrote: each `agent_tools` command a skill names, with `--help`, from the target's root; then each client entry found in the table's files, run as a stdio MCP client, calling `verify_findings` on `plugin/check_fixture.json` (a toy diff with one demonstrable finding, one misquoted and one hedged, each outcome expected) and `rules_for_paths` for the project. No entry in any client file fails the check; any other failed step exits 1 and names it (an MCP step names its client). No model runs, so the check proves the wiring, not a review's quality. It also matches the profile's layer patterns against `git ls-files` and lists the source files (the index language's extensions, else every language's) that no pattern matches and that therefore get the fallback layer's note, as `unlayered` with the first 30 and a count of the rest; a project with no profile folder lists none.
- **No remote.** A skill template can hold `{{if remote}}`, `{{if not remote}}`, `{{if workflow}}` and `{{if not workflow}}` blocks (closed by `{{end}}`, no nesting) and the `{base}` placeholder; the install renders them once from the target, where `remote` is an `origin` remote and `workflow` a `.github/workflows/ci.yml`. `agent_tools/trunk.py` reads the trunk, and precheck and pre-land use it as the default range and base: origin's `main`, else its `master` (`origin/main` when origin has neither fetched); with no origin the local `main`, else `master`, with a `trunk` note saying the pull request checks are unavailable; with neither it refuses and asks for a range. Both commands take a project that names no `github`. Without a remote the review skill's `gh` steps and its list of a pull request's review items read "unavailable", and the docs-cap check says other pull requests were not read (it says nothing when the repository has no `scripts/docs_size.py`). A skill file that differs from the new text is `kept`, so a remote added later takes a deleted file and a rerun.
- **No workflow.** With no `ci.yml`, precheck runs the project's `lanes.json` `precheck.checks`, a list of `{name, argv}` with unique names, in place of ci.yml's lines: `python` is the running interpreter, the word `{changed_py}` is the range's changed Python files (a check with none is skipped), and an exit other than 0 fails with the first lines of its output (pytest's exit 5, no tests collected, fails with a line naming the fix, never passes). With no checks it prints a `checks` warning naming the fix. The checks that need no workflow run either way (weakened tests, stale pins, generated files); unslop on the range runs in this path only, as a warning; clang-tidy is tried only with a workflow or a `scripts/tidy.sh`. The install seeds `precheck.checks` into a new `lanes.json` in the profile folder only when the repository has no workflow and the profile has no `lanes.json` (`kept` when it has one): pytest when a `test_*.py` or `*_test.py` file that `pytest --collect-only -q <file>` collects exists, each such file it does not collect (a plain script, exit 5) as its own `python <file>` check, and `ruff check` (the module, else the program on the path) or else `pyflakes` on the changed files when one is installed.
- **Local or committed.** `install` writes local by default: each top-level file or folder it writes or plans (the skill folders, each client's config, the settings folder, a drafted instructions file) is appended to `.git/info/exclude` as an anchored line, once, so `git status` stays clean and no tracked file changes; `--commit` leaves them showing. The refusal checks and the settings read come first, so a refusal writes no exclude line either.
- **Instructions.** When no client's instructions file exists, the install drafts the file of each chosen client (the manifest's `instructions` key: `mcp-json` names its own file, `gemini-settings` and `codex-toml` name `AGENTS.md`) from the README's first paragraph, the profile's layers, the seeded checks, the trunk and the precheck and pre-land commands. A file the repository already has stops the draft, and a drafted file is never refreshed.
- **Permissions.** A client with a `settings` key (`mcp-json`: its settings file in the client's `.claude` folder) gets `permissions.allow` entries for the plugin's `agent_tools` (by the path relative to the repository and, without commit, by the checkout's absolute forward-slash path too, so a call by either matches; with commit only the relative one, so no machine path is committed), `python -m pytest`, `pytest` and read-only `git` (status, diff, log, show, blame, ls-files, rev-parse) and `permissions.deny` entries reading `.env` and `*.sqlite` files at any depth. Each is added only when absent, so no rule, other key or hook is removed or reordered, and a rerun changes no byte; a settings file that is not an object, a `permissions` that is not an object or an `allow` or `deny` that is not a list of strings is refused before anything is written.
- **Commit message hook.** `install --apply` (a dry run reports `dry run` without it) writes a `commit-msg` hook, a POSIX shell script with no other dependency, that refuses a message holding a co-author trailer or the line a coding tool adds to say it generated the commit (the manifest's `commit_msg.refuse` patterns, case-insensitive, comment lines ignored) and names the fix. A hook the repository already has is moved to `commit-msg.local` unchanged and runs first (through `sh` when its file is not executable), so its refusal stands; when that file exists too, the install refuses before writing anything and asks for one folded hook. A hook marked as the plugin's is refreshed when it differs and left when it matches. `check` reports `commit_msg_hook` as `installed`, `outdated` or `missing` with the fix, and does not fail on it.
- **Attribution off.** The merge into a client's settings file (Permissions, above) also adds `"attribution": {"commit": "", "pr": "", "sessionUrl": false}` (the settings reference's object form; the bare `false` is refused by versions before 2.1.281, which skip the whole file). A value already there is kept. `install --user-attribution-off` does the same in the user's own settings file, after copying an existing file to `settings.json.bak-<local date and time>`, and only with that flag; an unreadable user file is refused before anything is written. `check` reports `attribution` as set or not in the project's and the user's settings, with the fix when neither is. The commit-msg hook stays the backstop.
- **Hosted only.** `install --no-local-review` drafts the profile with no `reviewer.txt` and `engineer.txt` and `"local_review": false` in `profile.json`, so no draft line needs an edit before the profile loads. `profiles.load` then reads those two texts as empty, `reviewer_prompt` refuses, and the orchestrator and the tribunal worker refuse such a profile before a model runs; the index, the rules and the verify tools work as before.

CI's `plugin` job does this from a clean checkout: it builds a git repository from `examples/toy`, installs into it for the three clients, installs again and fails unless nothing changed, then runs the check. Tests pin the rerun's unchanged bytes, kept files and entries, a merged server list, each refusal writing nothing (a TOML file it cannot extend included), the file and format each client gets, a TOML file's text kept around the appended table, the name a folder gives, and the check's command list and outcome comparison; and, for a repository with no remote, workflow or instructions, the trunk each remote state gives, the skill text for each flag, the checks that run, fail, skip and warn, their seeding and its refusals, the exclude lines and a clean `git status`, the pytest exit 5 failure and the seeded script checks with their probe, a repository whose exclude file cannot be found, the skills each client gets, the drafted files, the merged permissions and each refused settings file, the unlayered list, a hosted-only profile's load and refusals, the hook's refusals, clean pass, merge with an existing hook and report, and the attribution merge, its opt-in file with backup and the check's report; each was seen to fail with its code removed.

## ADR-0138: The Plugin Installs a Project's Coordination Hooks Into Its Client Settings

Status: Accepted
Date: 2026-12-17

Lanes of agents on one repository need the same few guards in every project: a lane starts only when the board marks it cleared, a command or edit the project denies is refused with its fix, the state folder stays small, and a session's messaging pipe is saved for the CI line. They also need the same few rules in words: one task per lane, a short report, a push without a landing, a clear between tasks. Each project copied both by hand. `plugin/hooks/` holds generic hooks driven by a `coordination` block in `projects.json`, and `python plugin hooks <repo>` merges them into the `settings.json` in its `.claude` folder; `plugin/skills/` and `plugin/output-styles/` hold the rules, and `python plugin coord <repo>` writes them.

- **The block.** `coordination` takes `lane_prefix` (lower-case letters), `coordinator` (the prefix and an optional number), `state_dir`, and optional `board`, `deny_file`, `role_env` (with `role_value`, default the coordinator's name), `replaces`, `premise_after` (ADR-0151), `start_silent`, `start_model` and `ask_first` (ADR-0159) and `report_lines` (a whole number, 1 or more, the most lines a lane's report has; default 6). Options switch rules that projects run differently: `landing` (`lane`, the default, where the lane lands on the coordinator's word; `coordinator`, where the lane ends merge-ready, review comes from the project's review path and the coordinator queues the merge; or `merge_ready`, where the lane opens the pull request, arms auto-merge on one that is not a safety pull request, fixes its own red checks, review holds and conflicts, ends at merge-ready (green checks, no review hold) and sends the coordinator one status line per push), `coordinator_hand_check` (true: the coordinator hand-checks every diff before it lands; under `merge_ready` without the arming knob, the lane arms auto-merge only after the coordinator replies that its hand-check is OK; default false), `coordinator_arms_non_safety` (true, only with `merge_ready`: the coordinator arms auto-merge on approved pull requests that are not safety pull requests during its sweep and the lane does not; safety pull requests stay owner-armed; default false), `scratch_dir` (the one folder where drafts may live; without it no draft file is allowed; a folder, `{"command": "<shell command>"}` or `{"env": "<variable>"}`, so no machine path is committed: at install the command runs in the repository through Git Bash and its last output line is the folder, the variable is read then, and either one missing, failing or empty refuses the install), `safety_globs` and `safety_label` (what marks a safety pull request: a changed file matching a glob, or the label) and `explain_in_full` (true lets an asked-for explanation run full length; default false keeps answers brief). `board` takes `file` (`coordination.md`), `allowed` (globs of the files kept, `*` within a folder and `**` across folders, so nested folders and per-folder name patterns are listed as paths; it lists `file`), `status_column`, `max_lines` (a file to a line count; the board file 40), `max_bytes` (the default byte cap, 1,000,000) and `file_bytes` (a file to its own byte cap). Paths resolve beside the projects file. `tasks.projects` refuses each malformed key naming it and the fix; no block means no hook runs for the project.
- **`start_gate`** (PreToolUse, `SendMessage`). A message opening "You are `<prefix>N`" passes for the coordinator and for a lane whose row on the board file says `cleared`: with `board.status_column` (a header name), the cell under it equals `cleared`, case-insensitive; without it, the word `cleared` anywhere in the row's later cells, unless it follows "not" or "n't" ("not cleared", "isn't cleared" and "uncleared" refuse). A row can instead carry the task's slug, so a start is one board write: `next: <slug>` on a cleared row (with `status_column`, a cell that begins `cleared`, as in `cleared; next: <slug>`; the slug is letters, digits and hyphens); the start then passes only when its text names that slug as a whole word, case-insensitive, and a start naming another slug is refused naming the row's. A row that names other running work carries no slug and still refuses. Any other start is refused naming the lane, the board and the steps (report, the owner clears, mark the row, send the start); a `status_column` the board's header lacks refuses every start naming the fix. A missing board gates every start, an unreadable config gates starts only, and every other message, and a call whose message or tool input is not text or an object, passes.
- **`deny_commands`** (PreToolUse, shell and edit tools). The project's `deny_file` is `{"rules": [{id, tools, match, message, unless, cwd, ask, people_only}]}`: `tools` is `shell` (Bash, PowerShell) or `edit` (Edit, Write, NotebookEdit, MultiEdit), `match` a regular expression searched in the command or the path, `unless` and `cwd` further expressions a hit must not match or must match, `message` the fix shown with the refusal, `ask` a prompt in place of a refusal, `unless_clean` (an ask rule only) no prompt when no `git checkout` or `git restore` in the command can lose uncommitted work: each runs in a tree a `git worktree add` earlier in the command makes at a path empty when the hook reads it, joined to it by `&&` alone (so none runs if the add fails) with no `||` before the add (so the add cannot be skipped while the checkout runs) with only checkouts, restores, `status`, `log`, `diff` or `show` without a redirect, and `cd`s between, or every path it names, or its whole tree when it names none the hook can tell, has no uncommitted change to a tracked file (`git status --porcelain --untracked-files=no`: an untracked file never counts, since `git checkout` and `git restore` do not touch one, and neither does a path a merge, rebase or cherry-pick left unmerged, so `git checkout --ours -- <file>` and `--theirs` resolve a conflict with no prompt; a branch or detached checkout without `--` never matches the rule; the line splits as its shell splits it, so a `;` inside quotes or a comment moves nothing, and git is read by any path or as `git.exe`; an unparsable command, a substitution, a heredoc, a path the shell expands (a `$` or a leading `~`) or a failed status still asks, as does a `--git-dir`, `--work-tree`, `--config-env` or `-c core.worktree` option, spaced or with `=`, a `GIT_` variable set anywhere in the line, any word ahead of `git`, `git` inside a quoted string, a PowerShell location command, and a `cd` the hook cannot follow (one that is not the first word of its command, one inside a group, subshell, substitution or `then`, `do` or `else` body, one in a line with a pipe, a background job or an `||`, and one an `&&` makes depend on a command before it with a command after it that runs either way), since each can move the checkout the paths belong to). `people_only` (true or false) skips the rule in a dispatcher job's session, the one with `LLMORCH_JOB_DENY_FILE` set, whose own branch push the rule would refuse. A shell command is read the way its shell reads it before any rule matches: a backslash-newline continuation (Bash) joins its lines and a backtick-newline one (PowerShell) reads as a space; quoted text that holds whitespace, comments, PowerShell block comments and here-strings, and heredoc bodies fed to a non-shell command are blanked; an empty quote pair inside a word drops, so `--for''ce` is `--force`; a quoted word without whitespace keeps its text with its `;`, `&` and `|` blanked, so a quoted `;` does not end the command a rule reads; a `$'...'` string's escapes decode and a `$"..."` string reads as a double-quoted one; and the code in a `bash -c`, `cmd /c` (Git Bash's `//c` too) or `eval` string, a substitution, a here-string, a process substitution given to a shell or text piped into a shell (by any path or quoted, after `|&`, an assignment or a group, or through `sudo`, `env`, `xargs`, `time`, `timeout` or `winpty`) stays live, a `-c` string read with the quotes, escapes and comments of the shell that runs it (cmd has no comment and escapes with `^`). A heredoc delimiter is the whole shell word with its quotes removed (`E"O"F` and `$'EOF'` are `EOF`, a `$(...)` part stays as written), and an arithmetic `$((...))` or `((...))` is no heredoc; one counts as arithmetic only when it closes as `))`, as bash reads it, so `((git commit -n); true)` is read as the subshells it runs, and a substitution inside one is read as code. Each rule matches several texts, a hit in any counting, so a text added only widens the reading: one with every escape outside quotes as written, so a Windows path such as `.\verify.sh` keeps its backslash, and one with each escape read as the character it escapes, so `--for\ce` is `--force`; when a quoted word holds a substitution, each again with the substitution's code moved after the command, so `git commit -m "$(cat <<'EOF' ...)" --no-verify` stays one command; and each of these with a redirect holding `&` or `|` (`2>&1`, `&>`, `>|`) blanked, and again with each git call spelled `git <subcommand>` (a quoted or path-qualified `git` or `git.exe` read as git, global options such as `-C dir`, `--work-tree dir` and `-c k=v` dropped). A command that leaves a quote, heredoc, here-string, block comment or substitution open is refused, naming the fix (close it, or write the text to a file and pass the file): its shell does not run it as written, and the rules cannot read it. A quote left open inside a quoted string read as code does not count, since a word such as `eval` in a grep pattern also makes the string after it read as code; its rest stays visible to the rules. A deny wins over an ask. An ask also sends one line, the rule's message and the command, to the shared inbox at once, as `prompt_alert` does, and nothing from the coordinator's own session. `plugin/hooks/deny.example.json` is the generic set to copy: force push (a short-flag cluster such as `-uf` and an abbreviation such as `--forc` included), a push of main, tags or every branch (`--all`, `--mirror`) and a `--prune`, `--no-verify` (its abbreviations and `git commit -n` included), a generated-files path, and the Windows-shell and workflow traps that hold in any project: a pipe before `&&` ahead of a push (pipefail is off by default in Git Bash, so a red gate pushes; a chain that sets it passes), a Python script in a `-c` string or heredoc, `sed -i` (CRLF), watchers, stopping a process by name, restoring a file with `git checkout --` or `git restore` (asks), and `gh pr create` without `--body-file`; `profiles/havne/coordination-deny.json` is Havne's set, the rules its own hook held (build and test scripts, also behind a wrapper such as `timeout 600`, `env` or `bash -x`, stopping Havne by name, also through `Get-Process` piped to `Stop-Process` or `pgrep` fed to `kill`, `sed -i`, `wsl` with `/mnt/` paths, watchers, generated files and icons, the rules folder from a lane's worktree) plus the git rules and a refusal of any push to a `dispatch/*` branch (the dispatcher's own; a review from the owner login on the pull request reaches its fix round). A rule file that cannot load refuses every call except an edit of `projects.json` or of the deny file, so the fix is never locked out; this fails closed where Havne's own hook let a call through when its input did not parse. A `projects.json` that cannot load (a key only a change not yet pulled knows, as `decisions.log` was on 12-24, a syntax error or any malformed value) does not stop every call: each load that works records the deny file it named in `projects.json.last-good.<project>` beside it (git-ignored, rewritten only when it changes, `<project>` a readable prefix of the project's name and a fixed-width hash of its exact name, so two names a disk that folds case or drops trailing dots would merge keep two records; a record under the older name, which wrote a character a file name cannot hold as `%xx`, is read only while the new one is missing and only when its own `project` is the name exactly), and a load that fails applies, for the deny rules alone and as they stand now, the rules of both that recorded file and the `coordination.deny_file` the broken file still names when it parses as JSON, so the fallback never has fewer rules than either config (a deny file changed in the breaking edit, a record from before the project had one, or one another project's session left stale). Each of the two that loads applies in full; one that does not load (missing, as after a rename in the same edit, or a file that is not a deny file: a text file, a folder, `projects.json` itself or the record) adds no rule and no exemption, and the answer names it; only when neither loads does the hook refuse every call but an edit of `projects.json` or of either deny file and a read-only command. So with no usable record (none, or one whose `deny_file` is null or names a file since moved) and a broken file naming an empty rules file, the hook applies only that file's rules. The job's own deny file still applies, and every answer from the fallback, a refusal included, says that `projects.json` does not load and to run `agent_tools config-check`. Nothing else of the config is used, and the config files get no exemption from the rules under it. With neither a usable record (none, an unreadable one or one for another project) nor a deny file the broken file names, the hook refuses as before, naming `projects.json` as the fault; a deny file that itself cannot load still refuses, with its edit allowed. The record never stops the hook: one that cannot be read reads as none, and one that cannot be written is skipped. Any error the hook did not foresee refuses the call with the error, since a hook that crashes lets the call through unread; so do a module of the hook that does not import (a conflict marker) and a call on stdin that is empty or not a JSON object, each naming why. A rule whose `tools` holds anything but `shell` or `edit` (a list or an object included) is a deny file error, so the edit that fixes it and a read still go through, and an ask under the fallback is answered as an ask with the note whatever breaks the config, the inbox line skipped with the reason. `python -m agent_tools config-check` loads every project with the main checkout's own `tasks.projects` and dispatch loader in a separate interpreter and names the key that code does not know, so an edit is checked before the hooks meet it; it also names what that loader takes but the hooks cannot use: a top-level key other than `projects`, a `projects` that is not an object or is empty, a `root` that is not a path, a coordination key at the entry's top level (where the loader never reads it), no coordination block (removed, null or misspelled) though the last config that loaded had one or the hooks installed in the project's root (in either settings file the hooks install writes there) run as that project against this file, a hook installed under a project name the file no longer has, a `coordination.deny_file` or `dispatch.deny_file` that is missing or does not load, and a `dispatch.deny_file` rule that repeats a built-in job rule id. A key counts as read when the loaders look it up or when code reads it by name (a get, pop or setdefault of it, an index by it, or an upper-case constant holding it); a word merely quoted elsewhere, such as a command name, does not count.
- **`state_check`** (PostToolUse on edits, SessionStart). The state folder holds only files `board.allowed` matches, in folders it can reach: no log, no file over its byte cap (`file_bytes`, else `max_bytes`), a board over its `max_lines` is replaced, never appended; `.git` is skipped. Run by hand it exits 1 on a problem; as the edit hook it checks only an edit inside the folder and exits 2; at session start it prints and exits 0.
- **`ci_inbox`** (SessionStart). It saves the session's pipe to its own inbox, `<project>-inbox/<session id>.json` in the user's client folder, exports the path as `<PROJECT>_INBOX` through the client's env file, and also writes `<project>-inbox/<lane>.json` when the session's worktree carries a lane mark (ADR-0134), and writes the project's shared `notify.inbox_file` (`pipe_inbox.write_inbox`) only for the coordinator's session: with `role_env` set (an optional override), the one whose variable equals `role_value`, and in any case the one whose pipe is already saved there; with no `role_env`, the coordinator is the session in the project's main checkout (its `.git` is a folder) with no lane mark, and it writes only while nothing is saved or the saved pipe no longer exists (with a role set, a dead pipe is replaced only by the coordinator's session), so a lane's start never replaces a live coordinator pipe; a session in a lane worktree (mark present) or outside the main checkout is never the coordinator. With `role_env` set, a main-checkout session with no lane mark started without the variable at `role_value` gets a SessionStart notice naming the variable and its value. `prompt_alert` applies the same rule: the coordinator's own prompts are not sent. It sends nothing: the CI line is ADR-0134's webhook route through `pr_notify.note`, and a project with no `notify.inbox_file` gets no `ci_inbox` hook. The file is the user's alone on POSIX; Havne also locks its ACL on Windows, which the hook leaves to the project: a shared inbox another tool has locked (a failed open or replace) is left alone, quietly and with no partial file, and the session's own inbox is still written. The hooks run `python -I`, which drops the user's site packages, so `tasks/pipe_inbox.py` holds the pipe's read, write and path with the standard library and `tasks.projects` only, `pr_notify` imports from it, and a test runs each hook script isolated and fails on any other import.
- **`prompt_alert`** (Notification, matcher `permission_prompt`; installed with `ci_inbox`, when the project has a `notify` entry). A session that stops on a permission prompt sends one line to the project's shared inbox, the coordinator's: its lane (the role variable's value, else the worktree's lane mark, else the session's name from the last agent-name or custom-title row of its transcript, a lane's name without its dash, else its folder name), the order to report it to the owner and never answer it, the prompt's message and, in brackets, the call the prompt holds: the first tool call near the transcript's end with no result yet, as a shell call's command or the tool and the path it names. A lane's session runs in the main checkout and reaches its worktree inside the command, so the folder names the project and the session's name names the lane. The line is at most 360 characters: the message is cut to fit, the command only past 160 characters, ending `...`. It also raises a desktop toast to the owner directly (Windows, a hidden PowerShell with the standard library only; a no-op elsewhere, or with `LLMORCH_NO_DESKTOP_NOTICE` set; it waits at most 10 seconds, and a failure is one stderr line), so a lane stuck on a prompt reaches the owner when the coordinator is not reading its inbox; a deny rule's ask raises the same toast. The coordinator's own session sends nothing. `plugin check` reports the coordination hooks the saved settings lack, with the `plugin hooks --apply` fix, because settings written before a hook existed do not gain it on their own. `agent_tools round` lists sessions from each transcript's last unanswered tool call, a permission prompt or a long-running call, which a transcript cannot tell apart.
- **The merge.** `plugin hooks <repo> [--project N] [--projects-file F] [--replace PATTERN] [--apply] [--uninstall]` plans by default and writes only with `--apply`. A hook of the plugin is any command naming `plugin/hooks/<script>.py`; each wanted hook is `added`, `updated` (its command or matcher changed; its other keys stay) or `unchanged`, and a rerun changes no byte. Foreign hooks, empty groups and other settings keys stay, except the commands that `--replace` (repeatable) or the project's `coordination.replaces` match, which are removed from the settings and the local settings (never one of the plugin's own, and never the project's own checks unless a pattern names them: a script such as a board checker the plugin has no version of is left alone). `--uninstall` removes the plugin's hooks only, drops the groups, events and key it empties, and deletes a settings file left empty and its empty folder. The commands are `python -I "<main checkout>/<checkout>/plugin/hooks/<script>.py" --project N`, where the main checkout is the parent of git's common directory (`git -C "$CLAUDE_PROJECT_DIR" rev-parse --path-format=absolute --git-common-dir`), so a lane's worktree under the project resolves the same script; the checkout's absolute path stands in when it is on another drive. `--projects-file` is added when the file is not the checkout's. A project without a block, a deny file that cannot load, a settings file that is not a JSON object or whose `hooks` or an event is the wrong type, and a `--replace` that is not a regular expression are refused with the fix, writing nothing.
- **The text half.** `python plugin coord <repo> [--project N] [--projects-file F] [--client C] [--apply] [--uninstall]` renders three files from the block and plans by default, writing only with `--apply`: a coordinator skill, a lane skill (each in every folder of the manifest's `skills_dirs`, or only the folders of the clients `--client` or the block's `clients` name, a marked copy in another folder being removed, an unknown client or a `clients` that is not a list of names refused with the fix) and a silent-terminal output style (in `output_styles_dirs`, the client's `output-styles` folder). The rules: one task per lane and a stop for a clear, a report to the coordinator by message in at most `report_lines` lines with fixed fields (branch and commit, done or blocked, verify counts, one "X or Y? lean X" question, the next step) and a last line `<branch>@<sha> <result>` (done or blocked), then the lane's own last terminal line `Reported to <coordinator>: <branch>@<sha>.`, which is not the report and is the one terminal text a lane writes, a push without a landing (under `merge_ready`, the lane's own pull request with auto-merge armed and a status line per push), the coordinator's check and its word to land (by `landing`), a pull request sweep every coordinator turn, no task-shaped message after a report and no widening of a running task, a "Clear now" list of only the lanes verified idle that minute with the next model and effort, helper agents for short lookups only, a model switch only after a clear, a clear between tasks that names the next task's model and effort, no brief or note files (or only in `scratch_dir`), for a safety pull request (any project with `safety_globs` or `safety_label`) a start and a body that carry `Design intent:`, an independent cold read of the diff before the lane's first push, and a merge the owner arms, never the lane or the coordinator, callbacks and no polling, and a terminal that carries only what the owner must act on. The text names `lane_prefix`, `coordinator`, the board's path from the repository root and `report_lines` from the block, and no project, path, person or tool of any one project. Each file ends with a line marking it the plugin's: a rerun refreshes a marked file whose text differs (`updated`), leaves a file without the mark alone (`kept`) and changes no byte otherwise; `--uninstall` removes the marked files and the folders they empty. The client's output style is selected in the client; the command writes no setting. A project without a block, a `report_lines` that is not a whole number, 1 or more, a `landing`, `scratch_dir`, `safety_globs`, `safety_label`, `coordinator_hand_check` or `coordinator_arms_non_safety` of the wrong form (the second knob also without `merge_ready`), and a scratch command or variable that gives no folder are refused with the fix, writing nothing.

Tests pin each rule's allow and deny paths from a config (Havne's lists included), the refusal of each malformed block and deny file, the board forms and glob reach, the inbox's role and session rules, the merge's dry run, rerun, update, move, replace, foreign hooks and uninstall, a lane worktree resolving the hook script, and a hook run as a script from another directory; and for the text half, the dry run, each knob reaching the files, the `merge_ready` landing, the safety sentences with and without a label or globs, the report's last line apart from the terminal line, a scratch folder from a command and from a variable and each way it fails, the rerun, the refresh, the kept file, the uninstall, each refusal, the command line, and the sources' placeholders and project-neutral wording; each was seen to fail with its rule reverted.
