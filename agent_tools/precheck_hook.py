"""The git pre-push hook that runs precheck on the pushed range, and its install."""

import re
import stat
import sys
from pathlib import Path
from typing import Callable, List, NamedTuple, Optional, Tuple

from . import precheck

MARKER = ": agent_tools precheck pre-push hook"
ZERO = "0" * 40
NAME = re.compile(r"^[A-Za-z0-9_.-]+$")
DEFAULT_BASE = "origin/main"


class Install(NamedTuple):
    path: Path
    text: str
    written: bool
    note: str


def hook_text(project: str) -> str:
    if not NAME.match(project):
        raise precheck.PrecheckError(f"project name {project!r} cannot go in a hook: use letters, digits, _ . -")
    return "\n".join([
        "#!/bin/sh", MARKER,
        'if [ -z "$LLMORC_DIR" ]; then',
        '    echo "precheck: set LLMORC_DIR to the llmOrchestrator checkout; this push was not checked" >&2',
        "    exit 0",
        "fi",
        'PY=$(command -v python3 || command -v python)',
        f'PYTHONPATH="$LLMORC_DIR" exec "$PY" -m agent_tools precheck --pre-push --project {project}',
        ""])


def hook_path(run: precheck.Runner, repo: str) -> Path:
    code, out = run(["git", "--no-optional-locks", "-C", repo, "rev-parse", "--git-path", "hooks/pre-push"], repo, None)
    if code != 0:
        raise precheck.PrecheckError(f"{repo} is not a git repository: pass the project's checkout with --repo")
    path = Path(out.strip())
    return path if path.is_absolute() else Path(repo) / path


def install(repo: str, project: str, apply: bool, run: precheck.Runner = precheck.run_process) -> Install:
    text = hook_text(project)
    path = hook_path(run, repo)
    held = path.read_text(encoding="utf-8", errors="replace") if path.is_file() else ""
    if held and MARKER not in held:
        raise precheck.PrecheckError(f"{path} is a pre-push hook this tool did not write: move it aside or fold "
                                     "its lines into a hook that calls precheck, then install again")
    if held == text:
        return Install(path, text, False, f"already installed at {path}")
    if not apply:
        return Install(path, text, False, f"dry run: nothing written; pass --apply to write {path}")
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8", newline="\n")
    path.chmod(path.stat().st_mode | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH)
    return Install(path, text, True, f"wrote {path}")


def pushed_ranges(lines: List[str], head: str) -> Tuple[List[str], List[str]]:
    """(ranges to check, notes) from pre-push's stdin: only the checked-out head can be read, a new branch reads from origin/main."""
    ranges: List[str] = []
    notes: List[str] = []
    for line in lines:
        parts = line.split()
        if len(parts) != 4:
            continue
        ref, local, _, remote = parts
        if local == ZERO:
            continue
        if local != head:
            notes.append(f"{ref} is not the checkout's HEAD: its range was not checked")
            continue
        ranges.append(f"{DEFAULT_BASE if remote == ZERO else remote}..{local}")
    return ranges, notes


def pre_push(repo: str, lines: List[str], compile_db: str = "", run: precheck.Runner = precheck.run_process,
             env: Optional[dict] = None, check: Callable = precheck.check) -> Tuple[int, List[str]]:
    """(exit status, output): the cheap checks block, clang-tidy that cannot run is skipped."""
    code, out = run(["git", "--no-optional-locks", "-C", repo, "rev-parse", "--verify", "HEAD^{commit}"], repo, None)
    if code != 0:
        raise precheck.PrecheckError(f"cannot read HEAD in {repo}: {out.strip()[:120]}")
    ranges, notes = pushed_ranges(lines, out.strip())
    output, status = list(notes), 0
    for spec in ranges:
        try:
            results = check(repo, spec, run, env, compile_db=compile_db, soft=True)
        except precheck.PrecheckError:
            results = check(repo, f"{DEFAULT_BASE}..{spec.split('..')[1]}", run, env, compile_db=compile_db, soft=True)
        output += precheck.describe(results)
        status = 1 if precheck.failed(results) else status
    if status:
        output.append("push refused: fix the failed checks above (git push --no-verify skips this hook)")
    return status, output


def main_stdin() -> List[str]:
    return sys.stdin.read().splitlines()
