# ADR-0007: Deterministic Tools for Hosted Agents

Date: 2026-11-30
Status: Accepted

## Context

Havne's coding sessions run on a paid hosted model. Havne's coordinating
session estimated on 2026-11-30 where their tokens go, largest first:
cold reads of work branches by a separate hosted-model session (about 90-100K
tokens each, three to six a day), mutant loops (several turns per mutant,
5-50 mutants a branch), build and test logs (a full ctest log runs to
hundreds of KB), merges, and batches of rule edits. Much of that work is
checkable without judgment: whether a test failed and where, whether the
binary that crashed was built from the current source, whether a
reviewer's quote is in the file, whether a mutant was killed.

The task board (ADR-0006) moves judgment to another model and checks its
answer. This ADR covers the other half: the checkable parts, done by code
with no model at all, so a session reads a short answer instead of the
raw material.

## Decision

A package, `agent_tools`, run as `python <repo>/agent_tools <command>`
from any directory, standard library only (plus `adjudication` for the
hedge patterns). Every command prints short plain text, or JSON with
`--json`, meant to stay under about 2,000 tokens, and says what it left
out. No command calls a model or the network.

- `ctest <log>`: each test that did not pass, with its status, time and
  first error at file:line (gtest, QtTest, Python tracebacks), the last
  case a hung or crashed binary started, and the run's totals.
- `build <log>`: each failed Ninja step with its first error and a count
  of the rest; an error shared by many steps (one broken header) once,
  with a count. MSVC, GCC, Clang, linkers, CMake and Ninja, with GitHub
  Actions' line prefixes removed.
- `stale`: whether a test binary is older than the code it was built
  from, read from a Ninja tree without running Ninja (the build files for
  the link graph, `.ninja_deps` for headers, file times to decide). `ctest`
  runs it for each failed test. A crash in a stale binary is not evidence
  about the current source; that cost Havne's sessions two false alarms on
  2026-11-30.
- `findings`: a reviewer's findings checked against a commit through
  `git show` and `git grep`: is each quote in the cited file, at or near
  the cited line; is each identifier the claim names in backticks in the
  file or the repository; does the claim hedge (the debate's
  `HEDGE_PATTERNS`). Facts only, never a verdict: a finding that passes
  every check can still be wrong.
- `mutants <plan>`: a mutant loop as one command, one line per mutant
  (killed, survived, did not build, error). A mutant is a file, a line, the
  exact old text, the new text and the test meant to kill it.

Every command reads only, except `mutants`, which writes the mutated file
and always restores it. Its rules each answer a failure Havne's sessions
hit by hand: old text that is absent or occurs twice refuses the plan
before anything runs; the original bytes are backed up under the git
directory, and a backup left by a dead run blocks every run until
`--recover`; a restore is touched (a restore that kept the old file time
left a mutant built in, twice) and checked by SHA-256; a test command that
ran no test is an error, not a survivor; each kill test must pass
unmutated first; with the project's lock command, the whole step from
edit to rebuild runs inside one lock.

The reviewed project stays configuration: build and test commands are
templates in the mutant plan, the build directory comes from the ctest
log, and nothing names Havne's paths.

## What is not known

- The saving. Each tool replaces reading raw material the session may not
  have read whole anyway; no session's tokens have been counted with and
  without a tool. On 2026-11-30 a 907 KB failing ctest log digested to
  seven lines, and a real cold-read finding checked in under a second.
- Whether the stale check's file times hold on every Havne tree: a source
  restored with its old time looks up to date, to Ninja as well.
- Whether `mutants` holds up on a real build. It is tested with synthetic
  build and test commands only; its first real run is a small plan on one
  Havne lane.

## Consequences

- A session needs permission to run the command in its own settings;
  that is the project's choice.
- Reviewer prompts get the most from `findings` when every finding cites
  `path:line` and a quote copied from one source line.
- A tool's output format is read by agents, not models in this repo, so a
  change to it needs no `PROMPT_VERSION` bump; `agent_tools.VERSION` marks
  it.

## Amendment (2026-12-01): Python unittest output, version 0.2.0

A CI log of this repo's own failing run (`gh run view --log-failed`)
gave `ctest` and `build` nothing: the tests were Python unittest, not
ctest, and the GitHub Actions prefixes were left on every line, because
a step's first line carries a byte order mark before its timestamp and
`gh` prints the escape character as a literal `^[`. Both are fixed in
the log reader. `ctest` and `build` also read Python unittest runs in
any log (`agent_tools/unittest_log.py`): each run's totals and verdict,
and each FAIL or ERROR block with the traceback's last frame and its
exception line. A runner's checkout prefix is removed from the path.
Either command exits 1 when a run failed. `ctest` leaves out a run it
has already digested as a failed test's output, so each failure is
named once. On that log the digest is
four lines, naming `tests_mcp/test_http.py:137` and its
`AssertionError`. `agent_tools.VERSION` becomes 0.2.0.

## Amendment (2026-12-03): pytest output, version 0.3.0

`ctest` and `build` read only unittest among Python runners, and a
project without ctest had no command for its test log. `ctest` and
`build` now also digest pytest runs (`agent_tools/pytest_log.py`): each
run's totals line, and each FAILURES or ERRORS block named by its node
id from the short test summary, with the block's last `path:line` and
its `E` lines. A summary line with no block (`--tb=no`) still counts as
a failure; captured output is skipped. A run fails when its totals name
a failure or an error, or when it holds a failure. A new command,
`tests <log>`, digests a pytest or unittest log alone and exits 2 when
the log holds neither, so a log it cannot read never reads as a pass.
The parser is tested on output written in pytest 8's format; no real
pytest log has been read yet, and other runners are not read.
`agent_tools.VERSION` becomes 0.3.0.
