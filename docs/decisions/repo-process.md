# Repo Process

How this repository records decisions, checks its comments and Markdown, lints its Python, pulls main when green, guards the main checkout's refs, stops every outward write with one switch, describes another codebase as a profile, installs into another repository (with its coordination hooks) and scores a codebase's legibility to agents.

## ADR-0067: ADRs Are Entries in Area Files, and One Check Accepts Both Forms

Status: Accepted
Date: 2026-12-11
Supersedes: ADR-0018

A decision is an entry in an area file under `docs/decisions/`, not a file of
its own. `scripts/adr_check.py` accepts a numbered file as well as an area
entry.

The format is the header of `docs/decisions/README.md`. An area file is
`# <Area>`, one scope line, then entries `## ADR-NNNN: <title>`, each with a
`Status:` line and a `Date:` line. A changed decision is rewritten in place;
git holds the old text. Measurements live in `measurements*.md` as
`## M-NN: <title>` with a `Registered: <full sha>` line.

`adr_check.py` fails, and each message names the fix, when:

- **Number.** An ADR or measurement number appears more than once across the
  numbered files and the area entries.
- **Status.** An entry or numbered file has no `Status:` line.
- **Supersede link.** A `Supersedes: ADR-NNNN` line has no matching
  `Status: Superseded by ADR-NNNN` on the old ADR, or the reverse, or names an
  ADR that does not exist. The two sides may be in either form.
- **Registration.** A measurement's `Registered:` sha is not a full sha, is not
  a commit, or is not an ancestor of HEAD (`git merge-base --is-ancestor`).
  That commit is the proof the prediction came before the first sample, so the
  CI jobs that run the tests fetch full history. A registration is two commits:
  the prediction with `Registered: pending`, then the commit that fills in the
  first commit's full sha. The pre-commit hook runs `adr_check.py --staged`,
  where a line reading exactly `Registered: pending` passes and every other
  check is unchanged; without `--staged` (CI), pending fails and the message
  says to fill in the registration commit's full sha before pushing.
- **Index.** A numbered file lacks its table row, an area file lacks its
  section, an entry lacks its bullet, or an index row, section or bullet names
  something that does not exist. A row's Status matches the file's.

The 200-line cap and its ratchet in ADR-0018 are gone: `scripts/docs_size.py`
owns sizes, at 300 lines per Markdown file (ADR-0066). The supersede-link rule
of ADR-0018 holds as above.

## ADR-0018: ADR Size Cap

Status: Superseded by ADR-0067 in its 200-line cap and ratchet; the supersede-link rule stands
Date: 2026-12-04

ADRs grew by dated amendments (one reached 7,231 lines), so a reader had to replay every amendment to learn what holds now. Entries are rewritten in place (ADR-0067) and `scripts/docs_size.py` caps sizes (ADR-0066). The rule that stands: a superseding ADR has a `Supersedes: ADR-NNNN` line under its Date, the old ADR's Status reads `Superseded by ADR-NNNN`, each side names the other, and `scripts/adr_check.py` checks both sides and names the fix.

## ADR-0066: Committed Markdown Has a File Cap and a Line Cap

Status: Accepted
Date: 2026-12-11

Docs grow by addition, so `scripts/docs_size.py check` runs in CI and fails when:

- **Count.** More than `FILES` tracked `.md` files are counted. The fixtures under `docs/fixtures/`, the plugin's skill templates under `plugin/skills/` (ADR-0119) and any `third_party/` or `vendor/` path are exempt.
- **Length.** A file is over `LINES` (300) and has no `RATCHET` entry.
- **Ratchet.** A file in `RATCHET` grew past its number. A file that shrank below its number, or to `LINES` or fewer, fails with "lower the ratchet", so the numbers only move down.
- **Stale entry.** A `RATCHET` entry names no tracked Markdown file.

Each refusal names the fix: split by purpose, trim, or fold the file into its owning doc. `count` prints the files, the total lines and the files over `LINES`. `FILES`, `LINES` and `RATCHET` are plain constants; `FILES` only goes down as ADR files fold into area files, and a new ADR is an entry (ADR-0067), not a file. A doc past 300 lines is split or trimmed in the same commit, not listed, and a commit that adds a Markdown file lowers another file or raises `FILES`, so the diff shows which. `tests/test_docs_size.py` pins each rule as a table case and was seen to fail with each rule's code removed.

## ADR-0065: The Comment Check Covers TypeScript, PowerShell and YAML, ASCII Comments and Module Docstrings

