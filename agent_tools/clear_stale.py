"""A worktree's own build-win32 link removed as a link and its stale index.lock removed when no git process holds it."""

import os
import re
import subprocess
import sys
import time
from pathlib import Path
from typing import Callable, List, Optional, Tuple

from agent_tools import reap_table

LINK_NAME = re.compile(r"build[\w.-]*")
YOUNG_LOCK_S = 60
GIT_SECONDS = 20
JOB_ENV = "LLMORCH_JOB_DENY_FILE"
GIT_PLACE = re.compile(r"""(?:^|\s)(?:-C|--git-dir|--work-tree)(?:=|\s+)("[^"]*"|'[^']*'|\S+)""")
ABSOLUTE = re.compile(r"(?:[A-Za-z]:)?[\\/]")


def _git(repo: str, *args: str, run=subprocess.run) -> Optional[str]:
    try:
        done = run(["git", "-C", repo, *args], capture_output=True, text=True, timeout=GIT_SECONDS)
    except (OSError, subprocess.SubprocessError):
        return None
    return done.stdout.strip() or None if done.returncode == 0 else None


def is_link(path: str) -> bool:
    """Whether the path is a symbolic link or a Windows junction, which a removal takes without touching what it points at."""
    return os.path.islink(path) or getattr(os.path, "isjunction", lambda p: False)(path)


def clear_link(top: str, name: str) -> Tuple[str, bool]:
    """(what was done, whether it is done or there was nothing to do): the link <worktree>/<name> removed as a link; a real
    folder or file of that name is never removed, and neither is a name that climbs out of the worktree."""
    if not LINK_NAME.fullmatch(name):
        return f"{name}: a link name starts with build and holds no path", False
    path = os.path.join(top, name)
    if not os.path.lexists(path):
        return f"{name}: no link here", True
    if not is_link(path):
        return f"{name}: a real folder or file, not a link: left as it is", False
    try:
        os.unlink(path)
    except OSError:
        try:
            os.rmdir(path)
        except OSError as exc:
            return f"{name}: the link could not be removed ({exc.strerror})", False
    return f"{name}: link removed (what it pointed at is untouched)", True


def git_procs(read: Callable = reap_table.read_table) -> Optional[list]:
    """The git processes now running, as the process table lists them; None when the table cannot be read."""
    try:
        procs = reap_table.parse(read())
    except (reap_table.ReapError, OSError, subprocess.SubprocessError):
        return None
    return [p for p in procs if re.fullmatch(r"(?i)git(?:\.exe)?", p.name or "") and p.pid != os.getpid()]


def _norm(text: str) -> str:
    return text.replace("\\", "/").rstrip("/").lower()


def _elsewhere(command: str, names: Tuple[str, ...]) -> bool:
    """Whether a git command line names another repository: each -C, --git-dir and --work-tree it gives is an absolute path
    outside this worktree and its git directory, and it gives one. A git run from the worktree itself (a bare `git commit`,
    or a hook's git under it) names no path, and a relative path may be this worktree, so neither is elsewhere."""
    paths = [p.strip("\"'") for p in GIT_PLACE.findall(command)]
    return bool(paths) and all(ABSOLUTE.match(p) and not any(n and _norm(p).startswith(n) for n in names) for p in paths)


def held(procs: Optional[list], top: str, gitdir: str, age: float) -> Optional[str]:
    """Why the lock may be held, or None when no git process can hold it: a git process whose command line names the worktree
    or its git directory, any git process whose command line cannot be read, any git process that names no other repository
    (one run from the worktree names nothing, and a slow commit hook holds the lock for minutes), or, while the lock is under
    YOUNG_LOCK_S old, any git process at all; an unreadable process table holds it too."""
    if procs is None:
        return "the process table cannot be read, so no git process can be ruled out"
    names = (_norm(top), _norm(gitdir))
    for proc in procs:
        if proc.command is None:
            return f"git process {proc.pid} has an unreadable command line"
        if any(n and n in _norm(proc.command) for n in names):
            return f"git process {proc.pid} names this worktree: {proc.command[:120]}"
        if not _elsewhere(proc.command, names):
            return f"git process {proc.pid} names no other repository, so it may run in this worktree: {proc.command[:120]}"
    if procs and age < YOUNG_LOCK_S:
        return f"the lock is {age:.0f} s old and git process {procs[0].pid} is running"
    return None


def clear_lock(top: str, gitdir: str, procs: Optional[list], now: Optional[float] = None) -> Tuple[str, bool]:
    """(what was done, whether it is done or there was nothing to do): <git directory>/index.lock removed when no git process
    holds it; a lock of another worktree's git directory is not this function's to name."""
    lock = Path(gitdir) / "index.lock"
    if not lock.is_file():
        return "index.lock: none here", True
    age = (now or time.time()) - lock.stat().st_mtime
    why = held(procs, top, gitdir, age)
    if why:
        return f"index.lock: left in place: {why}", False
    try:
        lock.unlink()
    except OSError as exc:
        return f"index.lock: could not be removed ({exc.strerror})", False
    return f"index.lock: stale lock removed ({age:.0f} s old, no git process holds it)", True


def _real(path: str) -> str:
    return os.path.normcase(os.path.realpath(path))


def run(repo: str, name: str, run_git=subprocess.run, read: Callable = reap_table.read_table, out=None) -> int:
    """0 when each step is done or had nothing to do, 1 when one was refused, 2 when the folder is no worktree or, inside a
    dispatcher job (JOB_ENV set), not the job's own worktree, the one the job runs in: a job never clears another job's
    tree or the main checkout."""
    out = out or sys.stdout
    top = _git(repo, "rev-parse", "--show-toplevel", run=run_git)
    gitdir = _git(repo, "rev-parse", "--absolute-git-dir", run=run_git)
    if top is None or gitdir is None:
        print(f"clear-stale: {repo} is no git worktree", file=sys.stderr)
        return 2
    if os.environ.get(JOB_ENV):
        own = _git(os.getcwd(), "rev-parse", "--show-toplevel", run=run_git)
        if own is None or _real(own) != _real(top):
            print(f"clear-stale: a dispatcher job clears only its own worktree ({own or 'none found here'}), not {top}",
                  file=sys.stderr)
            return 2
    lines: List[Tuple[str, bool]] = [clear_link(top, name)]
    lock = Path(gitdir) / "index.lock"
    lines.append(clear_lock(top, gitdir, git_procs(read) if lock.is_file() else [], None))
    for text, _ in lines:
        print(text, file=out)
    return 0 if all(ok for _, ok in lines) else 1


def main(args) -> int:
    return run(args.repo, args.link)
