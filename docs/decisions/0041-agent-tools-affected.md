# ADR-0041: The Tests a Change Names

Date: 2026-12-05
Status: Accepted

This ADR adds a command to ADR-0007's `agent_tools`; ADR-0007 and its
no-model rule stand.

## Context

A Havne session that changes a few files runs the whole suite, or picks
tests by reading the files, to learn what the change touches. Havne
already states the answer in the repository: each source file's
`Testing:` header names its suites and their binary (`// Testing: UNIT:
BridgeTest.Relay* (test_bridge)`), `tests/CMakeLists.txt` registers each
script's self-test with `add_test`, and a changed test file names its
own cases. Reading those is checkable work with no judgment in it.

## Decision

`python -m agent_tools affected <base>..<head> [--repo R]` lists the
tests a git range's changed files name, read from git objects (no
checkout). `base...head` starts from their merge base. A rename is a
delete and an add.

- **What names a test.** For each changed file: its `Testing:` header
  (a comment line in its first 40 lines, with the comment lines after
  it indented two spaces or more), read at the head, or at the base
  for a deleted file; any `add_test` in the head's CMake files whose
  command names the file under `${CMAKE_SOURCE_DIR}`,
  `${PROJECT_SOURCE_DIR}`, `${CMAKE_CURRENT_SOURCE_DIR}` or
  `${CMAKE_CURRENT_LIST_DIR}` (a `${...}` part of the test's name reads
  as `*`); and, when the file is itself a test file at the head, what
  it runs: a `test_*.py` or `*_test.py` file is its pytest node id, a
  `conftest.py` its folder, a C or C++ file its `TEST`, `TEST_F`,
  `TEST_P` and `TYPED_TEST` suites.
- **Reading a header.** A ctest name is a capitalized word ending in
  `Test`, with an optional `.case` that may end in `*`. `Suite.stem`,
  where the stem is a tracked Python test file's (`PythonTest.test_export`),
  is that file's pytest node id instead; beside one, a bare stem
  (`test_session`) is one too, unless it is in parentheses, where Havne
  writes a test binary's name. Anything else in the header (BENCH,
  Vehicle, manual smoke, a fuzz target) names no test.
- **The answer.** One `ctest -R` pattern, each name anchored
  (`^Suite\.` for a suite, `^Suite\.case$` for a case, a trailing `*`
  as a prefix, a name another name's prefix covers left out), and the
  pytest node ids. A suite no `TEST` macro and no `add_test` name in the
  head registers stays in the pattern and is listed as unregistered. A
  file that names no test is listed as such, with its header when it
  has one; it is never matched to a test by its name or folder.
- **The digest.** The range and counts, the pattern, the node ids, the
  unregistered suites, the files that name no test, then one line per
  file while the whole stays near 1 KB; `--json` gives every file with
  its names, how it named them and its header.
- **Exit status.** 1 when a changed file names no test, 0 when each
  does, 2 when the repository or range cannot be read.

**Versions.** `agent_tools.VERSION` becomes 0.10.0.

## Consequences

- A session runs the tests its change names in place of the whole
  suite, and sees which files nothing names, so it knows what the run
  leaves unchecked.
- The answer is as good as the headers: a stale header runs the wrong
  tests, and the unregistered list catches only a suite name nothing
  registers, not a registered suite that no longer covers the file.
- A test registered through a binary's discovery and named in no
  header or `TEST` macro of a changed file is not found; the file is
  listed as naming no test.
- The tests build temporary repositories with Havne-style headers and
  CMake registrations.
