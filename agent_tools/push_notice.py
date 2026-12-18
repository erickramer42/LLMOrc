"""The one inbox line a lane gets when the push command that ran its pre-push precheck was gone before the precheck ended."""

import os
import re
from pathlib import Path
from typing import Callable, List, Optional

from agent_tools import lane_status, precheck
from tasks import pipe_inbox, pr_notify
from tasks.board import Board, records_dir

CLIENT_ENV = "AGENT_TOOLS_PUSH_CLIENT"
FAILED = re.compile(r"^(\S+): fail$")
Sender = Callable[..., str]


def client_pid(env: dict) -> int:
    """The pid of the git push that started the hook, or 0 when the hook did not pass one."""
    found = env.get(CLIENT_ENV, "")
    return int(found) if found.isdigit() else 0


def verdict(status: int, lines: List[str]) -> str:
    if not status:
        return "precheck passed, but the push command was gone, so nothing was pushed: run git push again"
    failed = [m.group(1) for m in map(FAILED.match, lines) if m]
    return f"precheck refused ({', '.join(failed) or 'see the checks'}), and the push command was gone; nothing was pushed"


def head_of(repo: str, run: precheck.Runner = precheck.run_process) -> str:
    """branch@sha12 of the checkout's HEAD, or an empty string when git cannot say."""
    code, out = run(["git", "--no-optional-locks", "-C", repo, "rev-parse", "--abbrev-ref", "HEAD", "HEAD"], repo, None)
    parts = out.split()
    return f"{parts[0]}@{parts[1][:12]}" if code == 0 and len(parts) == 2 else ""


def after(project: str, repo: str, status: int, lines: List[str], env: Optional[dict] = None,
          alive: Callable[[int], bool] = lane_status.alive, send: Sender = pr_notify.note,
          home: Optional[Path] = None, board: Optional[Board] = None, run: precheck.Runner = precheck.run_process) -> str:
    """Tells the lane's inbox the result when the push command is gone; returns the line sent or why none was, "" when
    the command is still running or the hook passed no pid. A lane file that cannot be read sends the line to the
    project's inbox with the lane named."""
    pid = client_pid(os.environ if env is None else env)
    if not pid or alive(pid):
        return ""
    where = head_of(repo, run)
    if not where:
        return ""
    board = board or Board(records_dir() / "tasks")
    lane = pipe_inbox.lane_name(Path(repo))
    key = f"push-notice {where} pid {pid}"
    text = f"pre-push {where}: {verdict(status, lines)}"
    if lane:
        said = send(board, project, key, text, to=lambda _board, name: pipe_inbox.lane_inbox(name, lane, home or Path.home()))
        if not said.startswith("notify:"):
            return said
        text = f"for {lane} (its inbox is gone): {text}"
    return send(board, project, key, text)
