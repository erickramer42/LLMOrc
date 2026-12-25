# Repo Process

How this repository records decisions, checks its comments and Markdown (size, command-to-doc map, gaps), lints its Python, pulls main when green, guards the main checkout's refs, stops every outward write with one switch, describes another codebase as a profile and scores a codebase's legibility to agents.

## ADR-0067: ADRs Are Entries in Area Files, and One Check Accepts Both Forms

Status: Accepted
Date: 2026-12-11
Supersedes: ADR-0018

A decision is an entry in an area file under `docs/decisions/`, not a file of its own. `scripts/adr_check.py` accepts a numbered file as well as an area entry.

The format is the header of `docs/decisions/README.md`. An area file is `# <Area>`, one scope line, then entries `## ADR-NNNN: <title>`, each with a `Status:` line and a `Date:` line. A changed decision is rewritten in place; git holds the old text. Measurements live in `measurements*.md` as `## M-NN: <title>` with a `Registered: <full sha>` line.

`adr_check.py` fails, and each message names the fix, when:

- **Number.** An ADR or measurement number appears more than once across the numbered files and the area entries.
- **Status.** An entry or numbered file has no `Status:` line.
- **Supersede link.** A `Supersedes: ADR-NNNN` line has no matching `Status: Superseded by ADR-NNNN` on the old ADR, or the reverse, or names an ADR that does not exist. The two sides may be in either form.
- **Registration.** A measurement's `Registered:` sha, or the sha on any of its `Amended:` lines, is not a full sha, is not a commit, or is not an ancestor of HEAD (`git merge-base --is-ancestor`). That commit is the proof the prediction, or its amendment, came before the first sample, so the CI jobs that run the tests fetch full history. A registration is two commits: the prediction with `Registered: pending`, then the commit that fills in the sha of the trunk commit holding the first; an amendment is the same with `Amended: pending`. The pre-commit hook runs `adr_check.py --staged`, where a line reading exactly `Registered: pending` or `Amended: pending` passes and every other check is unchanged; without a flag, pending fails and the message says to fill in the commit's full sha before pushing.
- **Squash trunk.** Pull requests into dev land by squash, which drops the branch's own commits, so a sha cited from a pull request branch stops resolving on dev once it merges. `adr_check.py --trunk origin/dev` lets pending pass and fails a cited sha that is not an ancestor of the trunk, saying to write pending and cite the dev squash commit in a follow-up after the merge. CI passes `--trunk origin/dev` on a pull request into dev and a push to dev, and no flag on main, so a pending line holds the pull request from dev to main until its follow-up lands. A registration lands in a pull request of its own, so the squash commit it cites holds the entry, its index bullet and STATUS.md only, as `measure check` requires (ADR-0133).
- **Index.** A numbered file lacks its table row, an area file lacks its section, an entry lacks its bullet, or an index row, section or bullet names something that does not exist. A row's Status matches the file's.

The 200-line cap and its ratchet in ADR-0018 are gone: `scripts/docs_size.py` owns sizes, at 300 lines per Markdown file (ADR-0066). The supersede-link rule of ADR-0018 holds as above.

## ADR-0018: ADR Size Cap

Status: Superseded by ADR-0067 in its 200-line cap and ratchet; the supersede-link rule stands
Date: 2026-12-04

ADRs grew by dated amendments (one reached 7,231 lines), so a reader had to replay every amendment to learn what holds now. Entries are rewritten in place (ADR-0067) and `scripts/docs_size.py` caps sizes (ADR-0066). The rule that stands: a superseding ADR has a `Supersedes: ADR-NNNN` line under its Date, the old ADR's Status reads `Superseded by ADR-NNNN`, each side names the other, and `scripts/adr_check.py` checks both sides and names the fix.

## ADR-0066: Committed Markdown Has a File Cap and a Line Cap

Status: Accepted
Date: 2026-12-11

Docs grow by addition, so `scripts/docs_size.py check` runs in CI and fails when:

