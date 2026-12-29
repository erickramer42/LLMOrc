"""A worktree holds work its branch lacks: changed paths, or a WIP stop commit at HEAD, which no round arms its pull request over."""

import contextlib
import re
import subprocess
from pathlib import Path
from typing import Callable, List, Tuple

BODY_FILE = ".dispatch-body.md"
SUBJECT_PREFIX = "wip("
SCRATCH = re.compile(r"\.dispatch-[^/\\\"]+")


def _git(tree: Path, run: Callable, *args: str):
    return run(["git", "-C", str(tree), *args], capture_output=True, text=True, encoding="utf-8", check=False)


def scratch(line: str) -> bool:
    """Whether a `git status --porcelain` line is an untracked `.dispatch-*` file at the worktree's root: the runner's body file
    or a scratch file a job wrote there (a commit message file); a tracked, staged or nested one is work."""
    return line.startswith("?? ") and SCRATCH.fullmatch(line[3:].rstrip()) is not None


def clear(tree: Path, run: Callable = subprocess.run) -> List[str]:
    """The untracked, not ignored `.dispatch-*` files at the worktree's root removed, but the runner's body file, which the
    ends read after the round; the names removed. A file that cannot be removed stays (`changed` skips it all the same)."""
    out = _git(tree, run, "-c", "core.quotepath=off", "ls-files", "--others", "--exclude-standard", "--", ".dispatch-*")
    if out.returncode != 0:
        return []
    gone = []
    for name in (out.stdout or "").splitlines():
        path = tree / name
        if name != BODY_FILE and scratch(f"?? {name}") and (path.is_symlink() or path.is_file()):
            with contextlib.suppress(OSError):
                path.unlink()
                gone.append(name)
    return gone


def changed(tree: Path, run: Callable = subprocess.run, sealed: Tuple[str, ...] = ()) -> bool:
    """Whether the worktree has a changed or untracked path other than an untracked `.dispatch-*` file at its root (`scratch`:
    the runner's body file, a job's commit message file; a tracked or staged one is work); a status git cannot read counts
    as one, so the work is kept. `sealed` is
    git_seal.options() for a tree that holds a job's commits and may hold no guard: the status's index refresh runs a
    post-index-change hook, which a core.hooksPath naming a folder of the tree would take from the job (ADR-0184)."""
    out = _git(tree, run, *sealed, "status", "--porcelain", "--untracked-files=all")
    return out.returncode != 0 or any(ln.strip() and not scratch(ln) for ln in (out.stdout or "").splitlines())


def held(tree: Path, run: Callable = subprocess.run) -> bool:
    """Whether the worktree's HEAD is a WIP stop commit, pushed or not; false when git cannot say it is one."""
    out = _git(tree, run, "log", "-1", "--format=%s")
    return out.returncode == 0 and (out.stdout or "").startswith(SUBJECT_PREFIX)


def dirty(tree: Path, run: Callable = subprocess.run, sealed: Tuple[str, ...] = ()) -> bool:
    """Whether the worktree holds work its branch lacks: `changed` paths (read `sealed`, see there), or a WIP stop commit at
    HEAD."""
    return changed(tree, run, sealed) or held(tree, run)
