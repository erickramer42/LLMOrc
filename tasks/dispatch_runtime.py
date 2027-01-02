"""A job runner's pinned snapshot of the orchestrator checkout: a git worktree of HEAD per sha under the dispatch state folder, made and pruned."""

import shutil
import subprocess
from pathlib import Path
from typing import Callable, Iterable, List, Optional

from tasks import dispatch_env, dispatch_state, profile_pin
from tasks.dispatch_config import Config

FOLDER = "runtime"
KEPT_LOGS = "runtime-logs"
GIT_TIMEOUT_S = 120


class PinError(OSError):
    """The snapshot could not be made; the message names the git command and what it said."""


def folder(cfg: Config) -> Path:
    return cfg.state_dir / FOLDER


def _git(run: Callable, root: Path, *args: str, timeout: int = GIT_TIMEOUT_S) -> subprocess.CompletedProcess:
    try:
        return run(["git", "-C", str(root), *args], capture_output=True, text=True, encoding="utf-8", errors="replace",
                   timeout=timeout)
    except (OSError, subprocess.SubprocessError) as exc:
        return subprocess.CompletedProcess(args, 1, "", str(exc))


def _said(out: subprocess.CompletedProcess) -> str:
    lines = (out.stderr or out.stdout or "").strip().splitlines()
    return lines[-1] if lines else f"exit {out.returncode}"


def _remove(run: Callable, root: Path, tree: Path) -> bool:
    """The snapshot's worktree removed (its own untracked files with it); False when it is still there."""
    _git(run, root, "worktree", "remove", "--force", str(tree))
    if tree.exists() and (tree / dispatch_env.MARKER).is_file():
        shutil.rmtree(tree, ignore_errors=True)
    if tree.is_dir() and not any(tree.iterdir()):
        try:
            tree.rmdir()
        except OSError:
            pass
    _git(run, root, "worktree", "prune")
    return not tree.exists()


def pin(cfg: Config, run: Callable = subprocess.run, root: Optional[Path] = None) -> Path:
    """The snapshot of the orchestrator checkout's HEAD, made when no job on that sha has one; PinError when git fails. Called
    under the start lock, so two starts never make one snapshot twice."""
    root = root or dispatch_env.main_root(dispatch_env.REPO_ROOT, run)
    head = _git(run, root, "rev-parse", "HEAD")
    sha = (head.stdout or "").strip()
    if head.returncode != 0 or len(sha) != 40:
        raise PinError(f"the runtime snapshot could not read HEAD of {root}: {_said(head)}")
    tree = folder(cfg) / sha[:12]
    if not (tree / dispatch_env.MARKER).is_file():
        if tree.exists():
            _remove(run, root, tree)
        tree.parent.mkdir(parents=True, exist_ok=True)
        made = _git(run, root, "worktree", "add", "--detach", str(tree), sha)
        if made.returncode != 0:
            raise PinError(f"the runtime snapshot {tree} could not be made at {sha[:12]}: {_said(made)}")
        (tree / dispatch_env.MARKER).write_text(sha + "\n", encoding="utf-8")
    _pin_profile(cfg, tree)
    return tree


def _pin_profile(cfg: Config, tree: Path) -> None:
    """The project's projects-file entry and profile folder as the main checkout holds them now, copied into the snapshot
    once (tasks/profile_pin.py); PinError when they cannot be read or copied."""
    try:
        profile_pin.pin(tree, cfg.project, cfg.projects_file)
    except (OSError, ValueError) as exc:
        raise PinError(f"the runtime snapshot {tree} could not copy the config of {cfg.project}: {exc}") from None


def prune(cfg: Config, records: List[dict], run: Callable = subprocess.run, root: Optional[Path] = None,
          keep: Iterable[Path] = (), live: Callable[[dict], bool] = dispatch_state.live) -> List[Path]:
    """Each snapshot no live job's record names removed, the one this process runs from and the one a running prepare canary runs from kept; the removed ones. A record
    whose round has ended still keeps its snapshot while the runner it names (runner_pid and runner_start) is that same process,
    since the runner starts its next fix round from it. A snapshot folder left empty goes too. A snapshot that cannot be removed
    now (a file in it still open) stays for the next prune; its logs folder is copied to runtime-logs/ in the state folder
    first, since the agent tools write their logs under the root they run from."""
    from tasks import dispatch_canary

    base = folder(cfg)
    if not base.is_dir():
        return []
    used = {Path(r["runtime"]).resolve() for r in records if r.get("runtime") and (live(r) or _runner_runs(r))}
    used |= {Path(p).resolve() for p in (*keep, *dispatch_canary.holding(cfg))} | {dispatch_env.REPO_ROOT.resolve()}
    trees = [t for t in sorted(base.iterdir()) if t.is_dir() and t.resolve() not in used]
    if not trees:
        return []
    root = root or dispatch_env.main_root(dispatch_env.REPO_ROOT, run)
    return [t for t in trees if _keep_logs(cfg, t) and _remove(run, root, t)]


def _runner_runs(rec: dict) -> bool:
    """Whether the runner the record names still runs as that process: both its pid and start time recorded, since a pid
    with no start time may be a reused one."""
    if not (rec.get("runner_pid") and rec.get("runner_start")):
        return False
    try:
        return dispatch_state.runner_alive(rec)
    except (OSError, KeyError, TypeError, ValueError):
        return False


def _keep_logs(cfg: Config, tree: Path) -> bool:
    """The snapshot's logs folder (the agent tools' usage, run and conflict logs of every job that ran from it) copied under the
    state folder before the snapshot goes; False, so the snapshot stays for the next prune, when the copy fails."""
    logs = tree / "logs"
    if not logs.is_dir():
        return True
    try:
        shutil.copytree(logs, cfg.state_dir / KEPT_LOGS / tree.name, dirs_exist_ok=True)
    except (OSError, shutil.Error):
        return False
    return True
