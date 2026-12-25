"""A push that timed out or failed read back from the remote: git can take the ref and still not return in time (ADR-0143, Push guard)."""

import subprocess
from pathlib import Path
from typing import Callable

LS_S = 30.0


def holds(tree: Path, branch: str, head: str, run: Callable = subprocess.run) -> bool:
    """Whether origin's branch is at the head, read with one bounded ls-remote; False when the read fails or times out."""
    try:
        out = run(["git", "-C", str(tree), "ls-remote", "origin", f"refs/heads/{branch}"], capture_output=True, text=True,
                  encoding="utf-8", check=False, timeout=LS_S)
    except (OSError, subprocess.TimeoutExpired):
        return False
    return out.returncode == 0 and (out.stdout or "").split()[:1] == [head]


def head_of(tree: Path, run: Callable = subprocess.run) -> str:
    """The worktree's HEAD sha, empty when git cannot say."""
    out = run(["git", "-C", str(tree), "rev-parse", "HEAD"], capture_output=True, text=True, encoding="utf-8", check=False)
    return (out.stdout or "").strip() if out.returncode == 0 else ""