Status: Accepted
Date: 2026-12-11

`scripts/comment_check.py` refuses an added comment line that is not a directive or a `trap:` line.

- **Languages.** Python and shell, plus `.ts` and `.tsx` (`//` and `/* */`; a string, a template literal with its `${}` expressions and a regex literal are not comments), `.ps1` (`#`, `<# #>`; single, double and here-strings are not comments) and `.yml` and `.yaml` (`#` at the start of a token; a quoted scalar and the body of a `|` or `>` block scalar are not comments). A `trap:` line is `// trap:` in TypeScript and `# trap:` elsewhere.
- **Directives.** `eslint-`, `@ts-expect-error`, `@ts-ignore`, `prettier-ignore` and the triple-slash `/// <reference` line join the existing set, in every language.
- **ASCII.** An added comment line, a directive or `trap:` line included, with a character above ASCII is refused. The message names the fix: a keyboard character.
- **Module docstrings.** A changed Python module is refused when its module docstring is more than one line and the docstring text differs from the base. An unchanged docstring, in a module the diff touches or not, is left alone, so no old file is swept. A new module is judged against no docstring.
- **Exit contract.** `check` and `staged` exit 1 on any of the three refusals and print one line per hit and one advice line per kind. `count` also prints `non_ascii_comment_lines` and `multi_line_module_docstrings`, the existing tree's debt in the two new rules; it still exits 0.

A comment inside a block scalar (a `run: |` body) is data to this check; it does not read shell inside YAML. A JSX text node that holds an apostrophe followed by `//` on one line can read as a comment; a string never runs past its line, so one line is the most affected. `selftest` pins each language and each rule, and was seen to fail with each one's code removed.

## ADR-0086: A Committed Guard for the Main Checkout's Refs

Status: Accepted
Date: 2026-12-13

The main checkout runs the scheduled pr-watch and serves the board, so its branch moves only in `scripts/main_pull.py` runs (`LLMORC_MAIN_PULL=1`). `scripts/main_ref_guard.sh` is that rule as a `reference-transaction` hook, committed so a clone gets it.

- **Install.** `sh scripts/main_ref_guard.sh install` is a dry run and says what it would write; `--apply` copies the script to the checkout's `hooks/reference-transaction`. It runs only from the main checkout. A hook already there that is not a copy of this script, found by its `MARKER` line, is foreign: the command exits 1 and leaves it. An older copy of this script is replaced.
- **Refused.** In the `prepared` state, a move of a guarded branch (`git config mainRefGuard.branches`, default `dev main`) from any checkout, and a move of `HEAD` in the main checkout: commit, reset, switch, checkout, `update-ref`. A ref that keeps its value (packing) and a delete pass.
- **Allowed.** A linked worktree's own `HEAD` and branches; `git worktree add -b` and `--detach` run in the main checkout, which write the new worktree's `HEAD` in the same process and pass only when the main `HEAD` is not locked and a worktree still marked `locked` (as `git worktree add` leaves it while initializing) holds a `HEAD.lock` with exactly that value; any other branch ref.
- **Known gap.** A hook sees ref moves, not the index or tree. A refused `git reset --hard` has already rewritten the index and the working tree when the ref update is refused, so the checkout then holds the target's files under an unmoved `HEAD`. `git status` shows it; `git reset --hard HEAD` restores it. The guard is a tripwire for ref moves, not a lock on the checkout.
- **Test.** `tests/test_main_ref_guard.py` runs the matrix in a temp clone: each refused move, each allowed worktree add, a worktree's commits and switches, the pull gate, the install modes, and the `reset --hard` gap.

## ADR-0043: Main Pull When Green

Status: Accepted
Date: 2026-12-05

The serving checkout is pulled by `scripts/main_pull.py`, which refuses while CI is still running. `python scripts/main_pull.py --when-green --session INBOX_FILE` is meant to run detached, and ADR-0022's pull rules stand for the plain run.

- It fetches origin/dev, finds that commit's newest push run of CI and, while it runs, waits on it once with `gh run watch` (no loop of its own, since the watch blocks until the run ends). It then reads the run again.
- **It pulls only when the run passed and no task is claimed.** Any claimed task defers the pull, not only those under changed server or board code: nobody is at hand to restart a server or tell a worker to claim again, and the line would arrive after the fact. The claim check runs inside the pool locks, as in a plain run.
- **It ends with one line, sent to the session** through the inbox file `pr-notify-inbox --to` saved, and printed: `pulled:` with the plain run's summary, `red:` with the run and its conclusion, or `deferred:` with the reason (no run yet, still running after the wait, claims in flight, a pool pass running, dev moved, a refused pull). It exits 0 only when it pulled and the line was sent. A red or deferred line names what to do next; the mode does not retry.
- **The gate stays `LLMORC_MAIN_PULL=1`.** The mode defers at once unless the variable is set in its own environment, so a detached run moves the checkout only when it was started to.