- **Count.** More than `FILES` tracked `.md` files are counted. The fixtures under `docs/fixtures/`, the plugin's skill templates under `plugin/skills/` (ADR-0119), its output styles under `plugin/output-styles/` and any `third_party/` or `vendor/` path are exempt.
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
- **Renames.** A moved file is judged on its changed lines only, against its old path's docstring, so a moves-only commit of files with older comments passes and an edit to a moved file is checked in full; a rewrite that leaves a shim at the old path pairs with the new file as a copy.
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
- **Tree restored.** A hook sees the ref move, not the index or tree: `git switch`, `checkout` and `reset --hard` write the target's files before the ref update is refused, which left the main checkout holding another branch's tree under an unmoved `HEAD` (twice on 2026-12-23, every hook then broke). A `post-checkout` hook cannot fix it, since git dies before it runs when the ref update is refused. So the refusal in the `prepared` state, made in the main checkout, leaves a marker in the git directory that holds the refused target commit (the new value of the `HEAD` line or of the branch ref, resolved to a commit id); the `aborted` state git then reports finds it, removes it and restores only the paths of `git diff --name-only HEAD <target>` with `git restore --source=HEAD --staged --worktree`, and says so on stderr. Only the differing paths are restored because `git switch` carries a tracked file's uncommitted edit over when the file is the same in both commits, and a whole-tree restore would throw that edit away. A marker with no target (the target did not resolve) restores nothing and prints the manual command. The main checkout holds only `HEAD`'s tree after a refused move, and an edit to a file the target shares survives; a refusal from a linked worktree restores nothing. The guard is still not a lock: the files are written for a moment before they are restored.
- **Test.** `tests/test_main_ref_guard.py` runs the matrix in a temp clone: each refused move, each allowed worktree add, a worktree's commits and switches, the pull gate, the install modes, the tree after a refused `switch`, `checkout` and `reset --hard`, and an uncommitted edit that survives a refused `switch` to a branch sharing that file.

## ADR-0043: Main Pull When Green

Status: Accepted
Date: 2026-12-05

The serving checkout is pulled by `scripts/main_pull.py`, which refuses while CI is still running. A dispatch job's runner and client read their code from a pinned snapshot of the checkout (ADR-0143), so a running job does not hold the pull back; only a live runner whose record names no snapshot (one started from the checkout itself) refuses it, with one line naming the job and the pid, and `--when-green` defers like a claimed task. A pull under a runner that read the checkout's own files lost a job, and with several jobs running at once that refusal kept merged fixes out of the checkout for hours. `python scripts/main_pull.py --when-green --session INBOX_FILE` is meant to run detached, and ADR-0022's pull rules stand for the plain run.

- It fetches origin/dev, finds that commit's newest push run of CI and, while it runs, waits on it once with `gh run watch` (no loop of its own, since the watch blocks until the run ends). It then reads the run again. **The pull target is the newest commit whose push run passed.** Each merge to dev starts a CI run before the last one finishes, so with runs queued the head can stay pending for about 20 minutes while a merged fix waits behind it. The plain run walks the commits from the checkout's head to origin/dev, oldest first, reads each commit's newest push run, and fast-forwards to the newest commit whose run passed. A commit with no run, an unfinished run, a canceled run (counted as no run) or a red run stays open: it is never chosen, and no later commit whose push run skipped the code jobs is chosen past it, since the `changes` job of CI diffs only that push's range, so a docs-only push skips core, mcp-server and plugin and `ci-ok` counts a skip as a pass, and the open commit's code would land untested. A later green run whose core job ran (read with `gh run view --json jobs`) tested the tree that holds every commit before it and clears them all, so a green fix after a red or canceled run unblocks the pull; while the newest code-testing run is red, only an older green commit is chosen, or none. When no commit qualifies, the pull is refused with the red run, or with the newest open commit's state (no run, running, canceled). The summary line then names origin/dev's own state: no push run, a run still going, a red run, or a passed run that cannot be pulled to because an earlier commit's code is untested or red. `--when-green` still waits on the head's run and returns `red:` when the head's run failed; once the head's run passed, the pull walks as a plain run does.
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

