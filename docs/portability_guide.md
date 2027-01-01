# Adding a Codebase: Project Profiles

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
| `LLMORCH_UI_COPY_READ=1` | A review of a diff that touches a `prose.ui_sources` file runs M-83's separate UI-copy read once after its rounds (about 13 s on the local Ollama); its flags are `ui_copy_nits` in the result, never blockers, and never move the verdict; off by default, the bug read and `PROMPT_VERSION` unchanged either way. On real diffs M-83 found 1 of 4 labeled problems and raised 3 false flags in 23 ([ADR-0239](decisions/pr-reviews.md#adr-0239-a-review-runs-the-ui-copy-read-on-a-diff-that-touches-a-ui-copy-source-as-nits-off-by-default)) |
| `LLMORCH_PACK_FACTS`, `LLMORCH_PACK_FACTS_REPO` | A DIFF FACTS section in the local reader's pack (pack `f6-diff-facts`, prompt label `+diff-facts2`), on unless the variable is `0` (off: pack `f3-diff-authoritative`, prompt `v11.4-marked-intent`); the MCP server, the tribunal worker and the golden suite get it only with `1`. The repository supplies changed files' base text for two of the facts; unset, the `--project` clone does, and with neither those two are left out ([ADR-0069](decisions/pr-reviews.md)); `LLMORCH_LOCAL_READER_COMBINED=1` wins over it: facts without the sibling-guard line (pack `f11-diff-facts-lean-flow-unread-base`) and a five-question CLASS CHECKLIST at the end of the reviewer prompt, label `+combined6` and judge `j37-comment-state-hosted-refuted`, off by default; under it `LLMORCH_LOCAL_READER_REMOVAL_QUOTES=1` puts M-19's removal-quote rule in the reviewer prompt, label `+removal-quotes1` ([ADR-0166](decisions/pr-reviews.md)) |
| `LLMORCH_LOCAL_READER_REMOVED_LINE_QUOTES=1`, `LLMORCH_LOCAL_READER_KEEP_REMOVED_PACK=1` | Read only with `LLMORCH_LOCAL_READER_COMBINED=1`, each off by default: a blocker may quote the lines a hunk removes, with a claim that names the removal (label and judge gain `+removed-lines1`; refused beside `LLMORCH_LOCAL_READER_REMOVAL_QUOTES=1`); pack entries found only on removed lines stay in their sections (label and pack gain `+keep-removed1`) ([ADR-0166](decisions/pr-reviews.md)) |
| `LLMORCH_LOCAL_READER_HEDGE_BAN_OFF=1` | Read only with `LLMORCH_LOCAL_READER_COMBINED=1`, off by default: checklist question 2 loses its plain-claim clause ("state a defect here plainly, ... with no potentially, may, might or could") and keeps the question; the label gains `+hedge-ban-off1` (right after `+combined6`), the pack, judge and `HEDGE_PATTERNS` are unchanged, and it can be read beside either quote arm or `LLMORCH_LOCAL_READER_KEEP_REMOVED_PACK=1`, since it changes no text they change ([M-82](decisions/measurements-82-on.md#m-82-the-plain-claim-clause-off-on-the-combined-local-reader-and-a-no-model-replay-of-hedge-demotion)) |
| `LLMORCH_BLOCKER_GATES=thread,claim,vote`, `LLMORCH_GATES_REPO`, `LLMORCH_GATE_VOTE=m/k` | Gates on stored blockers: `thread` and `claim` unless set (`none` turns all off); the repository (default: the `--project` clone, else `LLMORCH_PACK_FACTS_REPO`) supplies changed files' base text; the vote takes `k - 1` more reviewer calls a round ([ADR-0090](decisions/review-pipeline-checks.md)) |
| `LLMORCH_RECORDS_DIR`, `LLMORCH_INDEX_DIR`, `LLMORCH_PROJECTS_FILE`, `LLMORCH_TOKENS_FILE`, `LLMORCH_TRANSCRIPTS_DIR`, `LLMORCH_PRICES_FILE` | Where records, indexes, the project file, the token file, the cost view's session folder and its prices (`prices.example.json` shows the shape) live |
| `LLMORC_GH_TOKEN` | The GitHub token pull request reviews run `gh` with |
