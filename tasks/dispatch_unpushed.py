"""A worktree holds work its branch lacks: changed paths, or the WIP stop commit a budget-stopped job left until origin holds it."""

import subprocess
from pathlib import Path
from typing import Callable

BODY_FILE = ".dispatch-body.md"
SUBJECT_PREFIX = "wip("


def _git(tree: Path, run: Callable, *args: str):
    return run(["git", "-C", str(tree), *args], capture_output=True, text=True, encoding="utf-8", check=False)


def changed(tree: Path, run: Callable = subprocess.run) -> bool:
    """Whether the worktree has a changed or untracked path other than the runner's own body file, skipped only as an untracked
    file (a tracked or staged body file is work); a status git cannot read counts as one, so the work is kept."""
    out = _git(tree, run, "status", "--porcelain", "--untracked-files=all")
    return out.returncode != 0 or any(ln.strip() and ln.rstrip() != f"?? {BODY_FILE}" for ln in (out.stdout or "").splitlines())


def held(tree: Path, run: Callable = subprocess.run) -> bool:
    """Whether the worktree's HEAD is a WIP stop commit no origin branch holds yet; false when git cannot say it is one."""
    out = _git(tree, run, "log", "-1", "--format=%s")
    if out.returncode != 0 or not (out.stdout or "").startswith(SUBJECT_PREFIX):
        return False
    on = _git(tree, run, "branch", "-r", "--contains", "HEAD", "--list", "origin/*")
    return on.returncode != 0 or not (on.stdout or "").strip()


def dirty(tree: Path, run: Callable = subprocess.run) -> bool:
    """Whether the worktree holds work its branch lacks: `changed` paths, or a WIP stop commit origin does not hold yet."""
    return changed(tree, run) or held(tree, run)