## ADR-0016: Project Profiles

Status: Accepted
Date: 2026-12-03

The judging (derived verdicts, schema validation, the evidence check, claim-quote linkage, the hedge check, fail-closed handling) reads a diff and the agents' replies, never a domain. What belongs to one codebase is data in a profile folder, so a second codebase is a folder and a `projects.json` line, with no Python change and no edit to Havne's prompts in the same checkout. The task board already describes a project in `projects.json` (root, rules, repository, workers; ADR-0006), read by `tasks/projects.py`.

**A profile is a committed folder of data files**, `profiles/<name>/`: `profile.json` and one UTF-8 text file per model-facing text. `profile.json` holds:

- `name` and `prompt_version`, the version records carry;
- `texts`: the files holding the reviewer's standards, the implementation and header scope clauses, the engineer's prompt and the transcript's header line;
- `layers`: an ordered list of `{layer, patterns, note}`. A path is lowercased with backslashes turned to slashes, and the first layer with a pattern (a regular expression) found in it wins;
- `fallback`: the layer and note for a path no pattern matches, or no path;
- `index`: `false`, `c` (C, C++ and QML) or `python`; any other value, `true` included, is refused, since it names no harvest. A profile with `index` false reviews without a context pack;
- `index_file`: the index a review reads when given no `--index-file`, and where `orchestrator --index --project NAME` writes; a path relative to the profile's folder, `repo_context.json` there when absent.

**What is code, what is data.** The profile holds the reviewer's standards, the scope clauses, the engineer's prompt, the transcript header (`QTTUNE PROPOSAL FOR DEBATE` and its underline for Havne; the transcript template keeps a `{header}` slot) and the layer rules. How the reviewer prompt is composed (standards plus a scope clause, in `config.py`), the rest of the transcript templates (the data fence, sections, critiques, the pack template), the hedge patterns and the judge stay in code: they are the tribunal's protocol, the same for every codebase. The fingerprint hashes the transcript template with the profile's header in its slot.

**Exact bytes.** A text file ends with one newline that is not part of the text; the loader refuses a file without it, strips exactly that one and changes nothing else. `.gitattributes` keeps `profiles/**` at LF on every checkout. A text that ends in a newline is stored with two. The files are model-facing data: no docs lint, comment check or sweep edits them; a lint finding there is fixed in the lint's configuration. A test pins the SHA-256 of each composed Havne prompt (both reviewer variants and the engineer's), each layer note, the layer of a table of paths, the bridge fixture's debate fingerprint (`8e76794ac4946aab`), a one-line core diff's round-1 review (`bcd6a6e3937f992e`) and that review's transcript.

**Selection.** A `projects.json` entry may name `"profile"`, a folder relative to `projects.json`. With no project named, or a project without a profile, the profile is `profiles/havne`. `profiles.py` loads a profile and imports only the standard library. `orchestrator --project` reads `projects.json` and passes the profile to the debate, which never imports `tasks/`. `reviewer_prompt.py` and `file_metadata.py` keep their public names, read from the default profile. `PROMPT_VERSION` is the profile's `prompt_version` (Havne's is `v11.1-critiques-feedback`), and each record names its profile. The MCP server's review tools use the default profile.

**The Python harvest** (`index_python.py`, `ast` only). From a module's top level it takes classes (annotated fields and public methods, with `__init__`, as a compact declaration; the docstring's first paragraph), enums with their literal values, type aliases (`type X = ...` and `X: TypeAlias = ...`) and upper-case names bound to a one-line literal of at most 80 characters. Entries have the C harvest's shape, so retrieval and the pack's format are unchanged; Python has no call sites to harvest, and functions are not harvested (the pack has no section for them; adding one is a pack-format change). With `--no-llm` a module's purpose is its docstring's first paragraph. A file that does not parse is listed under the index's `parse_errors` and kept without a harvest. The C, C++ and Qt harvest (`indexer.py`) is Havne's: typedefs, numeric constants and queued-connection call sites. Havne's profile says `c` and `../../repo_context.json`.

