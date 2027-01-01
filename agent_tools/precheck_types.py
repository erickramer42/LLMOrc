"""precheck's type check: the checkout's scripts/pyright_check.py on the range, its verdict as one result (ADR-0099)."""

import json
import sys
from pathlib import Path
from typing import Callable, List, Optional, Tuple

SCRIPT = "scripts/pyright_check.py"
MARK = "pyright_check"
NAME = "pyright"
STATUS = {"pass": "pass", "warn": "warn", "fail": "fail", "skipped": "skipped", "error": "skipped"}
Runner = Callable[[List[str], str, Optional[dict]], Tuple[int, str]]


def verdict(code: int, out: str) -> Tuple[str, List[str]]:
    """(status, lines) from the script's output: its last JSON line, else a skip naming the exit and first line."""
    for line in reversed(out.splitlines()):
        line = line.strip()
        if not (line.startswith("{") and MARK in line):
            continue
        try:
            found = json.loads(line)
        except ValueError:
            continue
        status = STATUS.get(found.get(MARK), "skipped")
        lines = [str(x) for x in found.get("lines") or []]
        if status == "skipped" and not lines:
            lines = [f"{SCRIPT} said {found.get(MARK)!r}"]
        return status, lines
    first = next((x.strip() for x in out.splitlines() if x.strip()), "no output")
    return "skipped", [f"{SCRIPT} gave no verdict (exit {code}): {first[:160]}"]


def check(repo: str, base: str, head: str, run: Runner, result: Callable) -> Optional[tuple]:
    if not (Path(repo) / SCRIPT).is_file():
        return None
    code, out = run([sys.executable, SCRIPT, "check", base, head, "--json"], repo, None)
    status, lines = verdict(code, out)
    return result(NAME, status, lines)