**Exact bytes.** A text file ends with one newline that is not part of the text; the loader refuses a file without it, strips exactly that one and changes nothing else. `.gitattributes` keeps `profiles/**` at LF on every checkout. A text that ends in a newline is stored with two. The files are model-facing data: no docs lint, comment check or sweep edits them; a lint finding there is fixed in the lint's configuration. A test pins the SHA-256 of each composed Havne prompt (both reviewer variants and the engineer's), each layer note, the layer of a table of paths, the bridge fixture's debate fingerprint (`f37872e446c5a8f8`), a one-line core diff's round-1 review (`bcd6a6e3937f992e`) and that review's transcript.

**Selection.** A `projects.json` entry may name `"profile"`, a folder relative to `projects.json`. With no project named, or a project without a profile, the profile is `profiles/havne`. `profiles.py` loads a profile and imports, from this repository, only `local_reader`, `ui_copy_prompt` and `decisions`. `orchestrator --project` reads `projects.json` and passes the profile to the debate, which never imports `tasks/`. `reviewer_prompt.py` and `file_metadata.py` keep their public names, read from the default profile. `PROMPT_VERSION` is the profile's `prompt_version` (Havne's is `v11.4-marked-intent`), and each record names its profile. The MCP server's review tools use the default profile.

**The Python harvest** (`index_python.py`, `ast` only). From a module's top level it takes classes (annotated fields and public methods, with `__init__`, as a compact declaration; the docstring's first paragraph), enums with their literal values, type aliases (`type X = ...` and `X: TypeAlias = ...`) and upper-case names bound to a one-line literal of at most 80 characters. Entries have the C harvest's shape, so retrieval and the pack's format are unchanged; Python has no call sites to harvest, and functions are not harvested (the pack has no section for them; adding one is a pack-format change). With `--no-llm` a module's purpose is its docstring's first paragraph. A file that does not parse is listed under the index's `parse_errors` and kept without a harvest. The C, C++ and Qt harvest (`indexer.py`) is Havne's: typedefs, numeric constants and queued-connection call sites. Havne's profile says `c` and `../../llmorch/repo_context.json`.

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

`ruff check .` runs in CI's `comments` job on one Python version, with ruff pinned exactly in the `dev` extra of `pyproject.toml`. The pre-commit hook runs `scripts/ruff_staged.py` on the staged Python files: ruff's own output, then a line naming `ruff check --fix <files>`. It refuses, with the `pip install .[dev]` line, when ruff is missing or its version differs from the pin, so a missing tool never passes silently. The same hook runs `scripts/stop_writes_staged.py` when a staged `.py` sits under `tasks/`, `agent_tools/`, `scripts/` or `mcp_server/`, at the top level, or is `tests/test_stop_writes.py`: it runs the scan behind `GuardCoverage` (ADR-0103) and, for each unguarded write call, prints the file, function and kind of write, then the fix: call `stop_writes.check` before the write in that same function, with no exemption. The scan reads the working tree, not the staged blobs, so an unstaged edit can fail or pass a commit that CI sees differently. No runtime requirements file includes ruff. `pyproject.toml` holds the configuration and `requires-python`, nothing for packaging.

- **Rules.** `E`, `F`, `W`, `B` and `I` (pycodestyle, pyflakes, bugbear, import order), less three: `E501`, since prompts, layer notes, docstrings and test inputs copied from records are long lines that are data; `E731`, a named lambda; and `B905`, a `zip` without `strict=`, whose default is the behavior the code wants. `mcp_server/web.py` ignores `B008`, because a `Depends` call in a default is how FastAPI injects. `src` names the root, `tests` and `tests_mcp`, so the test helpers sort as first-party.
- **Hits.** A closure over a loop variable that runs inside its own iteration carries `# noqa: B023`; every other hit is fixed. Import sorting moves imports only within a block, never across code; the one import-time side effect, `tests/support.py` turning the GPU guard off, is read at call time, so the order does not matter.
- **Model-facing text.** A fix never changes a prompt, template, layer note, fixture snippet, MCP tool docstring or a test input copied from a record. A rule that would is ignored for that file in `per-file-ignores`. The debate fingerprint and the pinned prompt tests show the output unchanged.
- **Adding a rule.** Add it to `select` or drop it from `ignore`, run `ruff check .`, fix the behavior-neutral hits in their own mechanical commit and ignore the rest per file. A ruff upgrade is a pin change in the `dev` extra of `pyproject.toml` with its new hits handled the same way.

