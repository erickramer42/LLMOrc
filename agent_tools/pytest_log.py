"""pytest output reduced to what failed: each FAILURES or ERRORS block's
test (named by its node id from the short summary when there is one), the
failing line's location and its `E` lines, plus each run's totals line. A
summary line with no block (`--tb=no`) still counts as a failure. A CI log
can hold several runs, in log order. Pure: works on lines.
"""

import re
from dataclasses import dataclass, field

from agent_tools.logtext import shorten, source_location
from agent_tools.unittest_log import _RUNNER_ROOT, Failure

_COUNT = (r"\d+ (?:failed|passed|skipped|deselected|xfailed|xpassed|errors?|warnings?|rerun"
          r"|subtests (?:failed|passed|skipped))")
_TOTALS = re.compile(r"^=*\s*(?P<totals>(?:(?:" + _COUNT + r")(?:, )?)+|no tests ran)"
                     r" in (?P<secs>[\d.]+)s\b.*?=*\s*$")
_SECTION = re.compile(r"^=+ (?P<name>FAILURES|ERRORS) =+\s*$")
_RULE = re.compile(r"^=+ .* =+\s*$")
_HEAD = re.compile(r"^_{3,} (?P<name>.+?) _{3,}\s*$")
_CAPTURED = re.compile(r"^-{3,} .+ -{3,}\s*$")
_SUMMARY = re.compile(r"^(?P<kind>FAILED|ERROR) (?P<id>\S*(?:::|\.py)\S*)(?: - (?P<msg>.*))?$")
_PHASE = re.compile(r"^ERROR (?:at (?P<phase>setup|teardown) of |(?P<collect>collecting) )")
_LOCATION = re.compile(r"^(?P<file>.+?\.py):(?P<line>\d+): (?P<what>.+)$")
_DETAIL_LINES = 3


@dataclass
class Run:
    totals: str | None
    failed: bool
    failures: list[Failure] = field(default_factory=list)


def _section_blocks(lines: list[str], start: int, kind: str) -> tuple[list[Failure], int]:
    """The blocks of the FAILURES or ERRORS section starting at lines[start],
    and the index of the rule that ends it."""
    blocks: list[Failure] = []
    keep = False
    i = start
    while i < len(lines) and not _RULE.match(lines[i]):
        head = _HEAD.match(lines[i])
        if head:
            blocks.append(Failure(kind, head.group("name")))
            keep = True
        elif _CAPTURED.match(lines[i]):
            keep = False
        elif keep and blocks:
            blocks[-1].body.append(lines[i])
        i += 1
    return blocks, i


def _node_name(node_id: str) -> str:
    """tests/test_a.py::TestK::test_m[1] -> TestK.test_m[1], as a block head names it."""
    return node_id.split("::", 1)[1].replace("::", ".") if "::" in node_id else node_id


def _phase(head: str) -> tuple[str, str]:
    """('test_x', ' (at setup)') from 'ERROR at setup of test_x'; (head, '') for a failure."""
    m = _PHASE.match(head)
    if not m:
        return head, ""
    return head[m.end():], f" (at {m.group('phase')})" if m.group("phase") else " (collecting)"


def _named(blocks: list[Failure], summary: list[tuple[str, str, str]]) -> list[Failure]:
    """The blocks named by their node ids, then each summary line no block covers."""
    left = list(summary)
    for block in blocks:
        bare, suffix = _phase(block.test)
        for entry in left:
            kind, node_id, _ = entry
            same_kind = (kind == "FAILED") == (block.kind == "FAIL")
            if same_kind and bare in (node_id, _node_name(node_id)):
                block.test = node_id + suffix
                left.remove(entry)
                break
    return blocks + [Failure("FAIL" if kind == "FAILED" else "ERROR", node_id, [msg])
                     for kind, node_id, msg in left]


def parse(lines: list[str]) -> list[Run]:
    runs: list[Run] = []
    blocks: list[Failure] = []
    summary: list[tuple[str, str, str]] = []
    i = 0
    while i < len(lines):
        section = _SECTION.match(lines[i])
        if section:
            found, i = _section_blocks(lines, i + 1, "FAIL" if section.group("name") == "FAILURES"
                                       else "ERROR")
            blocks += found
            continue
        line = _SUMMARY.match(lines[i])
        if line:
            summary.append((line.group("kind"), line.group("id"), line.group("msg") or ""))
        totals = _TOTALS.match(lines[i])
        if totals:
            text = f"{totals.group('totals')} in {totals.group('secs')}s"
            failures = _named(blocks, summary)
            bad = bool(failures) or bool(re.search(r"\d+ (?:failed|errors?|subtests failed)\b", text))
            runs.append(Run(text, bad, failures))
            blocks, summary = [], []
        i += 1
    if blocks or summary:
        runs.append(Run(None, True, _named(blocks, summary)))
    return runs


def first_error(body: list[str]) -> list[str]:
    """The block's last location with its first `E` line, then up to a few
    more `E` lines; else the block's first lines."""
    where = what = None
    for line in body:
        m = _LOCATION.match(line.strip())
        if m:
            where = source_location(_RUNNER_ROOT.sub("", m.group("file")), m.group("line"))
            what = m.group("what")
    errors = [x[1:].strip() for x in body if x.startswith("E ") and x[1:].strip()]
    if where:
        return ([f"{where}: {errors[0] if errors else what}"]
                + ["  " + x for x in errors[1:1 + _DETAIL_LINES]])
    if errors:
        return errors[:1 + _DETAIL_LINES]
    return [x.strip() for x in body if x.strip()][:_DETAIL_LINES]


def failed(runs: list[Run]) -> bool:
    return any(r.failed for r in runs)


def describe(runs: list[Run], limit: int) -> list[str]:
    out, shown = [], 0
    for run in runs:
        out.append(f"pytest run: {run.totals or 'totals not in the log'}")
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
