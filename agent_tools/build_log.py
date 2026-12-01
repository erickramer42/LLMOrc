"""A build log reduced to what broke: each failed Ninja step with its first
error and how many more it printed, errors repeated across steps (one
header breaking many objects) collapsed into one line with a count, and the
warning total. Reads MSVC (`file(12): error C2065`, `error LNK2019`),
GCC/Clang (`file:12:3: error:`, `undefined reference`), CMake and Ninja's
own errors; a log with no Ninja steps falls back to its error lines.
Pure: works on lines.
"""

import re
from dataclasses import dataclass, field

from agent_tools.logtext import shorten, source_location

_FAILED = re.compile(r"^FAILED: (?:\[code=\d+\] )?(?P<outs>.+)$")
_PROGRESS = re.compile(r"^\[\d+/\d+\] ")
_NINJA_END = re.compile(r"^ninja: (?:build stopped|error: )")
_ERRORS = [
    ("msvc", re.compile(r"^(?P<file>(?:[A-Za-z]:)?[^:(]+)\((?P<line>\d+)(?:,\d+)?\)\s*:\s*"
                        r"(?:fatal )?error (?P<code>[A-Z]+\d+)\s*:\s*(?P<msg>.*)$")),
    ("gnu", re.compile(r"^(?P<file>(?:[A-Za-z]:)?[^:\s][^:]*):(?P<line>\d+):(?:\d+:)?\s*"
                       r"(?:fatal )?error:\s*(?P<msg>.*)$")),
    ("link", re.compile(r"^(?P<file>\S.*?) : (?:fatal )?error (?P<code>LNK\d+):\s*(?P<msg>.*)$")),
    ("ld", re.compile(r"^(?P<file>.*?):?\s*(?:\(\.text.*?\):\s*)?(?P<msg>undefined reference to .*)$")),
    ("lld", re.compile(r"^(?:ld\.lld|lld-link|ld|ld64\.lld): error: (?P<msg>.*)$")),
    ("cmake", re.compile(r"^CMake Error at (?P<file>.+?):(?P<line>\d+)\s*(?P<msg>.*)$")),
    ("ninja", re.compile(r"^ninja: error: (?P<msg>.*)$")),
]
_WARNING = re.compile(r"\bwarning (?:C|LNK)\d+\b|: warning:")
_PROJECT_SUFFIX = re.compile(r"\s*\[[^\]]+\.vcxproj\]\s*$")
_LOCKED_HINT = "LNK1104 on an .exe or .dll: the file is usually held open by a running process"
_MAX_STEPS = 12


@dataclass
class BuildError:
    kind: str
    where: str
    message: str

    def text(self) -> str:
        return f"{self.where}: {self.message}" if self.where else self.message


@dataclass
class Step:
    target: str
    errors: list[BuildError] = field(default_factory=list)


@dataclass
class BuildRun:
    steps: list[Step] = field(default_factory=list)
    loose: list[BuildError] = field(default_factory=list)
    warnings: int = 0
    stopped: str | None = None


def match_error(line: str) -> BuildError | None:
    line = _PROJECT_SUFFIX.sub("", line.strip())
    for kind, pattern in _ERRORS:
        m = pattern.match(line)
        if not m:
            continue
        groups = m.groupdict()
        code = groups.get("code")
        message = f"{code}: {groups['msg']}" if code else groups["msg"]
        where = groups.get("file") or ""
        if groups.get("line"):
            where = source_location(where, groups["line"])
        elif where:
            where = where.replace("\\", "/")
        return BuildError(kind, where, message.strip())
    return None


def parse(lines: list[str]) -> BuildRun:
    run = BuildRun()
    step = None
    for line in lines:
        if _WARNING.search(line):
            run.warnings += 1
        m = _FAILED.match(line)
        if m:
            step = Step(m.group("outs").split()[0])
            run.steps.append(step)
            continue
        if _PROGRESS.match(line):
            step = None
            continue
        if _NINJA_END.match(line):
            run.stopped = line.strip()
            step = None
        error = match_error(line)
        if error is None:
            continue
        (step.errors if step is not None else run.loose).append(error)
    return run


def _repeats(run: BuildRun) -> dict[str, int]:
    counts: dict[str, int] = {}
    for step in run.steps:
        if step.errors:
            key = step.errors[0].text()
            counts[key] = counts.get(key, 0) + 1
    return counts


def describe(run: BuildRun) -> list[str]:
    """The digest's lines, without the header line the CLI adds."""
    lines, shown, counts = [], set(), _repeats(run)
    for step in run.steps[:_MAX_STEPS]:
        first = step.errors[0].text() if step.errors else None
        if first in shown:
            continue
        lines.append(f"FAILED {step.target.replace(chr(92), '/')}")
        if first is None:
            lines.append("  (no error line recognized; read the step in the log)")
            continue
        shown.add(first)
        lines.append("  " + shorten(first, 240))
        more = len(step.errors) - 1
        if more:
            lines.append(f"  +{more} more errors in this step")
        if counts[first] > 1:
            lines.append(f"  same first error in {counts[first] - 1} other failed steps")
        if "LNK1104" in first and re.search(r"\.(?:exe|dll)'", first):
            lines.append("  " + _LOCKED_HINT)
    hidden = len(run.steps) - _MAX_STEPS
    if hidden > 0:
        lines.append(f"... {hidden} more failed steps not shown")
    if not run.steps:
        seen = []
        for error in run.loose:
            if error.text() not in seen:
                seen.append(error.text())
        lines += [shorten(t, 240) for t in seen[:_MAX_STEPS]]
        if len(seen) > _MAX_STEPS:
            lines.append(f"... {len(seen) - _MAX_STEPS} more distinct errors not shown")
    return lines