**What the indexer reads.** In a git work tree it reads the files git keeps (tracked, and untracked but not ignored), so a virtual environment, build output or a nested worktree under an ignored folder is left out; elsewhere it walks the folder. Layers come from the profile's map. Each index records its `language` and `parse_errors`. Blob ids come from absolute paths, since `git hash-object --stdin-paths` reads paths from the top of the work tree.

**The toy profile.** `examples/toy/` is a small Python repository with two layers, and `profiles/toy/` its profile, with a Python index built with `--no-llm` (`profiles/toy/repo_context.json`) and version `toy-3`. A test reviews a toy diff from `docs/fixtures/toy/` with a fake model, checks that the transcript carries the toy's texts, header, notes and pack file line and that a base check of one file shows no mismatch, that a blocker quoting the diff is kept and one quoting absent code is not, and that Havne's pins hold.

The golden suite, the corpus and the bake-off stay Havne's measurement set. A new profile's texts are unmeasured: its first reviews are not evidence of the tribunal's accuracy there, and records compare only within one profile. A codebase in another language reviews without a pack until its own harvest exists. `docs/portability_guide.md` is "add a profile".

## ADR-0051: A Drafted Profile in One Command

Status: Accepted
Date: 2026-12-06

A toy text that is not rewritten reviews another codebase as a statistics tool, and nothing says so. `python -m tasks profile-init <repo> --name NAME` drafts ADR-0016's profile folder with no network and no model. It sits in the task board's command line because that already owns `projects.json`.

- **Layers.** The index language is the one with the most files the repo indexer reads (`c` or `python`), else none and `index` false. Each top-level directory holding a file of that language (any file when there is none) is a layer, lowercased, with the toy's pattern form `(^|[/\s])<dir>/` and the note `FILE LAYER: <dir> - apply all rules conservatively`; `unknown` is the fallback, as in the toy.
- **Texts.** The reviewer's and the engineer's output rules (from `OUTPUT TAXONOMY` and `OUTPUT AS VALID JSON ONLY:` on), the implementation scope and the fallback note are the toy's, byte for byte. The opening of each, the header scope and the transcript header (`<NAME> PROPOSAL FOR DEBATE`) are generic; `prompt_version` is `<name>-1`.
- **The domain line.** The README's first prose paragraph, on one line and at most 400 characters, goes into the reviewer's and the engineer's texts behind `[DRAFT: edit this line and delete this mark]`. The profile loader refuses any text or note holding `[DRAFT:` and names the files, so a draft never reviews until its domain line is read and edited. The command itself loads it with drafts allowed, to build the index. No committed text holds the draft mark.
- **Index and entry.** It builds `repo_context.json` in the folder as `--index --no-llm` would, and adds `{"root", "profile"}` to `projects.json` (relative to that file when they share a drive), creating the file when it is absent. The rewrite keeps every other entry and writes the file with two-space indents.
- **Nothing or all.** A name that is not lowercase letters, digits, `-` and `_`, a name `profiles/` or `projects.json` already holds, or a missing repository exits 2. Every file is written into a staging folder under `profiles/` and renamed into place only after the index is built; `projects.json` is replaced atomically, and when that fails the folder is removed. Any failure exits 1 and leaves both as they were.

A test drafts `examples/toy` and gets the hand-written profile's layers, patterns and index layers.

## ADR-0099: Ruff Lints the Python in CI

Status: Accepted
Date: 2026-12-14

`ruff check .` runs in CI's `comments` job on one Python version, with ruff pinned exactly in `requirements-dev.txt`. It is not in the pre-commit hook, and no runtime requirements file includes it. `pyproject.toml` holds the configuration and `requires-python`, nothing for packaging.

- **Rules.** `E`, `F`, `W`, `B` and `I` (pycodestyle, pyflakes, bugbear, import order), less three: `E501`, since prompts, layer notes, docstrings and test inputs copied from records are long lines that are data; `E731`, a named lambda; and `B905`, a `zip` without `strict=`, whose default is the behavior the code wants. `mcp_server/web.py` ignores `B008`, because a `Depends` call in a default is how FastAPI injects. `src` names the root, `tests` and `tests_mcp`, so the test helpers sort as first-party.
- **Hits.** A closure over a loop variable that runs inside its own iteration carries `# noqa: B023`; every other hit is fixed. Import sorting moves imports only within a block, never across code; the one import-time side effect, `tests/support.py` turning the GPU guard off, is read at call time, so the order does not matter.
- **Model-facing text.** A fix never changes a prompt, template, layer note, fixture snippet, MCP tool docstring or a test input copied from a record. A rule that would is ignored for that file in `per-file-ignores`. The debate fingerprint and the pinned prompt tests show the output unchanged.
- **Adding a rule.** Add it to `select` or drop it from `ignore`, run `ruff check .`, fix the behavior-neutral hits in their own mechanical commit and ignore the rest per file. A ruff upgrade is a pin change in `requirements-dev.txt` with its new hits handled the same way.