## ADR-0103: One Switch Stops Every Outward Write

Status: Accepted
Date: 2026-12-15

A file `STOP_WRITES` in the records directory stops every outward write at once; `STOP_WRITES.<project>` stops one project's. Reads, board work and local files keep running. `python -m tasks stop-writes on|off|status [--project P] [--reason TEXT]` and the `stop_writes` MCP tool (`off` needs an admin token over HTTP) set and clear it; a file is also set by hand.

- **One function at each write site.** `tasks/stop_writes.check(site, project, repo)` is the first line of the function that makes the write, never a caller's: `GitHub._api` for every method but GET (reviews, dismissals, reruns, comments), `GitHub.remove_label`, `pr_notify.send` (session messages, the CI and conflict notices), the fix-pr and main-conflict and restack pushes, restack's pull request, prune's apply (worktree removals, branch deletes and tags) and the keeper's click, type and new-chat. The keeper also reads the switch as its own kill file, so it holds instead of failing a pass.
- **A refusal sends nothing and marks nothing failed.** `WritesStopped` is an `OSError`, so every send path already treats it as unsent and tries again next pass. pr-watch turns it into the pull request's step line `writes stopped: <why>` and goes on reading; infra rerun drops the rerun so it is tried again after the switch is off; approve_at_green returns a callback, never an approval. A refusal is logged once per site and reason change, to the log and to `stop_writes.log` in the records directory.
- **Scope.** A write that names a repository is stopped by the global file or its project's file; a repository no project names is stopped by any project's file. A switch file is named exactly `STOP_WRITES` or `STOP_WRITES.<name>`, in that case on every platform, so `stop_writes.log` is never one. A write with neither (a session message, the keeper) answers to the global file alone.
- **Fail closed.** A records directory or a switch file that exists but cannot be read counts as stopped. A records directory that does not exist has no switch set.
- **Coverage.** A test greps the code for pushes, REST methods other than GET, `gh` writes, branch deletes, keyboard and click calls and pipe writes, and fails on a function that makes one and holds no `stop_writes.check`; another table calls each site with the switch on and expects no `gh`, `git push` or CDP call. The last test module of a run fails when the run changed the checkout's `mcp_records/stop_writes.log`, so a test that mocks `reason` also patches `_append` or uses a temp records directory.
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

## ADR-0144: A Recorded Hand Check Lands Its Branch When CI Is Green, With No Model

Status: Accepted
Date: 2026-12-17

A lane that pushed and reported waits for the coordinator to see the CI line, merge dev in when it moved, wait for a second green and fast-forward dev; the line reaches only the coordinator, so the lane sits idle on a green run. The land step does the mechanical part and leaves the decision where it is: the coordinator's hand check is the only thing that puts a branch on the queue, and nothing else lands.

