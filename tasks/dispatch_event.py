"""A job pull request's events: a pr-watch pass or a CI line settles it or starts its fix job, and the CI line reaches report_to."""

import subprocess
from pathlib import Path
from typing import Callable, List, Optional

from tasks import (
    dispatch,
    dispatch_config,
    dispatch_hold,
    dispatch_job,
    dispatch_notify,
    dispatch_own,
    dispatch_run,
    dispatch_safety_read,
    dispatch_state,
    stop_writes,
)
from tasks.board import Board
from tasks.dispatch_config import Config, DispatchError, NoDispatch
from tasks.dispatch_hub import Hub, HubError
from tasks.projects import projects_path


def load(board: Board, project: str) -> Optional[Config]:
    """The project's dispatch config, or None when it has no dispatch block."""
    try:
        return dispatch_config.load(project, Path(board.projects_file or projects_path()))
    except NoDispatch:
        return None


def by_branch(cfg: Config, branch: str) -> Optional[dict]:
    found = [r for r in dispatch_state.read_all(cfg.state_dir) if r["branch"] == branch]
    return max(found, key=lambda r: r["round"]) if found else None


def settle(board: Board, cfg: Config, number: int) -> str:
    """The dispatcher's handler for one job pull request, its lines joined; "" when the pull request is not a job's."""
    records = dispatch_state.read_all(cfg.state_dir)
    if dispatch_state.for_pr(records, number) is None and not any(
            r["state"] == "unverified" and not r.get("pr") for r in records):
        return ""
    said: List[str] = []
    try:
        if dispatch.handle_pull(cfg, number, said.append, notify=dispatch_notify.notifier(cfg, board)):
            return ""
    except (DispatchError, dispatch_job.JobError, HubError, OSError, stop_writes.WritesStopped) as exc:
        said.append(f"error: {exc}")
    try:
        started = dispatch_safety_read.on_push(cfg, number, lambda args, log: dispatch_run.detach(cfg, args, log))
    except (DispatchError, OSError) as exc:
        started = f"safety read: {exc}"
    return "dispatch " + "; ".join(said + ([started] if started else []))


def step(board: Board, project: str, number: int) -> str:
    """The pr-watch pass's suffix for a job pull request, or "" for any other."""
    try:
        cfg = load(board, project)
    except DispatchError as exc:
        return f"; dispatch config: {exc}"
    got = settle(board, cfg, number) if cfg else ""
    return f"; {got}" if got else ""


def report_line(board: Board, project: str, branch: str, key: str, text: str) -> Optional[str]:
    """Sends a CI line of a job's branch to report_to's inbox; None when the branch is not a job's."""
    try:
        cfg = load(board, project)
    except DispatchError:
        return None
    if cfg is None or by_branch(cfg, branch) is None:
        return None
    return dispatch_notify.notifier(cfg, board)(key, text)


def fire(board: Board, project: str, branch: str, held: bool) -> List[str]:
    """What a finished run on a job's branch asks of the handler; nothing for another branch or a red run whose rerun is
    waiting. An ended job with no pull request on record takes the open one of its branch first."""
    try:
        cfg = load(board, project)
    except DispatchError as exc:
        return [f"dispatch config: {exc}"]
    rec = by_branch(cfg, branch) if cfg and not held else None
    if rec and not rec.get("pr"):
        rec = dispatch_own.by_branch(cfg, Hub(cfg.github, acts=cfg.state_dir, host=cfg.github_host), dispatch_state.read_all(cfg.state_dir), branch)
    got = settle(board, cfg, rec["pr"]) if rec and rec.get("pr") else ""
    return [got] if got else []


def start_fill(board: Board, project: str, popen: Callable = subprocess.Popen) -> List[str]:
    """Starts `dispatch fill` as a detached process for a project with a dispatch block, at a pull request merged or closed;
    nothing for another project or while its writes are stopped. fill takes the start lock, so a second one is harmless."""
    try:
        cfg = load(board, project)
    except DispatchError as exc:
        return [f"dispatch config: {exc}"]
    if cfg is None or dispatch_hold.fill_paused(cfg) or stop_writes.reason(project=cfg.project, repo=cfg.github):
        return []
    try:
        pid = dispatch_run.detach(cfg, ["fill"], cfg.state_dir / "logs" / "fill-event.log", popen)
    except OSError as exc:
        return [f"error: dispatch fill: {exc}"]
    return [f"dispatch fill started (pid {pid})"]
