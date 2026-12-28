"""A git call that runs a worktree add or remove again in place when the repository config file is busy."""

import subprocess
import time
from pathlib import Path
from typing import Callable, Tuple

CONFIG_BUSY = ".git/config: Permission denied"
CONFIG_TRIES = 4
CONFIG_WAIT_S = 0.5
RETRIED = (("worktree", "add"), ("worktree", "remove"))


def again(args: Tuple[str, ...]) -> Tuple[str, ...]:
    """The arguments of a worktree add run a second time: a -b whose branch the first run made before it failed becomes -B."""
    return tuple("-B" if word == "-b" else word for word in args) if args[:2] == ("worktree", "add") else args


def call(cwd: Path, args: Tuple[str, ...], run: Callable = subprocess.run) -> subprocess.CompletedProcess:
    """One git call; a worktree add or remove that fails only because another git process holds the repository config file
    (Windows says Permission denied) is run again in place a few times, so jobs started at once do not collide. The last
    run's result comes back, whatever its code."""
    out = run(["git", "-C", str(cwd), *args], capture_output=True, text=True, encoding="utf-8", check=False)
    for attempt in range(1, CONFIG_TRIES):
        if out.returncode == 0 or tuple(args[:2]) not in RETRIED or CONFIG_BUSY not in (out.stderr or ""):
            break
        time.sleep(CONFIG_WAIT_S * attempt)
        args = again(args)
        out = run(["git", "-C", str(cwd), *args], capture_output=True, text=True, encoding="utf-8", check=False)
    return out