- **The queue.** `<project>.land/queue.json` beside the project's other state files (`pr_watch/`, not the coordination state folder, whose check refuses unlisted files), an ordered list written whole under a lock file. The file also keeps `lanes`, each lane name's inbox file given with `--lane-inbox` (an override of the lane's own file), so a later check for that lane may leave the flag out. An entry is `branch`, `sha` (the head the check covered), `lane`, `want`, `stage` and `checked`; the order of the list is the order of the checks, and a second check of a branch replaces its entry and moves it to the tail. Only the head is worked; the rest wait their turn. A queue file that is there but cannot be read, does not parse or holds a row without its fields is refused by every command and left as it is, never read as empty and written back; only a missing file is an empty queue.
- **The command.** `python scripts/land.py check <branch> <sha> --project P --lane NAME [--lane-inbox FILE]` records `check OK <branch> <sha>` and then works the head; a given inbox is remembered for the lane, and with none given the lane's own file (`<project>-inbox/<lane>.json`, saved by the lane session's `ci_inbox` hook, ADR-0134) is read at each send. It refuses a sha that is not 40 hex digits, the branches `dev` and `main`, a lane with neither (the message names the file and `--lane-inbox`) and a branch whose pushed head is not that sha (`git ls-remote`). `status` prints the queue; `drop <branch>` removes an entry; `event` is the trigger below and is never run by hand.
- **The trigger.** A project with `notify.ci_line` (ADR-0134) starts `scripts/land.py event` for each CI line the webhook sends of a run of `.github/workflows/ci.yml` (the run's workflow file path, the file `land.py` reads with `gh run list --workflow`, not its display name) while the queue has an entry, with the run's branch, sha and conclusion; a run of any other workflow file, or one whose path is missing, starts nothing, so its result is never taken for CI's. The webhook starts it detached and does not wait (the forwarder expects a quick reply; the queue's lock serializes runs), its output goes to `land.log` beside the queue, and a start that fails is written there and returned as a webhook line. The head waits at stage `ci` for the line of its `want` sha on its branch (`sha`, later the merge commit) and at stage `dev` for the line of the sha it put on dev, on branch `dev`; that line carries the result. Any other event, and every `check`, makes a waiting head read its state from `gh run list` once (stage `ci`: the newest run at `want` on its branch; stage `dev`: the newest run at `want` on `dev`), so a line the webhook missed while it was down is healed by the next event or check; there is no timer and no repeated read.
- **The step.** On a green for the head: (1) the branch's pushed head must still be `want`. (2) `git fetch origin dev`. When `origin/dev` is an ancestor of `want`, push `want:refs/heads/dev` (a plain push, so git refuses anything but a fast-forward) and move to stage `dev`. (3) When dev has moved, `git merge-tree --write-tree origin/dev <want>` makes the merge in the object store, touching no checkout: a conflict refuses; a clean tree becomes a merge commit with parents `want` and `origin/dev` (`git commit-tree`), pushed to the branch (a fast-forward of it, so a branch that moved is refused), and `want` becomes that commit at stage `ci`: the step waits for its green line, then runs again. `commit-tree` runs no local hook, so CI is the gate for that merge commit, which is why nothing lands before its own green line. A push of dev that git rejects because dev moved meanwhile merges the new dev in instead.
- **The pull.** The line for the dev sha, green, runs `main_pull.pull` (`scripts/main_pull.py`), and its summary line goes to the coordinator verbatim, since it carries the server restarts and held claims: it refuses unless the checkout is on `dev`, the move is a fast-forward and the push run of CI passed, so ADR-0043's rules and the board-code lock apply unchanged. A red dev line is reported and nothing is pulled.
- **Refusals.** Each is reported, drops the head and goes on to the next entry, and none lands: a red run (the line's conclusion and, from ADR-0134's line, its job and step), a conflict, a branch head that is not `want` (a lane pushed after the check: the check is void, check again), a git or gh failure (it names the command), a failed main pull (dev is already at the sha, so the line says so and that the main checkout still needs its pull) and a red dev run. A tool error never counts as green.
- **The lines.** One line to the lane's inbox and one to the project's `notify.inbox_file` for each ending: `land: <branch>@<sha 12> landed on dev, main checkout pulled` to the lane and `land: <lane> <branch>@<sha 12> landed on dev: <the pull's summary line>` to the coordinator, or `land: <branch>@<sha 12> not landed: <reason>` to both; a merge of dev into the branch sends the lane alone `land: <branch> now at <sha 12> (merged dev), waiting for its CI; pull before you push`. A pipe that is closed or a missing inbox is printed, never a reason to stop; the queue's state is written before any line is sent.

- **Squash landing.** Pull requests into dev land by squash through auto-merge, which the coordinator arms on a pull request that is not a safety pull request; dev is protected with its required checks, not strict, so a pull request behind dev still merges when they pass. A project's dispatcher passes the same method (`dispatch.merge_method`, ADR-0143). The pull request from dev to main keeps merge commits.

