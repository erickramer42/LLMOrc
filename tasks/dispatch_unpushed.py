"""A worktree holds work its branch lacks: changed paths, or a WIP stop commit at HEAD, which no round arms its pull request over."""

import subprocess
from pathlib import Path
from typing import Callable, Tuple

BODY_FILE = ".dispatch-body.md"
SUBJECT_PREFIX = "wip("


def _git(tree: Path, run: Callable, *args: str):
    return run(["git", "-C", str(tree), *args], capture_output=True, text=True, encoding="utf-8", check=False)


def changed(tree: Path, run: Callable = subprocess.run, sealed: Tuple[str, ...] = ()) -> bool:
    """Whether the worktree has a changed or untracked path other than the runner's own body file, skipped only as an untracked
    file (a tracked or staged body file is work); a status git cannot read counts as one, so the work is kept. `sealed` is
    git_seal.options() for a tree that holds a job's commits and may hold no guard: the status's index refresh runs a
    post-index-change hook, which a core.hooksPath naming a folder of the tree would take from the job (ADR-0184)."""
    out = _git(tree, run, *sealed, "status", "--porcelain", "--untracked-files=all")
    return out.returncode != 0 or any(ln.strip() and ln.rstrip() != f"?? {BODY_FILE}" for ln in (out.stdout or "").splitlines())


def held(tree: Path, run: Callable = subprocess.run) -> bool:
    """Whether the worktree's HEAD is a WIP stop commit, pushed or not; false when git cannot say it is one."""
    out = _git(tree, run, "log", "-1", "--format=%s")
    return out.returncode == 0 and (out.stdout or "").startswith(SUBJECT_PREFIX)


def dirty(tree: Path, run: Callable = subprocess.run, sealed: Tuple[str, ...] = ()) -> bool:
    """Whether the worktree holds work its branch lacks: `changed` paths (read `sealed`, see there), or a WIP stop commit at
    HEAD."""
    return changed(tree, run, sealed) or held(tree, run)
