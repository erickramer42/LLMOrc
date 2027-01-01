"""A dispatch worktree's git lock: read, set with the dispatcher's reason, and dropped (dispatch_job re-exports each name)."""

import subprocess
from pathlib import Path
from typing import Callable, Optional

from tasks.dispatch_config import Config

LOCK_REASON = "dispatch: unfinished work"


def lock_reason(cfg: Config, tree: str, run: Callable = subprocess.run) -> Optional[str]:
    """The reason git lists with the worktree's lock, empty when it has none; None when the worktree is not locked."""
    out = run(["git", "-C", str(cfg.repo), "worktree", "list", "--porcelain"], capture_output=True, text=True,
              encoding="utf-8", check=False)
    here = False
    for line in (out.stdout or "").splitlines():
        if line.startswith("worktree "):
            here = Path(line[9:]).resolve() == Path(tree).resolve()
        elif here and line.split(" ")[0] == "locked":
            return line[7:].strip()
    return None


def locked(cfg: Config, tree: str, run: Callable = subprocess.run) -> bool:
    """Whether git lists the worktree as locked."""
    return lock_reason(cfg, tree, run) is not None


def keep_worktree(cfg: Config, tree: Path, run: Callable = subprocess.run) -> None:
    """The worktree locked so prune skips it while its uncommitted work waits for a person."""
    run(["git", "-C", str(cfg.repo), "worktree", "lock", "--reason", LOCK_REASON, str(tree)],
        capture_output=True, text=True, check=False)


def release_worktree(cfg: Config, tree: Path, run: Callable = subprocess.run) -> None:
    """The lock of a resumed worktree dropped once its round ended with a clean tree."""
    run(["git", "-C", str(cfg.repo), "worktree", "unlock", str(tree)], capture_output=True, text=True, check=False)
