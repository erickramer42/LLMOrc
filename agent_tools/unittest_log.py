"""Python unittest output reduced to what failed: each FAIL or ERROR block's
test, the traceback's last frame and its exception line, plus each run's
totals (`Ran N tests in S`, then `OK` or `FAILED (...)`). A CI log can hold
several runs, one per job or suite, in log order. Pure: works on lines.
"""

import re
from dataclasses import dataclass, field

from agent_tools.logtext import shorten, source_location

_RULE = re.compile(r"^={20,}\s*$")
_DASH = re.compile(r"^-{20,}\s*$")
_HEAD = re.compile(r"^(?P<kind>FAIL|ERROR|UNEXPECTED SUCCESS): (?P<name>\S+)"
                   r"(?: \((?P<id>[^)]*)\))?(?P<rest>.*)$")
_RAN = re.compile(r"^Ran (\d+) tests? in ([\d.]+)s\s*$")
_VERDICT = re.compile(r"^(?:OK|FAILED)\b.*$")
_FRAME = re.compile(r'^\s*File "(?P<file>[^"]+)", line (?P<line>\d+)')
# A hosted runner's checkout prefix: /home/runner/work/<repo>/<repo>/ or D:\a\<repo>\<repo>\
_RUNNER_ROOT = re.compile(r"^(?:/(?:home|Users)/runner/work|[A-Za-z]:[\\/]a)[\\/][^\\/]+[\\/][^\\/]+[\\/]")
_DETAIL_LINES = 3


@dataclass
class Failure:
    kind: str
    test: str
    body: list[str] = field(default_factory=list)


@dataclass
class Run:
    ran: int | None
    secs: float | None
    verdict: str
    failures: list[Failure] = field(default_factory=list)


def _block(lines: list[str], start: int) -> tuple[Failure, int]:
    """The FAIL or ERROR block whose head is lines[start], and the index after it."""
    m = _HEAD.match(lines[start])
    test = (m.group("id") or m.group("name")) + m.group("rest").rstrip()
    j = start + 1
    if j < len(lines) and _DASH.match(lines[j]):
        j += 1
    body = []
    while j < len(lines) and not _RULE.match(lines[j]) and not _DASH.match(lines[j]):
        body.append(lines[j])
        j += 1
    return Failure(m.group("kind"), test, body), j


def parse(lines: list[str]) -> list[Run]:
    runs: list[Run] = []
    pending: list[Failure] = []
    i = 0
    while i < len(lines):
        if _RULE.match(lines[i]) and i + 1 < len(lines) and _HEAD.match(lines[i + 1]):
            failure, i = _block(lines, i + 1)
            pending.append(failure)
            continue
        ran = _RAN.match(lines[i])
        if ran:
            verdict = next((x.strip() for x in lines[i + 1:i + 4] if _VERDICT.match(x)), "")
            runs.append(Run(int(ran.group(1)), float(ran.group(2)), verdict, pending))
            pending = []
        i += 1
    if pending:
        runs.append(Run(None, None, "no totals in the log", pending))
    return runs


def first_error(body: list[str]) -> list[str]:
    """The traceback's last frame with the exception line after it, and up
    to a few lines of its detail; else the block's first lines."""
    last = None
    for j, line in enumerate(body):
        if _FRAME.match(line):
            last = j
    if last is not None:
        frame = _FRAME.match(body[last])
        where = source_location(_RUNNER_ROOT.sub("", frame.group("file")), frame.group("line"))
        after = body[last + 1:]
        k = next((n for n, x in enumerate(after) if x.strip() and not x[0].isspace()), None)
        if k is not None:
            detail = []
            for x in after[k + 1:k + 1 + _DETAIL_LINES]:
                if not x.strip():
                    break
                detail.append("  " + x.strip())
            return [f"{where}: {after[k].strip()}"] + detail
    return [x.strip() for x in body if x.strip()][:_DETAIL_LINES]


def failed(runs: list[Run]) -> bool:
    return any(r.failures or r.verdict.startswith("FAILED") for r in runs)


def describe(runs: list[Run], limit: int) -> list[str]:
    out, shown = [], 0
    for run in runs:
        totals = (f"{run.ran} tests, {run.secs:g} s" if run.ran is not None
                  else "totals not in the log")
        out.append(f"unittest run: {totals}, {run.verdict or 'no verdict line'}")
        for failure in run.failures:
            if shown >= limit:
                break
            shown += 1
            out.append(f"{failure.kind} {shorten(failure.test, 160)}")
            out += ["  " + shorten(x) for x in first_error(failure.body)]
    hidden = sum(len(r.failures) for r in runs) - shown
    if hidden > 0:
        out.append(f"... {hidden} more failed")
    return out
