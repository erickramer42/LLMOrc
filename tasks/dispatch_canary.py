"""The prepare canary: dispatch.prepare run once on a fresh tree of the trunk after its block, prepare files or runtime snapshot change, holding fills until it passes (ADR-0143)."""

import hashlib
import json
import os
import subprocess
from datetime import datetime, timedelta
from pathlib import Path
from typing import Callable, Optional

from agent_tools import build_lock, lane_status, tree_links
from tasks import (
    dispatch_env,
    dispatch_job,
    dispatch_prepare,
    dispatch_run,
    dispatch_runtime,
    dispatch_state,
    profile_pin,
    replace_retry,
)
from tasks.dispatch_config import Config, DispatchError, live_prepare
from tasks.dispatch_job import JobError

FILE = "prepare-canary.json"
ITEM = "prepare-canary"
LOST_RUNS = 3


def path(cfg: Config) -> Path:
    return cfg.state_dir / FILE


def read(cfg: Config) -> dict:
    try:
        state = json.loads(path(cfg).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return state if isinstance(state, dict) else {}


def _write(cfg: Config, state: dict) -> None:
    target = path(cfg)
    target.parent.mkdir(parents=True, exist_ok=True)
    tmp = target.with_suffix(f".{os.getpid()}.tmp")
    tmp.write_text(json.dumps(state, indent=1, sort_keys=True), encoding="utf-8")
    replace_retry.replace(tmp, target)


def _rev(run: Callable, where: Path, spec: str) -> Optional[str]:
    out = run(["git", "-C", str(where), "rev-parse", "--verify", "--quiet", spec],
              capture_output=True, text=True, encoding="utf-8", errors="replace", check=False)
    sha = (out.stdout or "").strip()
    return sha if out.returncode == 0 and sha else None


def watched(cfg: Config) -> list:
    """The trunk's prepare files: the command's program and a shell's script when they name {tree}/ or {main}/, then the block's watch paths."""
    command = list(cfg.prepare.command)
    named = [command[i].split("/", 1)[1] for i in sorted(dispatch_prepare.files(command)) if command[i].startswith(dispatch_prepare.PLACES)]
    return named + [p for p in cfg.prepare.watch if p not in named]


def live(cfg: Config) -> Optional[Config]:
    """The config with the dispatch.prepare block of the live projects file, so a runner's pinned copy and the main checkout key the
    canary alike; the config itself outside a runtime snapshot, None when the live file cannot be read."""
    if profile_pin.read_path(cfg.projects_file) == cfg.projects_file:
        return cfg
    try:
        return cfg._replace(prepare=live_prepare(cfg))
    except DispatchError:
        return None


def holding(cfg: Config) -> list:
    """The folder a running canary's process runs from, which prune keeps; empty when none runs."""
    state = read(cfg)
    return [Path(state["root"])] if state.get("state") == "running" and state.get("root") and _alive(state) else []


def key(cfg: Config, run: Callable = subprocess.run, own: bool = False) -> Optional[str]:
    """A short hash of the dispatch.prepare block, the git object of each prepare file at origin/<trunk> and the orchestrator checkout's
    HEAD (the sha a runner's snapshot pins), or with `own` the HEAD of the code this process runs; None when git cannot read one of them."""
    parts = [dispatch_prepare.fingerprint(cfg)]
    parts += [_rev(run, cfg.repo, f"origin/{cfg.trunk}:{p}") for p in watched(cfg)]
    parts.append(_rev(run, dispatch_env.REPO_ROOT if own else dispatch_env.main_root(dispatch_env.REPO_ROOT, run), "HEAD"))
    if None in parts:
        return None
    return hashlib.sha256(json.dumps(parts).encode("utf-8")).hexdigest()[:16]


def _alive(state: dict) -> bool:
    pid = state.get("pid")
    return isinstance(pid, int) and dispatch_state.alive_pid(pid) and lane_status.start_time(pid) == state.get("start")


def passed(cfg: Config) -> Optional[str]:
    """The id of the canary's recorded pass (its key and end time), None when its last run did not pass."""
    state = read(cfg)
    return f"{state['key']}@{state.get('ended')}" if state.get("state") == "passed" and state.get("key") else None


def gate(cfg: Config, run: Callable = subprocess.run, popen: Callable = subprocess.Popen) -> Optional[str]:
    """The hold text while the canary has not passed for the current key, None once it has or nothing is configured. With no pass or
    failure on record for the key and no canary running, it starts one. The caller holds the start lock, after the trunk's fetch."""
    cfg = live(cfg)
    if cfg is None:
        return "the prepare canary's key cannot be read (the live projects file cannot be read); the next fill reads it again"
    if cfg.prepare is None:
        return None
    now = key(cfg, run)
    if now is None:
        return (f"the prepare canary's key cannot be read (git rev-parse of the prepare files at origin/{cfg.trunk} "
                "or of the orchestrator checkout's HEAD failed); the next fill reads it again")
    state = read(cfg)
    if state.get("state") == "running" and _alive(state):
        if state.get("open"):
            return None
        return f"the prepare canary runs since {state.get('at')} (pid {state.get('pid')}, log {_log(cfg)}); fills hold until it passes"
    if state.get("key") == now and state.get("state") == "passed":
        return None
    due = _retry_at(cfg, state)
    spent = state.get("state") == "lost" and state.get("lost_runs", 0) >= LOST_RUNS
    if state.get("key") == now and (state.get("state") == "failed" or spent) and due and datetime.now().astimezone() < due:
        how = f"was lost {state.get('lost_runs')} times in a row" if spent else "failed"
        return (f"the prepare canary {how} on a fresh tree of origin/{cfg.trunk} at {str(state.get('trunk'))[:9]}: {state.get('error')}; "
                f"it runs again at the first fill after {due.isoformat(timespec='minutes')}, or sooner when the dispatch.prepare block, "
                "the trunk's prepare files or the runtime snapshot change")
    started = _start(cfg, now, state, popen, run)
    return None if read(cfg).get("open") else started


def _open(was: dict) -> Optional[str]:
    """The pass that keeps fills open while a rerun runs: the earlier run's own pass, or the one it carried; None after a failure or with no pass."""
    if was.get("state") == "passed" and was.get("key"):
        return f"{was['key']}@{was.get('ended')}"
    return was.get("open")


def _retry_at(cfg: Config, state: dict) -> Optional[datetime]:
    """When a failed canary may run again under the same key: canary_retry_min after its end; None when its end cannot be read."""
    try:
        ended = datetime.fromisoformat(str(state.get("ended")))
    except ValueError:
        return None
    return (ended if ended.tzinfo else ended.astimezone()) + timedelta(minutes=cfg.prepare.canary_retry_min)


def _log(cfg: Config) -> Path:
    return cfg.state_dir / "logs" / f"{ITEM}.runner.log"


def _start(cfg: Config, now: str, was: dict, popen: Callable, run: Callable) -> str:
    token = dispatch_state.stamp()
    keep = {"open": _open(was), "lost_runs": was.get("lost_runs", 0) if (was.get("key"), was.get("state")) == (now, "lost") else 0}
    _write(cfg, {"key": now, "state": "running", "at": token, **keep})
    try:
        root = dispatch_runtime.pin(cfg, run)
        pid = dispatch_run.detach(cfg, ["canary"], _log(cfg), popen, root)
    except OSError as exc:
        _write(cfg, {"key": now, "state": "lost", "at": token, "error": f"the canary could not start: {exc}", **keep})
        return f"the prepare canary could not start ({exc}); the next fill starts it again"
    state = read(cfg)
    if state.get("at") == token and state.get("state") == "running":
        _write(cfg, {**state, "pid": pid, "start": lane_status.start_time(pid), "root": str(root)})
    lost = f" (its last run was {was['state']}: {was['error']})" if was.get("state") in ("lost", "failed") and was.get("error") else ""
    return (f"the prepare canary starts on a fresh tree of origin/{cfg.trunk} (key {now}){lost}; fills hold until it passes, "
            f"log {_log(cfg)}")


def _git(cfg: Config, run: Callable, *args: str) -> subprocess.CompletedProcess:
    return run(["git", "-C", str(cfg.repo), *args], capture_output=True, text=True, encoding="utf-8", errors="replace", check=False)


def _sweep(tree: Path) -> Optional[str]:
    """What git leaves of a removed tree: a folder holding only links (the build links) and empty folders is removed, links as
    links and never their targets. A folder holding a real file, such as a registered worktree's .git, is kept and named."""
    if not os.path.lexists(tree):
        return None
    if tree_links.is_link(tree) or not tree.is_dir():
        return f"{tree} is not a folder of links and was kept"
    try:
        found = list(os.scandir(tree))
    except OSError as exc:
        return f"{tree} could not be read and was kept ({exc})"
    for entry in found:
        if not tree_links.is_link(entry.path) and not (entry.is_dir(follow_symlinks=False) and not any(os.scandir(entry.path))):
            return f"{tree} holds {entry.name}, not only links and empty folders, and was kept"
    try:
        for entry in found:
            if tree_links.is_link(entry.path):
                tree_links.unlink_link(entry.path)
            else:
                os.rmdir(entry.path)
        os.rmdir(tree)
    except OSError as exc:
        return f"{tree} could not be removed ({exc})"
    return None


def _clear(cfg: Config, tree: Path, run: Callable) -> Optional[str]:
    """The tree removed through git, then what git left of it; None when it is gone, else why it was kept."""
    _git(cfg, run, "worktree", "remove", "--force", str(tree))
    _git(cfg, run, "worktree", "prune")
    return _sweep(tree)


def _fresh(cfg: Config, tree: Path, trunk: str, run: Callable) -> None:
    kept = _clear(cfg, tree, run)
    tree.parent.mkdir(parents=True, exist_ok=True)
    made = _git(cfg, run, "worktree", "add", "--detach", str(tree), trunk)
    if made.returncode != 0:
        why = (made.stderr or made.stdout or "").strip()
        raise JobError(f"the canary's tree {tree} could not be made at {trunk[:9]}: {why}" + (f" ({kept})" if kept else ""))


def run_canary(cfg: Config, proj, run: Callable = subprocess.run) -> dict:
    """The canary's own run: the trunk fetched, a fresh detached worktree of origin/<trunk>, dispatch.prepare run in it in the build
    slot, the tree removed and the outcome recorded: passed, failed (the command failed, ran over its time or could not start) or
    lost (no tree, no fetch or no memory, so the next fill runs it again). The state it returns is the one written."""
    state = read(cfg)
    tree = cfg.worktree_root / f"{cfg.lane_name}-{ITEM}"
    outcome = {"state": "lost", "error": "the canary ended before it ran"}
    try:
        cfg = live(cfg)
        if cfg is None:
            raise JobError("the live projects file cannot be read")
        dispatch_job.fetch(cfg, run=run)
        trunk = dispatch_prepare.trunk_head(cfg, cfg.repo, run)
        if trunk is None:
            raise JobError(f"origin/{cfg.trunk} cannot be read")
        outcome.update(key=key(cfg, run, own=True) or state.get("key"), trunk=trunk)
        _fresh(cfg, tree, trunk, run)
        dispatch_prepare.execute(cfg, proj, {"item": ITEM, "branch": cfg.trunk}, tree, run)
        outcome.update(state="passed", error="")
    except dispatch_prepare.Failed as exc:
        outcome.update(state="failed", error=str(exc))
    except (JobError, OSError, build_lock.TurnError) as exc:
        outcome.update(state="lost", error=str(exc))
    finally:
        left = _clear(cfg, tree, run)
    state.update(outcome, ended=dispatch_state.stamp(), pid=None, left=left or "")
    state["lost_runs"] = state.get("lost_runs", 0) + 1 if outcome["state"] == "lost" else 0
    spent = state["lost_runs"] >= LOST_RUNS
    state["open"] = _open(state) if outcome["state"] == "passed" else None if outcome["state"] == "failed" or spent else state.get("open")
    _write(cfg, state)
    return state


def line(cfg: Config) -> Optional[str]:
    """The status line of the canary's recorded state, None when it never ran."""
    state = read(cfg)
    if not state.get("state"):
        return None
    when = state.get("ended") or state.get("at")
    error = f": {state['error']}" if state.get("error") and state.get("state") != "passed" else ""
    left = f"; left behind: {state['left']}" if state.get("left") else ""
    return f"prepare canary: {state['state']} at {when} (key {state.get('key')}){error}{left}"
