"""The failing lines of the CI job types Havne's workflows print, found by their signature in the log; pure."""

import re

from agent_tools import ctest_log

MAX_LINES = 6

_FLAKE_FAILED = re.compile(r"^flake gate: failed under --gtest_repeat=\d+ --gtest_shuffle: (?P<bad>.*)$")
_FLAKE_EXE = re.compile(r"^flake gate: \S+ x\d+: ")
_FLAKE_BAD = re.compile(r"\S+ \(exit -?\d+\)|\S+")
_STDERR_END = re.compile(r"^(?:\s*$|flake gate:|Running main\(\)|Repeating all tests|\[[=\- ]+\]|Note: )")
_REPEAT = re.compile(r"^Repeating all tests \(iteration")
_RUN = re.compile(r"^\[ RUN      \] (?P<case>\S+)")
_DONE = re.compile(r"^\[(?:       OK |  FAILED  )\] ")
_DOCS_TOTAL = re.compile(r"^docs size: \d+ Markdown files")
_DOCS_FAIL = re.compile(r"^FAIL \S")
_TIDY_FAIL = re.compile(r"^tidy\s+FAIL\b")
_TIDY_ENTRY = re.compile(r"^\s+\S+\s{2,}\S")
_GTEST_FAILURE = re.compile(r"(?:\d+: Failure|\(\d+\): error:)")


def _crashed(lines: list[str]) -> list[str]:
    """The cases a binary started and never finished: its last `[ RUN ]` before a
    new repeat, a new binary or the end of the log."""
    out, running = [], None
    for line in lines:
        started = _RUN.match(line)
        if started:
            running = started["case"]
        elif _DONE.match(line):
            running = None
        elif (_REPEAT.match(line) or _FLAKE_EXE.match(line)) and running:
            out.append(running)
            running = None
    return list(dict.fromkeys(out + ([running] if running else [])))


def _stderr(lines: list[str]) -> list[str]:
    out = []
    for i, line in enumerate(lines):
        if _FLAKE_EXE.match(line):
            for x in lines[i + 1:]:
                if _STDERR_END.match(x):
                    break
                out.append(x.strip())
    return list(dict.fromkeys(out))


def gtest_failure(lines: list[str]) -> list[str]:
    """The first gtest assertion's file:line and its Expected and Which is lines."""
    error = ctest_log.first_error(lines)
    return error if error and _GTEST_FAILURE.search(error[0]) else []


def flake_gate(lines: list[str]) -> list[str]:
    failed = next((m for m in map(_FLAKE_FAILED.match, lines) if m), None)
    if failed is None:
        return []
    bad = _FLAKE_BAD.findall(failed["bad"])
    cases = [x for x in bad if "(exit" not in x]
    cases += _crashed(lines) if len(cases) < len(bad) else []
    out = [f"flake gate case: {c}" for c in cases] or [f"flake gate failed: {failed['bad']}"]
    out += [f"flake gate stderr: {x}" for x in _stderr(lines)]
    return out + gtest_failure(lines)


def docs_size(lines: list[str]) -> list[str]:
    if not any(_DOCS_TOTAL.match(x) for x in lines):
        return []
    return [x.strip() for x in lines if _DOCS_FAIL.match(x)]


def tidy_size(lines: list[str]) -> list[str]:
    start = next((i for i, x in enumerate(lines) if _TIDY_FAIL.match(x)), None)
    if start is None:
        return []
    entries = []
    for x in lines[start + 1:]:
        if not _TIDY_ENTRY.match(x):
            break
        entries.append(x.strip())
    return [" ".join(lines[start].split())] + entries


def failing_lines(lines: list[str]) -> list[str]:
    """What names the failure, for the first job type whose signature the log
    holds: a flake gate run, a docs size check, clang-tidy's size baseline
    or a gtest assertion; none for any other log."""
    for find in (flake_gate, docs_size, tidy_size):
        found = find(lines)
        if found:
            return found[:MAX_LINES]
    failed = ctest_log.parse(lines).failures()
    return gtest_failure(failed[0].output)[:MAX_LINES] if failed else []