- **No stash in a lane.** A lane never runs `git stash`: the stash is one list shared by every worktree of a clone, so one lane's pop can apply or drop another lane's entry. A change to set aside goes on a commit or a branch.

- **Bounds.** Every git and gh call the step and `main_pull` make ends after 300 seconds (a `gh run watch` is the one unbounded call, since waiting is its job) and is refused with `gh auth status` as the fix. An inbox line is written over the session's pipe; on Windows a pipe whose session is not reading blocks a write forever, so the write runs in a worker that is abandoned after 5 seconds and refused as a `TimeoutError` naming the fix (start the session again so its `ci_inbox` hook saves a fresh inbox file). That covers the land step, `main_pull`, pr-watch's passes and the push notice (ADR-0149). On a scratch branch the stages took: `git push` 3 s, the pre-push precheck 9 s, `ci-wait` 0.7 s (import 0.35 s; its registration waits at most 30 s for the pass lock), so the unbounded writes and calls above are the stages that can block.
- **Known limits.** The step the webhook starts is a child of the listener and inherits its kill-on-close job when the job assignment works, so a service that is killed or restarted can stop a step midway; the queue file is written whole under the lock, so it never holds a partial entry, and a rerun of `check` with the branch's pushed head (a merge pushed before the kill included) records it again and the step goes on from there. A dev line missed with no later event or check holds the head until one comes; `status` shows it and `drop` clears it.

Tests fake git, gh and the inboxes with one scripted runner: the order of two checks, a replaced check, a green for an unrecorded branch or sha landing nothing, a ff land through to the pull, a merge that waits for its second green and then lands, a dev that moves during the push, a missed line healed by an unrelated event at each stage, the webhook start that never waits and its logged failure, and each refusal (red, conflict, moved branch, rejected push, failed pull, red dev run) with the lines both inboxes get; each refusal was seen to fail with its guard removed, and a pipe that never reads, a call with no answer in time and the unbounded watch; the timeout tests were seen to hang with the bound removed.

## ADR-0145: A Session's Fixed Context Is Counted From Its Sources, With No Model

Status: Accepted
Date: 2026-12-17

Every session loads text before its first turn: the agent doc and what it imports, the memory index, skill descriptions, tool schemas, the output style and hook output. Cutting that text is only measurable against a count that does not move between runs on the same tree, so the count is a command and not a reading of a transcript.

- **The command.** `python -m agent_tools context-cost [--project P | --config FILE] [--root DIR] [--role R] [--json]` prints, per role, one line per source (bytes and estimated tokens, biggest first, ties by name) and then the role's total. The estimate is bytes divided by `bytes_per_token` (default 4), rounded up, and the header names it; it is not a tokenizer count, and the first-turn tokens of M-64 are the check on it.
- **The config.** The project's `context_cost` block in projects.json, or the same object in a file: `roles` (role name to a list of sources), `shared` (sources every role loads) and an optional `bytes_per_token`. Nothing is hard-coded to a machine: a path is relative to the root (`--root`, else the project's root), and `~` and environment variables expand. A source is `file` (`path`, and `imports: true` to follow `@path` imports of existing files outside code spans and fences, each its own line, once per role, to a depth of 5), `skills` (`glob` over SKILL.md files; each costs the `- name: description` line a listing shows, not its body), `rules` (`glob` over rule files; only a file with no `paths` front matter loads at start and costs its bytes, the name says how many of the files do) or `command` (`argv` run without a shell in `cwd` with a timeout, default 30 seconds; its stdout is the cost, for hook output and a captured tool schema).
- **Unread is not zero.** A missing or unreadable file, a glob that matches nothing, a skill file that cannot be read and a command that fails, times out or is missing print `unread (reason)` after the counted lines, add nothing to the total, and the total line says how many were left out. The exit status is 1 when any source is unread and 2 for a bad config, so a baseline never silently omits a source.
- **Stable.** The sizes are file bytes and a command's stdout bytes, with no time or run state read by the tool, so two runs on one tree print the same lines; a command source is stable when its command is.
- **Tokens per task.** `python -m agent_tools task-tokens` reads the lane transcripts the project's `task_tokens` block names (`transcripts` folders or globs, `opener` with one group for the lane name, `coordinator`): a task starts at a user or peer message matching the opener and ends at the lane's last `SendMessage` to the coordinator, by name or by the address the coordinator's messages came from; a task with no report is cut and listed, not counted. A turn is one API message however many rows repeat it, tokens are input, cache write, cache read and output summed over the span, and base tokens are the session's first turn.

