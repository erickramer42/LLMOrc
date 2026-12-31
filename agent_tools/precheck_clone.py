"""The precheck in a run_in job's clone (ADR-0184): what needs the host left out and named, the changed Python compiled, the changed tests run."""

import re
import sys
from pathlib import Path
from typing import List, Tuple

from agent_tools import precheck, precheck_quick, where
from agent_tools.precheck import Result

HOST_KEYS = ("parity", *precheck_quick.SETTINGS.values())
HOST_ONLY = ("the pull request's title and body (the runner checks them on `llmorc-job ask ... text`)",
             "other open pull requests", "the blast radius note")
MISSING = re.compile(r"ModuleNotFoundError: No module named '(\w+)")
NOT_LOADED = "Failed to import test module"
NO_TESTS = 5


def trim(section: dict) -> Tuple[dict, List[str]]:
    """(the precheck section without the steps that need the host, the line's words for each thing left out)."""
    absent = list(HOST_ONLY)
    if "parity" in section:
        absent.append("the parity suites")
    if precheck_quick.on(section):
        absent.append("the quick push's suites")
    return {k: v for k, v in section.items() if k not in HOST_KEYS}, absent


def _compile(repo: str, head: str, files: List[str]) -> Result:
    """Each file as `head` holds it: the working tree may have changed or lost it since."""
    if not files:
        return Result("compile", "skipped", ["no changed Python files"])
    found = []
    for rel in files:
        blob = where._git(repo, ["cat-file", "blob", f"{head}:{rel}"])
        if blob.returncode != 0:
            found.append(f"{rel}: cannot read: {blob.stderr.decode('utf-8', 'replace').strip()[:precheck.LINE_CHARS]}")
            continue
        try:
            compile(blob.stdout, rel, "exec", dont_inherit=True)
        except (SyntaxError, ValueError) as exc:
            found.append(f"{rel}:{getattr(exc, 'lineno', None) or 1}: {getattr(exc, 'msg', exc)}")
    return Result("compile", "fail" if found else "pass", found[:precheck.FIRST_LINES])


def _absent_module(repo: str, out: str) -> str:
    """The module a test file could not be loaded for when the repository does not hold it, else empty."""
    found = MISSING.search(out) if NOT_LOADED in out else None
    if not found:
        return ""
    name = found.group(1)
    held = any(any(Path(repo).glob(p)) for p in (name, f"{name}.py", f"*/{name}", f"*/{name}.py"))
    return "" if held else name


def _tests(repo: str, files: List[str], run: precheck.Runner) -> Result:
    if not files:
        return Result("changed-tests", "skipped", ["no changed test_*.py files"])
    failed, unrun = [], []
    for rel in files:
        path = Path(rel)
        code, out = run([sys.executable, "-m", "unittest", "discover", "-s", path.parent.as_posix(), "-p", path.name],
                        repo, {"LLMORCH_PROJECTS_FILE": ""})
        module = _absent_module(repo, out) if code else ""
        if module:
            unrun.append(f"{rel}: not run, this clone's python3 has no module {module}; CI runs it")
        elif code == NO_TESTS:
            unrun.append(f"{rel}: not run, unittest found no test in it")
        elif code:
            named = [ln[:precheck.LINE_CHARS] for ln in out.splitlines() if ln.startswith(("ERROR:", "FAIL:", "AssertionError"))]
            failed += [f"{rel}: exit {code}", *named[:precheck.FIRST_LINES]]
    status = "fail" if failed else "warn" if unrun else "pass"
    return Result("changed-tests", status, failed + unrun)


def results(repo: str, spec: str, absent: List[str], run: precheck.Runner = precheck.run_process) -> List[Result]:
    """compile and changed-tests for the range's Python, then the one line naming what did not run here."""
    base, head, _ = precheck.resolve_range(run, repo, spec)
    python = [p for p in precheck.changed_files(run, repo, base, head) if p.endswith(".py") and not precheck.is_doc(p)]
    tests = [p for p in python if Path(p).name.startswith("test_")]
    return [_compile(repo, head, python), _tests(repo, tests, run),
            Result("clone", "note", [f"not run here, each needs the host: {', '.join(absent)}; CI runs the full suites"])]
