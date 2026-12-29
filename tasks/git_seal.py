"""The host's checkouts and merges of a job's commits run under an empty hooks folder and the empty tree's attributes (ADR-0184)."""

import contextlib
import shutil
import subprocess
import tempfile
from pathlib import Path
from typing import Callable, Iterator, List, Sequence, Tuple

from tasks.dispatch_push_guard import EMPTY_TREE


class GitFailed(RuntimeError):
    """A git call `raising` ran ended with a code other than 0; the message names the subcommand and git's words."""


@contextlib.contextmanager
def options(on: bool = True) -> Iterator[Tuple[str, ...]]:
    """The git options of one sealed call, placed before its subcommand: core.hooksPath an empty folder made for the call
    and removed after it, and attr.tree the empty tree; none when `on` is false."""
    if not on:
        yield ()
        return
    empty = Path(tempfile.mkdtemp(prefix="llmorc-nohooks-"))
    try:
        yield ("-c", f"core.hooksPath={empty.as_posix()}", "-c", f"attr.tree={EMPTY_TREE}")
    finally:
        shutil.rmtree(empty, ignore_errors=True)


def command(args: Sequence[str]) -> List[str]:
    """The git arguments from the subcommand on, past the -c options before it, so a failed sealed call is named by its
    subcommand and not by -c."""
    at = 0
    while at < len(args) and args[at] == "-c":
        at += 2
    return list(args[at:])


def raising(run: Callable = subprocess.run) -> Callable[..., str]:
    """A `git(cwd, *args)` for add_worktree over a subprocess.run-like `run`: git's output, GitFailed on a code other than 0."""
    def git(cwd: Path, *args: str) -> str:
        out = run(["git", "-C", str(cwd), *args], capture_output=True, text=True, encoding="utf-8", check=False)
        if out.returncode != 0:
            raise GitFailed(f"git {' '.join(command(args)[:2])} failed: {(out.stderr or '').strip()[:300]}")
        return out.stdout or ""
    return git


def add_worktree(git: Callable[..., object], repo: Path, path: Path, start: str, *how: str, on: bool = True) -> None:
    """`git worktree add <how> <path> <start>` from `repo`, each call made through `git(cwd, *args)`, which raises on a
    failure. Sealed (`on`), the worktree is added with --no-checkout and checked out under options(); when that checkout
    fails the worktree is removed again (worktree remove --force from `repo`) and the failure raised, as git's own add does,
    so no worktree stays registered with the branch on it and nothing checked out."""
    if not on:
        git(repo, "worktree", "add", *how, str(path), start)
        return
    git(repo, "worktree", "add", "--no-checkout", *how, str(path), start)
    try:
        with options() as sealed:
            git(path, *sealed, "checkout", "--force", "--quiet", "HEAD")
    except BaseException:
        with contextlib.suppress(Exception):
            git(repo, "worktree", "remove", "--force", str(path))
        raise
