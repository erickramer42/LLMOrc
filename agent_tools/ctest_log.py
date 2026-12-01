"""A ctest log reduced to what failed and where: each test that did not
pass, its status and time, and the first error its output shows (a gtest
assertion, a QtTest FAIL! with its Loc, a Python traceback's last frame,
else the first line naming an error), plus the run's totals. Pure: works on
lines; reading the file is the caller's.
"""

import re
from dataclasses import dataclass, field

from agent_tools.logtext import shorten, source_location

_START = re.compile(r"^\s*Start\s+\d+: ")
_RESULT = re.compile(
    r"^\s*(?P<index>\d+)/(?P<total>\d+) Test\s+#(?P<num>\d+): (?P<name>\S+)\s*\.*\s*"
    r"(?P<status>.*?)\s*(?:(?P<secs>\d+(?:\.\d+)?) sec)?\s*$")
_LONE_SECS = re.compile(r"^\s*(\d+(?:\.\d+)?) sec\s*$")
_PERCENT = re.compile(r"^\s*(\d+)% tests passed, (\d+) tests? failed out of (\d+)")
_TOTAL_TIME = re.compile(r"^Total Test time \(real\) =\s*([\d.]+) sec")
_LISTED = re.compile(r"^\s*(\d+) - (\S+) \(([^)]*)\)\s*$")
_GTEST_MSVC = re.compile(r"^(?P<file>.+?)\((?P<line>\d+)\): error: ?(?P<msg>.*)$")
_GTEST_GNU = re.compile(r"^(?P<file>.+?):(?P<line>\d+): (?P<msg>Failure.*)$")
_QT_FAIL = re.compile(r"^FAIL!\s*: (?P<msg>.*)$")
_QT_LOC = re.compile(r"^\s*Loc: \[(?P<file>.+?)\((?P<line>\d+)\)\]")
_PY_HEAD = re.compile(r"^(?:FAIL|ERROR): \S")
_PY_FRAME = re.compile(r'^\s*File "(?P<file>[^"]+)", line (?P<line>\d+)')
_PY_EXC = re.compile(r"^\w+(?:\.\w+)*(?:Error|Exception|Exit)\b.*")
_ANY_ERROR = re.compile(r"\berror\b|\bassert|\bfatal\b|\bexception\b", re.IGNORECASE)
_RUNNING = re.compile(r"^\[ RUN      \] (.*)$|^PASS   : (.*)$")
_GTEST_END = re.compile(r"^\[  FAILED  \]|^\[       OK \]")
_DETAIL_LINES = 4

PASSED = "Passed"


@dataclass
class TestResult:
    num: int
    name: str
    status: str
    secs: float | None
    output: list[str] = field(default_factory=list)


@dataclass
class CtestRun:
    project: str | None = None
    total: int | None = None
    failed_count: int | None = None
    real_secs: float | None = None
    results: list[TestResult] = field(default_factory=list)
    listed_failed: list[tuple[int, str, str]] = field(default_factory=list)
    not_run: list[tuple[int, str, str]] = field(default_factory=list)

    def failures(self) -> list[TestResult]:
        seen = {r.num: r for r in self.results if r.status != PASSED
                and not r.status.startswith("Skipped")}
        for num, name, why in self.listed_failed:
            seen.setdefault(num, TestResult(num, name, why, None))
        return sorted(seen.values(), key=lambda r: r.num)


def _status(raw: str) -> str:
    raw = raw.lstrip("*").strip()
    return re.sub(r"\s{2,}", " ", raw) or "unknown"


def parse(lines: list[str]) -> CtestRun:
    run = CtestRun()
    current: TestResult | None = None
    section = None
    for i, line in enumerate(lines):
        if line.startswith("Test project "):
            run.project = line[len("Test project "):].strip()
            continue
        m = _RESULT.match(line)
        if m:
            secs = m.group("secs")
            if secs is None and i + 1 < len(lines):
                lone = _LONE_SECS.match(lines[i + 1])
                secs = lone.group(1) if lone else None
            current = TestResult(int(m.group("num")), m.group("name"),
                                 _status(m.group("status")), float(secs) if secs else None)
            run.results.append(current)
            run.total = run.total or int(m.group("total"))
            continue
        if _START.match(line):
            current = None
            continue
        if _LONE_SECS.match(line) and current is not None and not current.output:
            continue
        if _PERCENT.match(line):
            m = _PERCENT.match(line)
            run.failed_count, run.total = int(m.group(2)), int(m.group(3))
            current = None
            continue
        if _TOTAL_TIME.match(line):
            run.real_secs = float(_TOTAL_TIME.match(line).group(1))
            continue
        if line.startswith("The following tests FAILED"):
            section = run.listed_failed
            continue
        if line.startswith("The following tests did not run"):
            section = run.not_run
            continue
        listed = _LISTED.match(line)
        if section is not None and listed:
            section.append((int(listed.group(1)), listed.group(2), listed.group(3)))
            continue
        if current is not None and current.status != PASSED:
            current.output.append(line)
    return run


def _following(lines: list[str], start: int) -> list[str]:
    out = []
    for line in lines[start + 1:start + 1 + _DETAIL_LINES]:
        if not line.strip() or _GTEST_END.match(line):
            break
        out.append("  " + line.strip())
    return out


def _python_error(lines: list[str], start: int) -> list[str] | None:
    frame = None
    for j in range(start, len(lines)):
        f = _PY_FRAME.match(lines[j])
        if f:
            frame = source_location(f.group("file"), f.group("line"))
        elif frame and _PY_EXC.match(lines[j]):
            return [f"{frame}: {lines[j].strip()}"]
    return None


def first_error(lines: list[str]) -> list[str] | None:
    """The first error in a test's output, location first, a few lines at
    most; None when no line names one."""
    for i, line in enumerate(lines):
        m = _GTEST_MSVC.match(line) or _GTEST_GNU.match(line)
        if m:
            return [f"{source_location(m.group('file'), m.group('line'))}: {m.group('msg')}"
                    ] + _following(lines, i)
        m = _QT_FAIL.match(line)
        if m:
            loc = next((_QT_LOC.match(x) for x in lines[i + 1:i + 3] if _QT_LOC.match(x)), None)
            where = source_location(loc.group("file"), loc.group("line")) + ": " if loc else ""
            return [where + m.group("msg")]
        if _PY_HEAD.match(line):
            found = _python_error(lines, i)
            if found:
                return found
    for line in lines:
        if _ANY_ERROR.search(line):
            return [line.strip()]
    return None


def last_started(lines: list[str]) -> str | None:
    """The last test case a hung or crashed binary started (gtest RUN, QtTest PASS)."""
    for line in reversed(lines):
        m = _RUNNING.match(line)
        if m:
            return (m.group(1) or m.group(2)).strip()
    return None


def describe(result: TestResult) -> list[str]:
    secs = f", {result.secs:g} s" if result.secs is not None else ""
    lines = [f"{result.status} #{result.num} {result.name}{secs}"]
    output = result.output
    if not any(x.strip() for x in output):
        lines.append("  (no output in the log)")
        return lines
    error = first_error(output)
    started = None if result.status.startswith("Failed") else last_started(output)
    if error is None and started is None:
        error = ["last lines:"] + [x.strip() for x in output if x.strip()][-3:]
    lines += ["  " + shorten(x) for x in error or []]
    if started:
        lines.append(f"  last case started: {shorten(started, 160)}")
    return lines