Tests build a tree and pin the order, the total and the named estimate, a shared file counted once per role, each unread cause with its exit status, imports (a fence, a code span, a missing target, a cycle through a relative path), a skill's listing bytes, a command's stdout, each bad config and the project block as the default; the import cycle and the unnormalized relative path were seen to fail before the path was normalized.

## ADR-0149: A Lane Is Told What Became of a Push Whose Client Died During the Precheck, and the Parity Build Is Capped

Status: Accepted
Date: 2026-12-18

On a Havne pull request the low-memory reaper killed a lane's push call, but the pre-push precheck, its WSL sanitizer and coverage build included, ran on for over 40 minutes at 11 GB, and the lane never learned the outcome. The hook cannot keep git alive, but it can say what became of the push.

- **The notice.** `precheck --pre-push` reads its process ancestors when it starts (Windows `CreateToolhelp32Snapshot`, Linux `/proc`) and keeps the pid of the nearest `git` process, the `git push` that ran the hook; the hook's `$PPID` is not used, since git for Windows gives it 1. With no git found, or no reader on the platform, nothing is sent. When the precheck ends and that process is gone, the push cannot happen, and `push_notice.after` sends one line, `pre-push <branch>@<sha 12>: precheck passed, but the push command was gone, so nothing was pushed: run git push again` or `precheck refused (<failed checks>), and the push command was gone; nothing was pushed`, to `<project>-inbox/<lane>.json` of the worktree's lane mark (ADR-0134) through `pr_notify.note`, once per branch, sha and pid. A lane file that is missing or closed sends it to `notify.inbox_file` as `for <lane> (its inbox is gone): ...`; a worktree with no mark sends nothing; an installed hook needs no change. A running client gets no line, its own output is the answer, and output to a closed pipe is dropped with the exit status unchanged. A client that is alive while the lane's shell is gone is not noticed: git finishes the push itself.
- **The build.** The parity build runs as a `--run` turn in the machine build slot (ADR-0139, ADR-0142). `precheck.parity.jobs` (a whole number, 1 or more) fills `{jobs}` in `build`, so `cmake --build build-cov -j {jobs}` is capped; without the key `{jobs}` is `$(nproc)`, and a `jobs` that `build` never takes is refused with the fix. Havne sets 4.

Tests pin the line for a pass and a refusal with the failed checks named, none for a running client or no pid, the pid found being the one checked, the nearest git above a precheck (a wrapper git, a helper that is not git, a cycle, an unknown start), a hook run by a real `git push` finding that live push, the lane file, the project inbox with the lane named, a worktree with no mark, no inbox anywhere and an unreadable head, one line per sha, the precheck command's call and a closed output, the job cap in the script and its default, the config refusals, and the slot around the build; each was seen failing with its code reverted.

## ADR-0153: A Changed Command-Line File Must Touch Its Doc, Known Gaps Are a Baseline, and the Command Reference Prints on Demand

Status: Accepted
Date: 2026-12-18

Docs drift because a command gains a flag or a script appears and no doc is touched, and no check says so. `scripts/docs_map.py` gates and baselines the docs, and `scripts/docs_ref.py` prints the command reference; each failure names the fix.

