# Agent Tools

The model-free `agent_tools` package: its rules, the log digests, the usage log, the run wrapper, the tests a change names, the moves check, a lane's start footer and coordination row and the local CI precheck. The pull request and CI commands are in [agent-tools-github.md](agent-tools-github.md), the merge, fix, restack and release commands in [agent-tools-fixes.md](agent-tools-fixes.md).

## ADR-0007: Deterministic Tools for Hosted Agents

Status: Superseded by ADR-0027 in its no-network rule, ADR-0053 in its usage log's no-text rule and ADR-0059 in its no-model rule for fix-pr --apply; the rest stands
Date: 2026-11-30

Hosted coding sessions spend most of their tokens on checkable work: cold reads of branches, mutant loops, build and test logs (a full ctest log runs to hundreds of KB), merges. Code does that work with no model, so a session reads a short answer instead of the raw material.

A package, `agent_tools`, runs as `python <repo>/agent_tools <command>` from any directory, standard library only (plus `adjudication` for the hedge patterns). Every command prints short plain text, or JSON with `--json`, within about 2,000 tokens, and says what it left out. No command calls a model; only `ci`, `review`, `prs`, `flake-history`, `restack`, `release` and `fix-pr` reach GitHub, through `gh`.

- `ctest <log>`: each test that did not pass with its status, time and first error at file:line (gtest, QtTest, Python tracebacks), the last case a hung or crashed binary started, and the totals. It runs `stale` for each failed test.
- `build <log>`: each failed Ninja step with its first error and a count of the rest; an error shared by many steps once, with a count. MSVC, GCC, Clang, linkers, CMake and Ninja, with GitHub Actions' line prefixes (and a step's byte order mark and literal `^[`) removed.
- `tests <log>`: a pytest or unittest log alone; exits 2 when the log holds neither, so an unreadable log never reads as a pass.
- `stale`: whether a test binary is older than the code it was built from, read from a Ninja tree without running Ninja (build files for the link graph, `.ninja_deps` for headers, file times to decide). A crash in a stale binary is no evidence about the current source.
- `findings`: a reviewer's findings checked against a commit through `git show` and `git grep`: each quote is in the cited file at or near the cited line, each backticked identifier is in the file or repository, and the claim does not hedge (the debate's `HEDGE_PATTERNS`). Facts only, never a verdict.
- `mutants <plan>`: a mutant loop as one command, one line per mutant (killed, survived, did not build, error). A mutant is a file, a line, the exact old text, the new text and the test meant to kill it.
- `where <symbol> [--repo R] [--commit C]`: the symbol's definitions, callers outside tests and uses in tests, each with `file:line`, the enclosing function or test and the line, clipped. It takes a name, `Class::name` or `Class.name`; a qualified symbol keeps the definitions in that class and the uses written as a member access.
- `usage`: reads the usage log back (ADR-0053).

**Read only, except `mutants`**, which writes the mutated file and always restores it. Old text that is absent or occurs twice refuses the plan before anything runs; the original bytes are backed up under the git directory, and a backup left by a dead run blocks every run until `--recover`; a restore is touched (a restore that keeps the old file time leaves a mutant built in) and checked by SHA-256; a test command that ran no test is an error, not a survivor; each kill test must pass unmutated first; with the project's lock command, the whole step from edit to rebuild runs inside one lock.