## ADR-0103: One Switch Stops Every Outward Write

Status: Accepted
Date: 2026-12-15

A file `STOP_WRITES` in the records directory stops every outward write at once; `STOP_WRITES.<project>` stops one project's. Reads, board work and local files keep running. `python -m tasks stop-writes on|off|status [--project P] [--reason TEXT]` and the `stop_writes` MCP tool (`off` needs an admin token over HTTP) set and clear it; a file is also set by hand.

- **One function at each write site.** `tasks/stop_writes.check(site, project, repo)` is the first line of the function that makes the write, never a caller's: `GitHub._api` for every method but GET (reviews, dismissals, reruns, comments), `GitHub.remove_label`, `pr_notify.send` (session messages, the CI and conflict notices), the fix-pr and main-conflict and restack pushes, restack's pull request, prune's apply (worktree removals, branch deletes and tags) and the keeper's click, type and new-chat. The keeper also reads the switch as its own kill file, so it holds instead of failing a pass.
- **A refusal sends nothing and marks nothing failed.** `WritesStopped` is an `OSError`, so every send path already treats it as unsent and tries again next pass. pr-watch turns it into the pull request's step line `writes stopped: <why>` and goes on reading; infra rerun drops the rerun so it is tried again after the switch is off; approve_at_green returns a callback, never an approval. A refusal is logged once per site and reason change, to the log and to `stop_writes.log` in the records directory.
- **Scope.** A write that names a repository is stopped by the global file or its project's file; a repository no project names is stopped by any project's file. A write with neither (a session message, the keeper) answers to the global file alone.
- **Fail closed.** A records directory or a switch file that exists but cannot be read counts as stopped. A records directory that does not exist has no switch set.
- **Coverage.** A test greps the code for pushes, REST methods other than GET, `gh` writes, branch deletes, keyboard and click calls and pipe writes, and fails on a function that makes one and holds no `stop_writes.check`; another table calls each site with the switch on and expects no `gh`, `git push` or CDP call.
- **What it does not stop.** Model calls, which read; the scratch checkouts a read makes and removes; pr-watch's own board and record files.

A write added later takes its guard in the same function, or the coverage test fails with the line to fix.

## ADR-0109: A Codebase's Legibility to Agents in Seven Pass or Fail Metrics

Status: Accepted
Date: 2026-12-15

An agent new to a codebase needs a setup command, a list of its commands, the test command, linters that CI enforces, a map of its folders, a short guide that points into the docs and an index of its decisions. `python -m agent_tools legibility [--repo R] [--config FILE] [--json]` scores those seven from files alone: no model, no network, nothing written.

- **What is read.** The files git tracks in the checkout, read from disk, so build output and scratch files never count. The agent doc is the one exception: a local, untracked one is read too, marked "untracked: a clone lacks it".
- **Layout in config.** `agent_tools/legibility.json` holds the default layout: candidate files for each doc, the setup heading pattern, the entry-point rules (a `__main__` guard, a `__main__.py` folder, a script folder, a CMake `add_executable`), the test command patterns, each linter's config file and the hook and CI globs, the ADR layouts and their id patterns. A checkout's `.legibility.json`, then `--config`, replace keys one by one; an unknown key is an error naming the keys.
- **The metrics.** Bootstrap: a setup heading in a setup doc has a fenced command. Task entry points: the first usage doc names every entry point. Validation harness: a line of the agent doc matches a test command. Lint and format: each configured linter is named in a CI workflow or tracked hook, or run (a command line or a quoted argument) by a tracked file one names. Codebase map: the file map names every top folder as `name/` or in backticks. Doc structure: the agent doc is under 150 lines and every `docs/` path it names exists, at least one. Decision records: the ADR index lists exactly the entry headings.
- **Output.** One line per metric: PASS or FAIL, the file and line, what was found, and for a fail the fix. Exit 0 when all pass, 1 on a fail, 2 when the checkout or a config cannot be read.

A clean-clone run of the setup command is a CI job's work, not this tool's. Tests build scratch repositories that pass every metric, then break each one alone.

