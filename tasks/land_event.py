"""Hands a CI line to the land step (ADR-0144): runs scripts/land.py event when the line is the one the queue's head waits on; no model."""

import subprocess
import sys
from pathlib import Path
from typing import Callable, List, Optional

from tasks import ci_line, land_queue
from tasks.board import Board
from tasks.pr_github import GitHub

SCRIPT = Path(__file__).resolve().parent.parent / "scripts" / "land.py"
TIMEOUT_S = 900
Exec = Callable[[List[str]], subprocess.CompletedProcess]


def _exec(args: List[str]) -> subprocess.CompletedProcess:
    return subprocess.run(args, capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=TIMEOUT_S)


def fire(board: Board, project: str, github: Callable[[], GitHub], run: ci_line.Run, execute: Optional[Exec] = None) -> List[str]:
    """The step's output lines for the run's line, or none when the queue's head does not wait on it."""
    _, branch, sha, conclusion, _ = run
    if not land_queue.pending(board, project, branch, sha):
        return []
    args = [sys.executable, str(SCRIPT), "event", "--project", project, "--conclusion", conclusion,
            "--line", ci_line.text(github, run), branch, sha]
    try:
        done = (execute or _exec)(args)
    except (OSError, subprocess.SubprocessError) as exc:
        return [f"error: land event {branch}@{sha[:12]}: {exc}"]
    lines = [x for x in (done.stdout or "").splitlines() if x.strip()]
    if done.returncode != 0:
        lines.append(f"error: land event {branch}@{sha[:12]} exited {done.returncode}")
    return lines
