"""The build tree of a job's fresh worktree made ready before the client starts, by the project's own command run in the build slot (ADR-0143)."""

import contextlib
import subprocess
from pathlib import Path
from typing import Callable, ContextManager, Optional

from agent_tools import build_lock, turn
from tasks import dispatch_docs
from tasks.dispatch_config import Config
from tasks.dispatch_env import main_root, process_env
from tasks.dispatch_job import JobError

TAIL_CHARS = 600


def present(cfg: Config, tree: Path) -> bool:
    """Whether the tree already holds one of the paths dispatch.prepare names as its build tree, which is then reused."""
    return bool(cfg.prepare) and any((tree / part).exists() for part in cfg.prepare.skip_if)


def argv(cfg: Config, tree: Path, run: Callable = subprocess.run) -> list:
    """The prepare command with {tree} and {main} filled."""
    places = {"{tree}": tree.as_posix(), "{main}": main_root(cfg.repo, run).as_posix()}
    out = []
    for word in cfg.prepare.command:
        for key, value in places.items():
            word = word.replace(key, value)
        out.append(word)
    return out


def _slot(proj, tree: Path, rec: dict) -> ContextManager:
    lock = turn.project_build_lock(proj, str(tree), branch=rec["branch"]) if proj else None
    return contextlib.nullcontext() if lock is None else lock.held(False, f"dispatch prepare {rec['item']}", build_lock.say_stderr)


def prepare(cfg: Config, proj, rec: dict, tree: Path, run: Callable = subprocess.run) -> Optional[str]:
    """Runs dispatch.prepare in the worktree, inside the project's build slot, unless the tree already holds a named build path;
    the line to say, or None when nothing is configured, the tree is reused or the job is a docs job (it builds nothing). A command that fails, times out or cannot start
    is a JobError carrying the end of its output, so no client starts on an unbuilt tree."""
    if cfg.prepare is None or present(cfg, tree) or dispatch_docs.active(cfg, rec):
        return None
    words = argv(cfg, tree, run)
    with _slot(proj, tree, rec):
        try:
            done = run(words, cwd=str(tree), capture_output=True, text=True, encoding="utf-8", errors="replace",
                       timeout=cfg.prepare.timeout_min * 60, env=process_env(cfg))
        except subprocess.TimeoutExpired:
            raise JobError(f"dispatch.prepare ({words[0]}) ran over {cfg.prepare.timeout_min} min in {tree}: raise timeout_min or fix the command") from None
        except (OSError, subprocess.SubprocessError) as exc:
            raise JobError(f"dispatch.prepare could not start {words[0]}: {exc}") from None
    if done.returncode != 0:
        tail = " ".join(((done.stdout or "") + (done.stderr or "")).split())[-TAIL_CHARS:]
        raise JobError(f"dispatch.prepare ({words[0]}) exited {done.returncode} in {tree}: {tail}")
    return f"prepared the build tree in {tree}"