## ADR-0119: One Command Installs LLM Orchestrator Into Another Repository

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
- **No workflow.** With no `ci.yml`, precheck runs the project's `lanes.json` `precheck.checks`, a list of `{name, argv}` with unique names, in place of ci.yml's lines: `python` is the running interpreter, the word `{changed_py}` is the range's changed Python files (a check with none is skipped), and an exit other than 0 fails with the first lines of its output. With no checks it prints a `checks` warning naming the fix. The checks that need no workflow run either way (weakened tests, stale pins, generated files); unslop on the range runs in this path only, as a warning; clang-tidy is tried only with a workflow or a `scripts/tidy.sh`. The install seeds `precheck.checks` into a new `lanes.json` in the profile folder only when the repository has no workflow and the profile has no `lanes.json` (`kept` when it has one): pytest when a `test_*.py` or `*_test.py` file exists, and `ruff check` (the module, else the program on the path) or else `pyflakes` on the changed files when one is installed.
- **Local or committed.** `install` writes local by default: each top-level file or folder it writes or plans (the skill folders, each client's config, the settings folder, a drafted instructions file) is appended to `.git/info/exclude` as an anchored line, once, so `git status` stays clean and no tracked file changes; `--commit` leaves them showing. The refusal checks and the settings read come first, so a refusal writes no exclude line either.
- **Instructions.** When no client's instructions file exists, the install drafts the file of each chosen client (the manifest's `instructions` key: `mcp-json` names its own file, `gemini-settings` and `codex-toml` name `AGENTS.md`) from the README's first paragraph, the profile's layers, the seeded checks, the trunk and the precheck and pre-land commands. A file the repository already has stops the draft, and a drafted file is never refreshed.
- **Permissions.** A client with a `settings` key (`mcp-json`: its settings file in the client's `.claude` folder) gets `permissions.allow` entries for the plugin's `agent_tools`, `python -m pytest`, `pytest` and read-only `git` (status, diff, log, show, blame, ls-files, rev-parse) and `permissions.deny` entries reading `.env` and `*.sqlite` files at any depth. Each is added only when absent, so no rule, other key or hook is removed or reordered, and a rerun changes no byte; a settings file that is not an object, a `permissions` that is not an object or an `allow` or `deny` that is not a list of strings is refused before anything is written.
- **Commit message hook.** `install --apply` (a dry run reports `dry run` without it) writes a `commit-msg` hook, a POSIX shell script with no other dependency, that refuses a message holding a co-author trailer or the line a coding tool adds to say it generated the commit (the manifest's `commit_msg.refuse` patterns, case-insensitive, comment lines ignored) and names the fix. A hook the repository already has is moved to `commit-msg.local` unchanged and runs first (through `sh` when its file is not executable), so its refusal stands; when that file exists too, the install refuses before writing anything and asks for one folded hook. A hook marked as the plugin's is refreshed when it differs and left when it matches. `check` reports `commit_msg_hook` as `installed`, `outdated` or `missing` with the fix, and does not fail on it.
- **Attribution off.** The merge into a client's settings file (Permissions, above) also adds `"attribution": {"commit": "", "pr": "", "sessionUrl": false}` (the settings reference's object form; the bare `false` is refused by versions before 2.1.281, which skip the whole file). A value already there is kept. `install --user-attribution-off` does the same in the user's own settings file, after copying an existing file to `settings.json.bak-<local date and time>`, and only with that flag; an unreadable user file is refused before anything is written. `check` reports `attribution` as set or not in the project's and the user's settings, with the fix when neither is. The commit-msg hook stays the backstop.
- **Hosted only.** `install --no-local-review` drafts the profile with no `reviewer.txt` and `engineer.txt` and `"local_review": false` in `profile.json`, so no draft line needs an edit before the profile loads. `profiles.load` then reads those two texts as empty, `reviewer_prompt` refuses, and the orchestrator and the tribunal worker refuse such a profile before a model runs; the index, the rules and the verify tools work as before.

CI's `plugin` job does this from a clean checkout: it builds a git repository from `examples/toy`, installs into it for the three clients, installs again and fails unless nothing changed, then runs the check. Tests pin the rerun's unchanged bytes, kept files and entries, a merged server list, each refusal writing nothing (a TOML file it cannot extend included), the file and format each client gets, a TOML file's text kept around the appended table, the name a folder gives, and the check's command list and outcome comparison; and, for a repository with no remote, workflow or instructions, the trunk each remote state gives, the skill text for each flag, the checks that run, fail, skip and warn, their seeding and its refusals, the exclude lines and a clean `git status`, a repository whose exclude file cannot be found, the skills each client gets, the drafted files, the merged permissions and each refused settings file, the unlayered list, a hosted-only profile's load and refusals, the hook's refusals, clean pass, merge with an existing hook and report, and the attribution merge, its opt-in file with backup and the check's report; each was seen to fail with its code removed.

## ADR-0138: The Plugin Installs a Project's Coordination Hooks Into Its Client Settings

Status: Accepted
Date: 2026-12-17

Lanes of agents on one repository need the same few guards in every project: a lane starts only when the board marks it cleared, a command or edit the project denies is refused with its fix, the state folder stays small, and a session's messaging pipe is saved for the CI line. They also need the same few rules in words: one task per lane, a short report, a push without a landing, a clear between tasks. Each project copied both by hand. `plugin/hooks/` holds generic hooks driven by a `coordination` block in `projects.json`, and `python plugin hooks <repo>` merges them into the `settings.json` in its `.claude` folder; `plugin/skills/` and `plugin/output-styles/` hold the rules, and `python plugin coord <repo>` writes them.

- **The block.** `coordination` takes `lane_prefix` (lower-case letters), `coordinator` (the prefix and a number), `state_dir`, and optional `board`, `deny_file`, `role_env` (with `role_value`, default the coordinator's name), `replaces` and `report_lines` (a whole number, 1 or more, the most lines a lane's report has; default 6). Three options switch rules that projects run differently: `landing` (`lane`, the default, where the lane lands on the coordinator's word, or `coordinator`, where the lane ends merge-ready, review comes from the project's review path and the coordinator queues the merge), `scratch_dir` (the one folder where drafts may live; without it no draft file is allowed) and `explain_in_full` (true lets an asked-for explanation run full length; default false keeps answers brief). `board` takes `file` (`coordination.md`), `allowed` (globs of the files kept, `*` within a folder and `**` across folders, so nested folders and per-folder name patterns are listed as paths; it lists `file`), `status_column`, `max_lines` (a file to a line count; the board file 40), `max_bytes` (the default byte cap, 1,000,000) and `file_bytes` (a file to its own byte cap). Paths resolve beside the projects file. `tasks.projects` refuses each malformed key naming it and the fix; no block means no hook runs for the project.
- **`start_gate`** (PreToolUse, `SendMessage`). A message opening "You are `<prefix>N`" passes for the coordinator and for a lane whose row on the board file says `cleared`: with `board.status_column` (a header name), the cell under it equals `cleared`, case-insensitive; without it, the word `cleared` anywhere in the row's later cells, unless it follows "not" or "n't" ("not cleared", "isn't cleared" and "uncleared" refuse). Any other start is refused naming the lane, the board and the steps (report, the owner clears, mark the row, send the start); a `status_column` the board's header lacks refuses every start naming the fix. A missing board gates every start, an unreadable config gates starts only, and every other message, and a call whose message or tool input is not text or an object, passes.
- **`deny_commands`** (PreToolUse, shell and edit tools). The project's `deny_file` is `{"rules": [{id, tools, match, message, unless, cwd, ask}]}`: `tools` is `shell` (Bash, PowerShell) or `edit` (Edit, Write, NotebookEdit, MultiEdit), `match` a regular expression searched in the command or the path, `unless` and `cwd` further expressions a hit must not match or must match, `message` the fix shown with the refusal. A deny wins over an ask. `plugin/hooks/deny.example.json` is the generic set to copy: force push (a short-flag cluster such as `-uf` included), a push of main or tags, `--no-verify`, a generated-files path; `profiles/havne/coordination-deny.json` is Havne's set, the rules its own hook held (build and test scripts, stopping Havne by name, `sed -i`, `wsl` with `/mnt/` paths, watchers, generated files and icons, the rules folder from a lane's worktree) plus the git rules. A rule file that cannot load refuses every call except an edit of `projects.json` or of the deny file, so the fix is never locked out; this fails closed where Havne's own hook let a call through when its input did not parse.
- **`state_check`** (PostToolUse on edits, SessionStart). The state folder holds only files `board.allowed` matches, in folders it can reach: no log, no file over its byte cap (`file_bytes`, else `max_bytes`), a board over its `max_lines` is replaced, never appended; `.git` is skipped. Run by hand it exits 1 on a problem; as the edit hook it checks only an edit inside the folder and exits 2; at session start it prints and exits 0.
- **`ci_inbox`** (SessionStart). It saves the session's pipe to its own inbox, `<project>-inbox/<session id>.json` in the user's client folder, exports the path as `<PROJECT>_INBOX` through the client's env file, and writes the project's shared `notify.inbox_file` (`pipe_inbox.write_inbox`) only for the coordinator's session: with `role_env` set, the one whose variable equals `role_value`, and in any case the one whose pipe is already saved there; with no role, only while nothing is saved, so a lane's start never replaces the coordinator's pipe. It sends nothing: the CI line is ADR-0134's webhook route through `pr_notify.note`, and a project with no `notify.inbox_file` gets no `ci_inbox` hook. The file is the user's alone on POSIX; Havne also locks its ACL on Windows, which the hook leaves to the project: a shared inbox another tool has locked (a failed open or replace) is left alone, quietly and with no partial file, and the session's own inbox is still written. The hooks run `python -I`, which drops the user's site packages, so `tasks/pipe_inbox.py` holds the pipe's read, write and path with the standard library and `tasks.projects` only, `pr_notify` imports from it, and a test runs each hook script isolated and fails on any other import.
- **The merge.** `plugin hooks <repo> [--project N] [--projects-file F] [--replace PATTERN] [--apply] [--uninstall]` plans by default and writes only with `--apply`. A hook of the plugin is any command naming `plugin/hooks/<script>.py`; each wanted hook is `added`, `updated` (its command or matcher changed; its other keys stay) or `unchanged`, and a rerun changes no byte. Foreign hooks, empty groups and other settings keys stay, except the commands that `--replace` (repeatable) or the project's `coordination.replaces` match, which are removed from the settings and the local settings (never one of the plugin's own, and never the project's own checks unless a pattern names them: a script such as a board checker the plugin has no version of is left alone). `--uninstall` removes the plugin's hooks only, drops the groups, events and key it empties, and deletes a settings file left empty and its empty folder. The commands are `python -I "<main checkout>/<checkout>/plugin/hooks/<script>.py" --project N`, where the main checkout is the parent of git's common directory (`git -C "$CLAUDE_PROJECT_DIR" rev-parse --path-format=absolute --git-common-dir`), so a lane's worktree under the project resolves the same script; the checkout's absolute path stands in when it is on another drive. `--projects-file` is added when the file is not the checkout's. A project without a block, a deny file that cannot load, a settings file that is not a JSON object or whose `hooks` or an event is the wrong type, and a `--replace` that is not a regular expression are refused with the fix, writing nothing.
- **The text half.** `python plugin coord <repo> [--project N] [--projects-file F] [--apply] [--uninstall]` renders three files from the block and plans by default, writing only with `--apply`: a coordinator skill, a lane skill (each in every folder of the manifest's `skills_dirs`) and a silent-terminal output style (in `output_styles_dirs`, the client's `output-styles` folder). The rules: one task per lane and a stop for a clear, a report to the coordinator by message in at most `report_lines` lines with fixed fields (branch and commit, done or blocked, verify counts, one "X or Y? lean X" question, the next step) and a last line `Reported to <coordinator>: <branch>@<sha>.`, a push without a landing, the coordinator's check and its word to land (by `landing`), a pull request sweep every coordinator turn, no task-shaped message after a report and no widening of a running task, a "Clear now" list of only the lanes verified idle that minute with the next model and effort, helper agents for short lookups only, a model switch only after a clear, a clear between tasks that names the next task's model and effort, no brief or note files, callbacks and no polling, and a terminal that carries only what the owner must act on. The text names `lane_prefix`, `coordinator`, the board's path from the repository root and `report_lines` from the block, and no project, path, person or tool of any one project. Each file ends with a line marking it the plugin's: a rerun refreshes a marked file whose text differs (`updated`), leaves a file without the mark alone (`kept`) and changes no byte otherwise; `--uninstall` removes the marked files and the folders they empty. The client's output style is selected in the client; the command writes no setting. A project without a block and a `report_lines` that is not a whole number, 1 or more, are refused with the fix, writing nothing.

Tests pin each rule's allow and deny paths from a config (Havne's lists included), the refusal of each malformed block and deny file, the board forms and glob reach, the inbox's role and session rules, the merge's dry run, rerun, update, move, replace, foreign hooks and uninstall, a lane worktree resolving the hook script, and a hook run as a script from another directory; and for the text half, the dry run, each knob reaching the files, the rerun, the refresh, the kept file, the uninstall, each refusal, the command line, and the sources' placeholders and project-neutral wording; each was seen to fail with its rule reverted.