**Log readers.** `ctest` and `build` also read Python unittest runs (each run's totals and verdict, each FAIL or ERROR block with the traceback's last frame and exception line) and pytest runs (the totals line, each FAILURES or ERRORS block named by its node id from the short test summary, with the block's last `path:line` and its `E` lines; a summary line with no block still counts as a failure; captured output is skipped). A runner's checkout prefix is removed from a path. Either command exits 1 when a run failed, and leaves out a run already digested as a failed test's output, so each failure is named once.

**`where` reads git objects at the commit** (`git grep` for the files that name the symbol, one `git cat-file --batch` for their text), so it needs no checkout and never sees uncommitted edits. `index_symbols.py` (standard library only) reads Python through `ast` and `tokenize`, and C, C++ and QML through regular expressions and a brace scan on text with comments and string contents blanked: functions, declarations, classes, structs, enums and enumerators, namespaces, macros, typedefs and aliases, variables outside function bodies, and QML components, functions, properties, signals and ids. A test is a file under a `test`, `tests`, `testing`, `unittests` or `autotests` folder, or named `test_*`, `tst_*`, `*_test` or `conftest.py`. The C++ pass is a heuristic, not a compiler: a definition made through a macro, or a call through a pointer or a template it cannot see, is missed, and a name used for several things is listed under all of them. The answer is ten definitions, 25 callers and 12 test sites at most, the rest counted per file; forward declarations and Python imports are counted, not listed, and a Python file that does not parse is named. Exit 0 when the commit defines the symbol; 1 when nothing defines it, or no code file names it; 2 when the repository, commit or symbol cannot be read.

**The usage log.** Each call run through `python <repo>/agent_tools` or `python -m agent_tools` appends one JSON line to `logs/agent_tools_usage.jsonl` (git-ignored): UTC time, subcommand, input bytes (the named log, plan or findings file plus stdin), bytes to stdout and stderr, exit status, duration, `agent_tools.VERSION` and, when the call raised, the exception's class name. `AGENT_TOOLS_USAGE_LOG` names another file or turns the log off with `off`. `main` called from Python, `usage` itself and the mutant runner's internal step do not write it. A log write that fails is dropped without a word: output and exit status never change. A line cut by a crash counts as unreadable.

The reviewed project stays configuration: build and test commands are templates in the mutant plan, the build directory comes from the ctest log, and nothing names Havne's paths. A session needs permission to run the command in its own settings; that is the project's choice. A tool's output is read by agents, not by models in this repo, so a change to it needs no `PROMPT_VERSION` bump; `agent_tools.VERSION` marks it.

Unknown: the token saving (no session has been counted with and without a tool), whether the stale check's file times hold on every tree (a source restored with its old time looks up to date, to Ninja as well), and whether `mutants` holds up on a real build (tested with synthetic commands only).

## ADR-0053: The Usage Log Names Its Caller

Status: Accepted
Date: 2026-12-06
Supersedes: ADR-0007

The usage log counts calls per command, which cannot show whether a tool pays off for one kind of session or which session keeps misusing one. This supersedes ADR-0007's rule that a log line holds no text; the rest of ADR-0007 and ADR-0027 stand.

**The caller.** Each line has `caller`: the call's `--caller C` (every command but `usage` takes it), else `AGENT_TOOLS_CALLER`, else the name of the git repository holding the working directory (its folder's basename, never its path; a linked worktree reads as its main checkout's name, taken from the `.git` file without running git), else `unknown`. A blank value counts as unset. A call argparse refuses still names the `--caller` it was given. Havne's sessions set `havne1` to `havne8` per lane and `havne-sub` for the coordinator's helpers.

**A misuse's reason.** A call that exits 2 also logs `error`: the first nonblank line of its stderr past argparse's usage block, at most 300 characters. It can hold an argument or a path; the log stays local and git-ignored. No other exit logs stderr text.

**Reading it back.** `usage [--since D] [--caller C]` groups the counts by caller, then by command; `--caller C` keeps one caller. A line with no `caller` reads as `unknown`. The JSON form's `callers` maps a caller to its commands.

**Every command.** The logged command is any subcommand the parser defines, read from the parser itself, so a new command is counted with no list to update; a word the parser does not know is logged as null.

A session that sets neither the flag nor the variable reads as its repository, so all lanes of one repository merge into one caller. A repeated misuse points at the help text or the brief that caused it.

## ADR-0039: Run a Build or Test Command, Keep Its Log, Print a Summary

Status: Accepted
Date: 2026-12-05

Sessions run a build or the tests straight through their shell tool, and the whole output lands in their context before a digest can cut it; saving it first and digesting after is a step that gets dropped. `python -m agent_tools run [--log F] [--cwd D] [--timeout S] -- <command>` runs the command and prints a summary of about 1 KB in place of its output.

- **The run.** The command runs as given, with no shell (a pipeline or a shell builtin goes through `sh -c` or `cmd /c`; an alias or a `.cmd` script needs the shell named in the command), in `--cwd` or here, with stdin closed so a prompt ends instead of waiting. Stdout and stderr go together, byte for byte, to the log file. A timeout (1,800 s by default, 0 for none) kills the command's whole process tree, as `mutants` does.
- **The log.** `--log` names the file, never pruned; without it, a new file under `logs/agent_tools_run/` next to the tools, named by local time, process and program, in a folder that keeps the newest 50 logs.
- **The summary.** Two lines always: the exit code (or the timeout) with the time taken and the command, then the log's path and size. Then the digest that fits the log: `ctest`'s when it holds ctest results (without the stale check, which is `ctest <log>`'s), `tests`' when it holds only Python test runs, `build`'s when the command failed with build errors, else, for a failed command, its last eight non-blank lines. A command that exits 0 with none of these prints the two lines alone. Digest lines are cut to 160 characters and kept while the summary stays within 1,024 bytes; a last line counts the lines left out and names the digest command to read them all from the same log. A log mixing a failed build and a ctest run shows the ctest digest.
- **Exit status.** 1 when the command exits nonzero, times out, or the digest names a failure (a test run that failed under a command that exited 0); 2 when there is no command or it cannot start; else 0. The command's own code is in the first line.
- **JSON.** The command, exit code, whether it timed out, seconds, the log's path and size, the digest used, the lines cut and the summary lines.
- **Usage log.** Its input bytes are the log's size, so `usage` shows what the summary saved.

`run` executes whatever it is given, so with `mutants` it is one of two commands that can change the project, through the command it runs. Its own writes are the log and the pruning of its default folder.

## ADR-0041: The Tests a Change Names

Status: Accepted
Date: 2026-12-05

Havne states in the repository which tests a file touches: each source file's `Testing:` header names its suites and binary (`// Testing: UNIT: BridgeTest.Relay* (test_bridge)`), `tests/CMakeLists.txt` registers each script's self-test with `add_test`, and a changed test file names its own cases. Reading those is checkable work, so a session runs the tests its change names in place of the whole suite.

`python -m agent_tools affected <base>..<head> [--repo R]` lists the tests a git range's changed files name, read from git objects (no checkout). `base...head` starts from their merge base. A rename is a delete and an add.

- **What names a test.** For each changed file: its `Testing:` header (a comment line in its first 40 lines, with the comment lines after it indented two spaces or more), read at the head, or at the base for a deleted file; any `add_test` in the head's CMake files whose command names the file under `${CMAKE_SOURCE_DIR}`, `${PROJECT_SOURCE_DIR}`, `${CMAKE_CURRENT_SOURCE_DIR}` or `${CMAKE_CURRENT_LIST_DIR}` (a `${...}` part of the test's name reads as `*`); and, when the file is itself a test file at the head, what it runs: a `test_*.py` or `*_test.py` file is its pytest node id, a `conftest.py` its folder, a C or C++ file its `TEST`, `TEST_F`, `TEST_P` and `TYPED_TEST` suites.
- **Reading a header.** A ctest name is a capitalized word ending in `Test`, with an optional `.case` that may end in `*`. `Suite.stem`, where the stem is a tracked Python test file's (`PythonTest.test_export`), is that file's pytest node id instead; beside one, a bare stem (`test_session`) is one too, unless it is in parentheses, where Havne writes a test binary's name. Anything else in the header (BENCH, Vehicle, manual smoke, a fuzz target) names no test.
- **The answer.** One `ctest -R` pattern, each name anchored (`^Suite\.` for a suite, `^Suite\.case$` for a case, a trailing `*` as a prefix, a name another name's prefix covers left out), and the pytest node ids. A suite no `TEST` macro and no `add_test` name in the head registers stays in the pattern and is listed as unregistered. A file that names no test is listed as such, with its header when it has one; it is never matched to a test by its name or folder.
- **The digest.** The range and counts, the pattern, the node ids, the unregistered suites, the files that name no test, then one line per file while the whole stays near 1 KB; `--json` gives every file with its names, how it named them and its header.
- **Exit status.** 1 when a changed file names no test, 0 when each does, 2 when the repository or range cannot be read.

The answer is as good as the headers: a stale header runs the wrong tests, the unregistered list catches only a suite name nothing registers, and a test registered through a binary's discovery and named in no header or `TEST` macro is not found (its file is listed as naming no test).

## ADR-0046: Whether a Change Only Moves Lines

Status: Accepted
Date: 2026-12-06

A split of a large file by purpose must only move code: each removed line is added back somewhere else, byte for byte, and what it adds besides is includes, guards, namespaces and build lines. Whether every removed line comes back is a count with no judgment in it.

`python -m agent_tools moves <base>..<head> [--repo R] [--ignore-whitespace] [--max-new N]` reads the range's `-U0` diff from git objects (no checkout); `base...head` starts from their merge base. A rename is a delete and an add.

- **Matching.** The removed lines and the added lines are two multisets; whitespace counts and blank-only lines are left out of both, since a split re-spaces. `--ignore-whitespace` matches lines with their ends trimmed and each inner run of whitespace read as one space, so a reindented line matches and a string's changed spacing still does not. A removed line is matched in its own file first, then in any file.
- **Binary files.** A file git reads as binary has no lines: the blob it removes must be added back as the same blob, and a blob it adds is new. A type change (a file made a link) is a removal and an addition. A mode change is listed.
- **The digest.** The range, the file count, how many removed lines come back and how many added lines are new, then each removed line that does not come back at its base `file:line`, the mode changes, and the new added lines grouped by file at their head line numbers, cut near 1 KB. `--json` gives the counts first (`removed`, `reappeared`, `missing`, `new`), then every line.
- **Exit status.** 1 when a removed line does not come back, or when more added lines are new than `--max-new` allows; 0 otherwise, new lines listed but not failing; 2 when the repository or range cannot be read, or the diff's file sections do not match its file list.

The check is on the multiset, not on order: a shuffled block, or a line moved into the wrong function, passes, and a line removed in one place and added in another counts as moved even when the two were never the same code (a common `}`). Reading the new lines and building the head remain the reviewer's.

## ADR-0070: A Lane's Start Footer and One Coordination Row, Without a Model

Status: Accepted
Date: 2026-12-11

A project that runs several agent lanes repeats two chores every session: writing each lane's start footer (the terminal rule, where to read, the tools line) by hand, and editing one row of the shared coordination table. Both are text assembly and a table edit, so code does them and a hand-typed footer cannot drift from the one before it.

Both commands read `lanes.json` in the project's profile folder (the `profile` entry of its `projects.json` project); no project is named in code. The file holds `template`, a list of lines, and `board`, the table's place and limits. A missing file, a template without `{lane}` or `{task}`, or a placeholder it does not know is refused with the fix.

`python -m agent_tools brief --lane L (--task-file F | --pr N) [--project P]` prints the template's lines with the lane's name, the task and `{tools_dir}`, the checkout the command runs from. The task is the task file's text, or with `--pr` the pull request's facts, read-only.

- **One pass.** Each placeholder is replaced once, in one pass, so a `{lane}` inside the task stays text.
- **Refused.** A lane name with a space, a task file that is missing or empty, both `--task-file` and `--pr` or neither, a pull request that is not open or that gh cannot read.
- **The pull request's task.** Its number, title, branch and head sha8; the worktree holding the branch and the fix when one blocks a checkout (`owner`, ADR-0079); the review items that hold at the head as severity, `file:line` and the claim's first words, blockers first (`review`); each red CI job with its first error (`ci`), marked when the same job is red on main's newest push run of that workflow. A part that cannot be read says so on its line and the rest stands. The text is capped at 2,000 bytes: the lists show 8 items and 4 jobs, and a line past the cap is counted with the commands that list all.
- **The template.** The Havne profile's tools line names `owner` and `round`, and says to run `precheck` (bare, so origin/main..HEAD) before `land.sh`; its terminal rule is unchanged.

`python -m agent_tools board set-row <key> <text> [--project P] [--apply] [--dry-run]` replaces one row of the table under the `board.section` heading.

- **The key.** A row's first cell, exactly (a ref such as `lane [162aa8]` is part of it). The header, the rule row and rows below the table's first blank line are not keys. An unknown key is refused with the keys it has; a key on two rows is refused with both line numbers.
- **The text.** A plain text replaces the row's last cell. A text starting with `|` is the whole row, and its first cell must be the key. A `|` inside a cell, a line break and a row over `board.max_line_chars` are refused.
- **The file.** A file with more than `board.max_lines` lines is refused with its count, before any edit, so the edit never grows the file past the limit its hook enforces. Every other line is written back byte for byte, order and line endings included.
- **Dry run.** The output is the unified diff. A file git tracks is written only with `--apply`; one it does not track (a shared state folder outside any repository) is written at once, and `--dry-run` writes nothing in either case.
- **Exit status.** 0 for a diff shown or written, 2 for a refusal.

Each refusal and the byte-for-byte rule have a test that fails when its check is removed (the one-pass replacement, the line endings, the tracked dry run, the duplicate key, the blank-line end of the table, the line limit). The footer and the rows in the tests are copied from a project's real start message and coordination edits. The pull request's task is tested with a fake gh that refuses every call but `pr view` and GET, and with git's two reads: the full text, a job red only on the pull request, an unread part, a closed pull request, the size cap with the lists widened so only the cap holds, the exclusive flags, a task file's footer byte for byte, and the profile's template. `agent_tools` is at 0.25.0.

## ADR-0078: A Project's Cheap CI Checks Run Locally Before a Push

Status: Accepted
Date: 2026-12-12

A push whose docs, comments or C++ break a check that CI runs costs a lane one cycle of about 40 minutes to learn it, and the checks involved are scripts the project already holds. `python -m agent_tools precheck <base>..<head> [--project P] [--repo PATH]` runs them locally and prints one line per check, with no model and no write in the project.

- **The commands come from ci.yml.** The tool reads the project's `.github/workflows/ci.yml` and takes each `python3 -P|-I scripts/X.py ...` line of the selected jobs (`SELECT`: the scope job's docs-size and file-length steps, cited-tests, workflow-check's comment check), so a flag CI changes is followed. `"$base"` and `HEAD` in a line are the range's two ends; any other shell variable is refused. A selected script with no line in its job is a failed check naming `SELECT`, so drift is loud. The scripts run from the checkout with `python -P`, never copies, and `PYTHONDONTWRITEBYTECODE` set.
- **The range.** The head must be the checkout's HEAD, since the scripts read the tree; `--repo` takes a worktree that has it. The project's root is the default, and with no range the tool reads `origin/main..HEAD`. A base that is a local branch strictly behind `origin/<branch>` is read from the remote ref, and a `range:` line says so with the commit count (a stale local `main` otherwise counts every merged commit's comments as the branch's); nothing is fetched.
- **clang-tidy.** It runs on the changed `.c`, `.cc`, `.cpp` and `.cxx` files under the folders `scripts/tidy.sh` filters to (read from that script) and on the sources that reach a changed header, directly or through other headers, same-stem first and at most 12 per header, said in the output. The compile database is a `compile_commands.json` in `build-tidy-qt`, `build-tidy` or any other `build*/` folder of the checkout, in that order, and only one whose paths are this checkout's counts; with none, the failure says to configure with `-DCMAKE_EXPORT_COMPILE_COMMANDS=ON` (Havne's CMakeLists and presets do not set it) or to run `scripts/tidy.sh --qt`. The binary is `$CLANG_TIDY`, the project's `build-tidy-venv`, else PATH's, at the version `.github/clang-tidy-requirements.txt` pins; a newer major runs with a warning that a pass is not proof CI passes, an older one or another version of the same major fails, and `CLANG_TIDY_ANY=1` accepts any. A changed source missing from the database, no database, no binary or another version is a failure with the fix, never a pass. A size-check line (function length, complexity) is counted and not judged: the baseline ratchet needs the whole tree, and CI keeps it.
- **Every open pull request on a new main.** `tasks/main_ci.py`'s pass calls `tasks.main_precheck.run(board, project, main_sha, github, inbox)` once per new main commit, and the function stands alone for a webhook to call. For each open pull request it builds the merge of main and the head with `git merge-tree --write-tree` in a scratch repo that reads the clone's objects (alternates) and writes its own, so the clone's checkout, index and refs are untouched; a conflict is pr-actions' job and the pull request is skipped. The scripts run on that scratch tree with `python -m agent_tools precheck` minus clang-tidy (`check(..., tidy=False)`), no model. Per-pull-request state (`main_precheck.json` beside the other pr_watch files) holds the main and head last checked and the failing checks; a failure the pull request did not have at its previous check is sent once, naming the check, the file (the script's first line) and the fix, to the lane waiting on the branch (`pr-ci` waiters), else to the project's inbox. A repeated failure stays quiet; a message that cannot be sent is tried again at the next pass.
- **A pre-push hook.** `precheck --install-hook [--project P] [--repo PATH]` prints the hook and writes nothing; `--apply` writes it to the checkout's `pre-push` path (`git rev-parse --git-path`, so `core.hooksPath` counts) and marks it executable. A `pre-push` file without the tool's marker line is never overwritten, with or without `--apply`; a managed one is replaced when it differs and left alone when it does not. The hook holds the project's name and no path: it needs `$LLMORC_DIR` (the llmOrchestrator checkout) in the environment and, when that is unset, says so and lets the push through, since a push must not stall on an unset variable. It runs `precheck --pre-push`, which reads git's pushed refs on stdin: a deleted ref is skipped, a ref that is not the checkout's HEAD is named as not checked (the scripts read the tree), a new branch reads from `origin/main`, any other reads from the remote's old commit, and a base the clone lacks falls back to `origin/main`. The cheap checks block the push on a failure; clang-tidy that cannot run (no compile database, no binary, another version) is `skipped` with its fix and never fails the push, while a clang-tidy finding still blocks. A plain `precheck` still fails on a missing database.
- **A compile database outside the checkout.** The project's `lanes.json` may hold `"precheck": {"compile_db": "<path to compile_commands.json>"}` (absolute, `~` or relative to the checkout), or `--compile-db` gives it, for a build kept in WSL. Each entry's file is matched to the checkout's file by its longest tail that exists in the checkout, and clang-tidy runs with `-p` on the database's folder, so the hook runs where the build's paths are valid (in WSL for a WSL build). A path that does not read says to configure the build with `-DCMAKE_EXPORT_COMPILE_COMMANDS=ON` and set `compile_db`.
- **Output and status.** `name: pass`, `name: fail` with the script's first six lines, or `name: skipped (reason)`, where skipped means nothing for the check to look at (no changed C++). Exit 0 when nothing failed, 1 when a check failed or could not run, 2 when the repository or range cannot be read.

Tests run the scripts and clang-tidy through a fake runner on ci.yml and tidy.sh lines recorded from Havne (`docs/fixtures/agent_precheck/`), and one test reads Havne's own ci.yml when its checkout is beside this one, so a renamed script fails there. The main-push check is tested with real git merges in a temporary repository and a fake script runner: a table of a merge that passes in both parents and fails together (a doc at 300 lines on main plus a line from the pull request, Havne #250 at 7b9a7616), the quiet repeat, a conflict skipped, the clone left byte for byte, and an unsent message retried; the first case fails when the check reads the head alone. The hook is tested in a temporary git repository: a table of dry run (nothing written), apply (executable, no machine path), a foreign hook refused with and without `--apply`, a second install quiet, a managed hook replaced, an unsafe project name and `core.hooksPath`; a table of pushed refs (update, new branch, delete, not checked out); and, through the fake runner, a failed script blocking, a missing database or binary skipped, a clang-tidy warning still blocking and a database outside the checkout. Each fails with its change reverted. The result cache, the generated moc headers and the Qt-free jobs' compile and test steps are not reproduced. `agent_tools` is at 0.27.0.

## ADR-0079: Which Lane and Worktree Hold a Pull Request's Branch

Status: Accepted
Date: 2026-12-12

A session driving a red pull request asks the same thing before it touches the branch: is a lane working on it, and which worktree has it checked out, since git refuses a second checkout of a branch another worktree holds. The answer is in three places (GitHub for the head, `git worktree list` for the checkouts, the coordination table for the lanes), so code reads them and prints one line each.

`python -m agent_tools owner <pr> [--project P]` prints five lines: the branch, the head, the worktrees, the lanes and the fix.

- **The pull request.** One `gh pr view` gives the head branch, the head commit, the state and whether the branch is a fork's.
- **The worktrees.** `git worktree list --porcelain` in the project's checkout. A holder is a worktree with the branch checked out (marked when its commit is not the head) or one detached at the head. Each shows its path, locked (with git's reason), missing on disk, and clean or dirty from `git status --porcelain`, or dirty unknown when git cannot say. No holder prints `no holder`.
- **The lanes.** The project's `lanes.json` names the coordination file and its Sessions table (ADR-0070). A Sessions row names the pull request when its text holds `#<pr>` as a whole number or the branch as a whole token (`#25` is not `#254`); the first `- Open` line of the file is split at each `; #<number>` and the segments naming it are printed too. A file that cannot be read leaves the other lines and prints `not read:` with the fix.
- **The fix.** A worktree on the branch blocks a checkout of it: the line names the path to work in, or the lane to stop and release it, and warns against removing a locked or dirty worktree. A worktree detached at the head blocks nothing, so with no worktree on the branch the fix is none; a fork's branch is held by no local branch of its name.
- **Read only.** The git call is refused unless it is one of the two reads above, the gh call is `pr view`, and nothing is checked out, added or removed.
- **Exit status.** 0 for an answer, `no holder` included, 2 when gh, git or the project cannot answer.

The lane match is a pointer, not an assignment: a row that merely mentions the number (a lane waiting on it) is listed beside the lane doing the work, and a lane that never wrote the number in its row is not found. The tests cover the porcelain's locked, bare locked, detached and prunable blocks, the whole-number match, the unread coordination file, the fork and the refusal of every git call but the two reads. `agent_tools` is at 0.23.0.

## ADR-0081: One Digest of a Coordinator Round

Status: Accepted
Date: 2026-12-12

A coordinator's round reads the coordination file, the action queue, each open pull request's review and CI and main's CI: five or six calls, each answer longer than the round needs. `python -m agent_tools round [--project P]` prints them as one digest of at most `BUDGET` (1,536 bytes), with no model and no write.

- **Parts, in this order.** `now` (the first three bullets under the coordination file's `## Now`), `sessions` (the Sessions table's rows as lane and task), `queue` (the action list `tasks pr-actions` shows, imported from `tasks.pr_actions`, with `(since ...)` dropped and the list's heading kept only when it is stale), `prs`, `main` and `drift`. The file and table are found through the project's `lanes.json` (ADR-0070); the `## Now` heading is a constant.
- **`prs`.** One `gh pr list` gives each open pull request's head and branch. Its line is the number, the head's first 8 characters, the latest recorded review (`CHANGES`, `APPROVE`, `COMMENT`, at the head or at another commit, or `no review`), the items of that review that hold at the head as `file:line` (`review.report`, at most 3 and a count, blockers first, `items not read (why)` when the head is not fetched) and a word for CI. Red CI adds the first failing job's first error line (`ci.report`). No hold is read from `pr-watch` here: `queue` carries it.
- **`main`.** The newest push run of each workflow on main (`ci.flows`): `all N workflows success at <sha>`, else each workflow that is not a success with its state and commit, and for one still running the result of its newest finished run.
- **`drift`.** A pull request number the coordination file lists as open that GitHub shows merged or closed, found with `gh pr view`, at most 8 lookups, and each open pull request no lane names (the match of ADR-0079, so `owner` and `round` agree). A number counts as listed open when it is in the first `- Open` line or a Sessions row, outside parentheses, in no clause that says merged or closed and not after since, after, from, by, via, of or before.
- **`assign`.** When a lane-less open pull request waits on its author (an `author` item in the action list `queue` reads, or `mergeStateStatus` DIRTY), `drift` ends with one line, `assign: #250 -> havne2 (idle)`, pairing the waiting pull requests, oldest `since` first (a conflict with no list item last, by number), with the idle lanes in table order. An idle lane is a Sessions row whose task cell starts with `cleared`, `idle` or `done` and names no open pull request. A pull request left over reads `none idle for #254`, and `assign: none idle` says no lane is free. A row that names a pull request or its branch is a lane for it (ADR-0079), so no preference for the lane that last named it is possible. The line is a suggestion: nothing is written, and it is the first line of `drift` cut.
- **Failures.** Each part reads on its own: a failed one prints `<part>: not read (<why>)` and the rest print; a failed lookup or CI read stays on its line. Exit status 0, and 2 for a bad argument or an unknown project.
- **The budget.** Lines are capped at about 110 characters. When the total is over `BUDGET`, body lines are cut from the end of `now`, then `sessions`, `queue`, `prs`, `main` and `drift` to one line each, then to none, each cut counted as `... N more: --json lists all`; `--json` has every line and the byte count.

The tests use a fake gh (GET, `pr list` and `pr view` only; any other call fails the test), review records and a temp coordination file, and pin the budget on 40 open pull requests with long bullets and rows, the order of the cuts, a failed source of each kind, one failed lookup, the number rules, the `assign` pairing, order and idle rules, and the exit status. `agent_tools` is at 0.24.0.

## ADR-0083: A Fuzz Crash From CI's Artifact in About One Kilobyte

Status: Accepted
Date: 2026-12-12

A red fuzz job uploads one artifact: the harnesses' crash units and every log, about a megabyte of libFuzzer progress lines around the few that matter. `python -m agent_tools fuzz <N|#N|url|run id> [--project P] [--harness H] [--out DIR] [--json]` reads the newest run with a red fuzz job and prints the harness, the unit, the verdict, the harness's own stack frames and the command that reruns it, at most `BYTES` (1,300). The project's `fuzz.json` in its profile folder names the CI job and artifact, the folders in the artifact and the build and run commands; no project is named in code, and a missing or incomplete file is refused with the fix.

- **Run.** The pull request's branch runs, newest first, up to 6 red ones; the first whose job is red under the configured name. A run id or URL reads that run alone. A pull request with no such run exits 1 with the sentence; a run that uploaded no artifact, an expired one, one over 40 MB or one that is not a zip exits 2 with the fix (`ci --errors` for a job that failed before any harness ran).
- **Read only.** The calls are `gh api -X GET` (ADR-0049), the artifact's zip included; the zip is held in memory. Only each harness's unit and the first harness's log are written, to `--out` or a new temp folder, under names that match the libFuzzer unit pattern or a word and `.log`, never under the zip's own paths. A member over 8 times its cap is not read.
- **Harnesses.** Those the artifact's `failed` list names and those with a unit (`crash`, `leak`, `timeout`, `oom`, `slow-unit`); the first, or `--harness`, gets the full block, each of the next 3 one line, the rest a count.
- **The log.** CI's own symbolized output is read, not rebuilt. The verdict is the `SUMMARY:` line (else the `ERROR:` line) with the runner's workspace prefix dropped; a UBSan `runtime error:` line and an ASan `READ` or `WRITE of size` line follow it. The stack is the first one after the error line, cut to the frames in the harness's own code: the sanitizer, libFuzzer and libc frames that open it are skipped, and it ends at `LLVMFuzzerTestOneInput`, at libFuzzer's caller frames or after 5 frames. The unit's first 24 bytes are shown as hex with the rest counted.
- **The repro line.** The build commands and the run command from `fuzz.json` with the harness and the saved unit, a Windows path as its `/mnt` form, for a Linux checkout of the run's commit. The size cap drops stack frames before anything else.
- **`--rerun`.** Runs that command in `--checkout` (default: the project's root) through WSL on Windows or bash elsewhere, and prints reproduced with the verdict and frames, not reproduced, or the last lines of a failed build. It refuses a checkout not at the run's commit, and it names the missing parts (WSL, clang, cmake, make, the libFuzzer runtime, checked with the one-line link CI uses) and stops without building a toolchain. The build tree is `build-fuzz` in the checkout, as CI's; `--timeout` (1,800 s) stops a long build.

The log reading is tested on the deadly-signal crash and unit recorded from a Havne CI run (`docs/fixtures/agent_fuzz`, the unit decoded from the log's own Base64 line) and on ASan, UBSan and timeout logs written in libFuzzer's format. The command is tested on a fake gh that refuses everything but GET: the newest red run over a newer one with another red job, a run id, each refusal, the other harnesses, `--harness`, the size cap with 12 harnesses and 400-character names, a zip member that tries to leave the folder, and the rerun with a fake shell (a checkout at another commit, a missing tool, reproduced, not reproduced, a failed build, the timeout). `agent_tools` is at 0.26.0.

## ADR-0084: A Pull Request That Starts Conflicting With Main Gets Its Markdown Merged

Status: Accepted
Date: 2026-12-12

A pull request that conflicts with a new main waits for its author, and when the conflict is a changelog bullet or a doc line the fix is mechanical. `tasks/main_conflicts.py`'s `handle(board, project, proj, pull, main, inbox)` acts on a pull request found conflicting, with no model and no new poller. `tasks/main_precheck.py` already builds each open pull request's merge with main once per new main commit and per new head; where that merge conflicts it calls `handle` (`main_ci`'s pass passes it in), and the function stands alone for a webhook to call.

- **The transition.** A conflict is what `git merge-tree` reports for the head and main, the state GitHub calls dirty, read locally so no pull request's lazy `mergeable` is polled. State per pull request (`main_conflicts.json` beside the other pr_watch files) holds the head last acted on and whether it settled: a head is acted on once, however many mains follow, and a new head conflicting again is acted on again.
- **Code conflict.** When any conflicting file is not Markdown (`.md`, `.markdown`, or under `changelog.d/`), the project's inbox gets one line naming the pull request, its head, the files and `python -m agent_tools fix-pr N --apply --project P`. Nothing is pushed.
- **Markdown only.** The rules are `fix_pr_plan`'s: a CHANGELOG by `changelog.merge` (refused when near-repeat bullets need a pick), a `changelog.d/` file by the append-only union (refused when a side removed or changed a line), any other Markdown file only when every hunk is the same change on both sides (`hunk_rule`). A file none of them covers, a delete or add conflict, or a head branch in another repository gets the same one-line message with the reason. When every file resolves, a scratch repo over the clone's objects (as ADR-0078) merges main into the head, writes the files, commits `chore(merge): merge main into <branch>` with no attribution, runs the cheap precheck on that tree, and pushes only when it passes; a failing precheck sends its fix lines instead. The push goes to the clone's origin with no force, only when the branch still holds the head, and is read back. Nothing is merged on GitHub.
- **Failure.** A line is not settled, and so is tried again at the next pass, while the inbox is unreachable or an error (a moved branch, a refused push) has happened fewer than three times for that head; the third error is sent as the message.

Tests use real git merges and pushes against a bare origin, a fake inbox and a fake precheck: a table of the three resolvable Markdown kinds (each checked for two parents, both sides' lines, no markers and the commit subject), a table of a code file beside a doc and a doc with two different edits (nothing pushed, one message with its parts), once per head and again for a new head, a failing precheck, a fork, an unsent message retried and a push refused three times; `main_precheck` has a case that the conflict step is called until it settles. Each fails with its check removed. Git push to the project's origin joins the network exceptions of the module boundary.
