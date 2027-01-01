"""A hosted reader's own test of a suspected defect, run at the head through ADR-0105's runner and kept beside its finding; a failure on an assertion supports it, nothing clears it."""

import re
import time
from pathlib import PurePosixPath
from typing import Callable, List, Optional

from tasks import repro_runner
from tasks.projects import Project

VERSION = "rt1"
MAX_TESTS = 3
MAX_TEXT = 20_000
MAX_PATH = 200
MAX_COMMAND = 1_000
LOG_CHARS = 2_000
SUPPORTS, BROKEN, UNREAD = "supports", "broken", "unread"
ASSERTED = re.compile(r"^FAIL: |^AssertionError\b|\[  FAILED  \]|^FAILED \S+ - (AssertionError\b|assert )", re.M)
BROKE = re.compile(r"^ERROR:? |^E?\s*(SyntaxError|IndentationError|ImportError|ModuleNotFoundError)\b|^Ran 0 tests|"
                   r"No tests were found|no tests ran in ", re.M)


def normalize(value) -> Optional[dict]:
    """A finding's repro as {path, text, command}: a new file's path inside the tree, its whole text and one command; None
    for any other shape, which drops the test and never the finding."""
    if not isinstance(value, dict):
        return None
    path, text, command = value.get("path"), value.get("text"), value.get("command")
    if not (isinstance(path, str) and isinstance(text, str) and text.strip() and len(text) <= MAX_TEXT and "\x00" not in text
            and isinstance(command, str) and command.strip() and len(command) <= MAX_COMMAND
            and not any(c in command for c in "\r\n\x00")):
        return None
    rel = path.strip()
    parts = PurePosixPath(rel).parts
    if (not rel or len(rel) > MAX_PATH or any(c in rel for c in "\\:\x00") or rel.startswith("/") or ".." in parts
            or ".git" in parts):
        return None
    return {"path": rel, "text": text, "command": command.strip()}


def tests(raw: list, well_formed: Callable[[object], Optional[dict]], most_findings: int) -> List[dict]:
    """Each kept finding's test as {finding, path, text, command}, finding being its number among the findings the read
    keeps (the first `most_findings` well-formed ones), at most MAX_TESTS."""
    out, n = [], 0
    for item in raw if isinstance(raw, list) else []:
        if well_formed(item) is None:
            continue
        n += 1
        if n > most_findings:
            break
        test = normalize(item.get("repro"))
        if test:
            out.append({"finding": n, **test})
    return out[:MAX_TESTS]


def reading(result: dict) -> str:
    """What a run says of its finding: supports only for a nonzero exit whose log shows a failed assertion and no error
    (a test that could not import, did not parse or ran nothing is broken); passes, error, timeout and refused as the
    runner's status; unread for a nonzero exit the log does not explain."""
    status, log = result.get("status"), str(result.get("log_tail") or "")
    if status != repro_runner.FAILS:
        return str(status)
    if BROKE.search(log):
        return BROKEN
    return SUPPORTS if ASSERTED.search(log) else UNREAD


def run(proj: Optional[Project], head: str, items: List[dict], runner: Optional[Callable] = None,
        clock: Callable[[], float] = time.monotonic) -> List[dict]:
    """One row per test, in order: each file written as a new file into a fresh worktree at the head and its command run
    there under the project's repro rule (allowlist, timeout, no network, no GPU), at most the rule's per_head, none started
    past its pass_s; a project with no rule refuses each. Never raises."""
    rule = proj.repro if proj is not None else None
    started, out = clock(), []
    for item in items[:MAX_TESTS if rule is None else min(MAX_TESTS, rule.per_head)]:
        if rule is None:
            got = {"status": repro_runner.REFUSED, "reason": "the project has no repro rule"}
        elif clock() - started >= rule.pass_s:
            got = {"status": repro_runner.REFUSED, "reason": f"past the rule's {rule.pass_s} seconds for one head"}
        else:
            got = (runner or repro_runner.run)(proj, rule, head, item["command"], files={item["path"]: item["text"]},
                                               fresh=True, clock=clock)
        said = reading(got)
        out.append({**item, "status": got.get("status"), "exit": got.get("exit"), "reading": said,
                    "supports": said == SUPPORTS, "log_tail": str(got.get("log_tail") or "")[-LOG_CHARS:],
                    "wall_s": got.get("wall_s", 0.0), **{k: got[k] for k in ("reason", "network") if got.get(k)}})
    return out