- **Map gate.** `scripts/docs_map.json` maps each file that builds a command line (`llmorch/orchestrator.py`, `agent_tools/cli_parser.py`, `tasks/__main__.py` and `tasks/dispatch.py`, `mcp_server/__main__.py` and `tracing_prs.py`) to its heading in `docs/usage.md`. `lint` fails on an entry with no tracked path, doc or heading anchor, and on a tracked file that holds `ArgumentParser(` or `.add_parser(` in the root or one of those packages and is in no entry. `check <base> <head>` fails a pull request that changes a mapped path and none of that entry's doc files; a line `Docs: none (<why>)` in the pull request body waives it and the reason is printed. The check runs in the PR text workflow, which reruns on a body edit, so adding the waiver needs no push or reopen.
- **Gaps baseline.** `gaps` lists each `agent_tools` and `tasks` subcommand that no user doc names (as `python -m <cli> <word>` or a backticked word), and each top-level module and script whose file name no user doc names. User docs are the tracked Markdown outside `docs/decisions/`, `docs/fixtures/`, the plugin's skills and output styles, and `third_party/`. `scripts/docs_gaps_baseline.txt` records the known gaps: a gap not in it fails, and a line that is no longer a gap fails, so the file only shrinks until `gaps write` is run on purpose.
- **Reference.** `python scripts/docs_ref.py` prints every parser's and subparser's `--help` at a fixed width of 80, from `orchestrator.build_parser()`, `agent_tools.cli_parser.build_parser()` and `tasks.__main__._parser()`. Nothing is committed: a generated copy would restate the code, and its layout differs across Python minor versions. The parsers' names also feed the gaps check, which imports the core modules, so CI runs `pip install .` first.

- **README coverage.** The `readme` section of `scripts/docs_map.json` maps each major subsystem (tribunal, task board, pr-watch, dispatcher, agent tools, MCP server, plugin, eval harness, tests) to `paths` and the `words` the README must contain, any one of them, in any case. `lint` fails when an entry's files exist and the README names none of its words, with the fix in the message. It also fails when a top-level package, or a family of more than 5 `.py` files sharing a folder and a prefix before the first underscore (`tasks/dispatch_*.py`), matches no entry's paths, so a new subsystem forces a README mention or an entry with a `why` in place of `words` for naming none. CI runs it with the rest of `lint`.

Tests pin the pattern and anchor rules, each lint refusal, the gate with a doc touched, untouched, waived and waived without a reason, the gap kinds and the baseline's new and stale sides, the reference's fixed width, trailing space and walk of every subcommand, and that the committed map lints. Each rule was seen to fail with its code removed.

## ADR-0173: A Standing Pull Request From Dev to Main Is Kept and Armed by a Nightly Workflow

Status: Accepted
Date: 2026-12-25

Main is protected with the required check `ci-ok`, the aggregate job of `.github/workflows/ci.yml`, and takes merge commits. `.github/workflows/release-pr.yml` keeps one pull request from dev to main so the merge needs no hand step.

- **The run.** It runs nightly at 09:00 UTC and on `workflow_dispatch`, with `contents: write` (auto-merge acts as whoever armed it, here the run's token, which must push the merge commit to main) and `pull-requests: write`, the `gh` CLI and the run's own token. When dev has no commit main lacks it ends. Otherwise it finds the open pull request with head dev and base main, creates it as `chore(release): merge dev into main` when none exists, and rewrites its body each run.
- **The body.** `scripts/release_pr.py` reads the `git log --first-parent origin/main..origin/dev --format=%s` subjects, which end in `(#N)`, and prints one bullet each, dropping subjects that start with `Merge pull request` or `Merge branch`, whose old branch names the prose check refuses. The body stays under 60,000 characters; lines that do not fit are left out and the body says how many.
- **The arm.** The workflow arms `gh pr merge --merge --auto` only when the newest `ci-ok` check run on dev's head commit succeeded and the pull request has no `hold` label. Otherwise it runs `--disable-auto`, ignores the error when nothing was armed, and writes the reason to the job summary. A pull request opened with the run's token starts no workflows, so the `ci-ok` run from the push to dev on the same commit is what satisfies the protection. A merge made with the run's token starts no push workflow on main, so main gets no CI run of its own for that merge; dev's run on the same tree is the check.

The release pull request carries every commit since main, each already checked when it landed on dev, and a newer rule can fail an old one that cannot be reworded, so the PR text workflow skips its commit-message step on a pull request from dev to main; the title and body step still runs there.

Tests pin the body's bullets, the dropped merge subjects, the cap and the count of lines left out; each was seen failing with its code broken.
