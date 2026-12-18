"""The checks a repository without a CI workflow runs in its place: lanes.json precheck.checks, and unslop on the range."""

import sys
from typing import Callable, List, Optional

from agent_tools import unslop

CHANGED = "{changed_py}"
NO_TESTS = 5
NO_TESTS_FIX = "pytest collected no tests (exit 5), which is a failure, not a pass: add a pytest test, or list each test script as its own check, python <file>"


def problem(checks) -> str:
    """Why precheck.checks cannot be used, or an empty string."""
    if not isinstance(checks, list) or not checks:
        return "checks is a list of {name, argv} objects"
    names = []
    for item in checks:
        ok = (isinstance(item, dict) and set(item) == {"name", "argv"} and isinstance(item["name"], str)
              and item["name"].strip() and isinstance(item["argv"], list) and bool(item["argv"])
              and all(isinstance(a, str) and a for a in item["argv"]))
        if not ok:
            return "each check is {name, argv}: a non-empty name and a non-empty list of non-empty strings"
        names.append(item["name"])
    return "" if len(set(names)) == len(names) else "check names are unique"


def run_checks(repo: str, checks: List[dict], run: Callable, make: Callable, changed: List[str]) -> list:
    """One result per check: its argv exits 0 (python is this interpreter) or fails with its first lines; the word
    {changed_py} stands for the range's changed Python files, and a check with none changed is skipped."""
    out = []
    python = sorted(p for p in changed if p.endswith(".py"))
    for item in checks:
        if CHANGED in item["argv"] and not python:
            out.append(make(item["name"], "skipped", ["no changed Python files"]))
            continue
        argv = [sys.executable if word in ("python", "python3") else word
                for word in sum(([*python] if word == CHANGED else [word] for word in item["argv"]), [])]
        code, text = run(argv, repo, None)
        lines = [] if code == 0 else _lines(text, argv, code)
        if code == NO_TESTS and "pytest" in item["argv"]:
            lines = [NO_TESTS_FIX] + lines
        out.append(make(item["name"], "pass" if code == 0 else "fail", lines))
    return out


def _lines(text: str, argv: List[str], code: int) -> List[str]:
    lines = [ln.rstrip()[:160] for ln in text.splitlines() if ln.strip()]
    head = lines[:6] + ([f"... {len(lines) - 6} more lines"] if len(lines) > 6 else [])
    return head or [f"{argv[0]} exited {code} with no output"]


def unslop_check(repo: str, base: str, head: str, make: Callable) -> Optional[object]:
    """A warning listing the generated-text tells the range adds; None when it adds none or the range cannot be read."""
    try:
        answer = unslop.find(repo, f"{base}..{head}")
    except unslop.UnslopError as exc:
        return make("unslop", "note", [f"not read: {exc}"])
    if not answer.hits:
        return None
    heads, body = unslop.describe(answer)
    return make("unslop", "warn", heads + body[:12] + ([f"... {len(body) - 12} more lines"] if len(body) > 12 else []))
