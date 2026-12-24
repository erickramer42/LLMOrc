"""The build tree of a job's fresh worktree made ready before the client starts, by the project's own command run in the build slot (ADR-0143)."""

import contextlib
import hashlib
import json
import os
import shutil
import subprocess
from pathlib import Path
from typing import Callable, ContextManager, Optional

from agent_tools import build_lock, turn
from tasks import dispatch_docs, dispatch_state
from tasks.dispatch_config import Config
from tasks.dispatch_env import main_root
from tasks.dispatch_job import JobError

TAIL_CHARS = 600
PROOF = "prepare-proof.json"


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
    return _run(cfg, proj, rec, tree, run)


def _run(cfg: Config, proj, rec: dict, tree: Path, run: Callable) -> str:
    words = argv(cfg, tree, run)
    with _slot(proj, tree, rec):
        try:
            done = run(words, cwd=str(tree), capture_output=True, text=True, encoding="utf-8", errors="replace",
                       timeout=cfg.prepare.timeout_min * 60)
        except subprocess.TimeoutExpired:
            raise JobError(f"dispatch.prepare ({words[0]}) ran over {cfg.prepare.timeout_min} min in {tree}: raise timeout_min or fix the command") from None
        except (OSError, subprocess.SubprocessError) as exc:
            raise JobError(f"dispatch.prepare could not start {words[0]}: {exc}") from None
    if done.returncode != 0:
        tail = " ".join(((done.stdout or "") + (done.stderr or "")).split())[-TAIL_CHARS:]
        raise JobError(f"dispatch.prepare ({words[0]}) exited {done.returncode} in {tree}: {tail}")
    return f"prepared the build tree in {tree}"


def fingerprint(cfg: Config) -> str:
    """A short hash of the dispatch.prepare block: a change to it is a config change the self-test runs again for."""
    return hashlib.sha256(json.dumps(list(cfg.prepare), sort_keys=True).encode("utf-8")).hexdigest()[:16]


def proof_path(cfg: Config) -> Path:
    return cfg.state_dir / PROOF


def _proof(cfg: Config) -> dict:
    try:
        proof = json.loads(proof_path(cfg).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return proof if isinstance(proof, dict) else {}


def _hold(cfg: Config, error: str) -> str:
    return (f"dispatch.prepare failed its self-test on a fresh worktree of {cfg.trunk}: {error}; change the dispatch.prepare block "
            f"to run it again, or delete {proof_path(cfg)} to retry the same block")


def barred(cfg: Config) -> Optional[str]:
    """Why fills start nothing: the recorded self-test of this dispatch.prepare block failed; None when it passed, is not yet run or nothing is configured."""
    if cfg.prepare is None:
        return None
    proof = _proof(cfg)
    if proof.get("fingerprint") != fingerprint(cfg) or proof.get("ok"):
        return None
    return _hold(cfg, str(proof.get("error") or "no error was recorded"))


def _record(cfg: Config, ok: bool, error: str = "") -> None:
    target = proof_path(cfg)
    target.parent.mkdir(parents=True, exist_ok=True)
    tmp = target.with_suffix(f".{os.getpid()}.tmp")
    tmp.write_text(json.dumps({"fingerprint": fingerprint(cfg), "ok": ok, "error": error, "at": dispatch_state.stamp()}, indent=1, sort_keys=True),
                   encoding="utf-8")
    os.replace(tmp, target)


def prove(cfg: Config, proj, run: Callable = subprocess.run) -> Optional[str]:
    """Runs dispatch.prepare once on a fresh detached worktree of the trunk's remote head when this block has no recorded self-test, so a
    command that cannot work (a wrong program, a missing script) is found before a job needs it; the worktree is removed after. The
    outcome is kept against the block's fingerprint. Returns the hold text when the block fails (or did before), else None; a
    worktree that cannot be made is no verdict, so nothing is recorded and the next fill tries again."""
    if cfg.prepare is None:
        return None
    if _proof(cfg).get("fingerprint") == fingerprint(cfg):
        return barred(cfg)
    tree = cfg.worktree_root / f"{cfg.lane_name}-prepare-check"
    _drop(cfg, tree, run)
    cfg.worktree_root.mkdir(parents=True, exist_ok=True)
    made = run(["git", "-C", str(cfg.repo), "worktree", "add", "--detach", str(tree), f"origin/{cfg.trunk}"],
               capture_output=True, text=True, encoding="utf-8", errors="replace")
    if made.returncode != 0:
        return f"dispatch.prepare self-test could not make a worktree of {cfg.trunk}: {' '.join((made.stderr or '').split())[-TAIL_CHARS:]}"
    try:
        _run(cfg, proj, {"item": "prepare-check", "branch": "prepare-check"}, tree, run)
        _record(cfg, True)
        return None
    except JobError as exc:
        _record(cfg, False, str(exc))
        return _hold(cfg, str(exc))
    finally:
        _drop(cfg, tree, run)


def _drop(cfg: Config, tree: Path, run: Callable) -> None:
    """The self-test's worktree removed, git's record of it too."""
    if tree.exists():
        run(["git", "-C", str(cfg.repo), "worktree", "remove", "--force", str(tree)], capture_output=True, text=True, encoding="utf-8", errors="replace")
        shutil.rmtree(tree, ignore_errors=True)
    run(["git", "-C", str(cfg.repo), "worktree", "prune"], capture_output=True, text=True, encoding="utf-8", errors="replace")
