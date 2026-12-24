"""Hands a CI line to the land step (ADR-0144): starts scripts/land.py event detached while the queue has an entry, and never waits for it; no model."""

import os
import subprocess
import sys
from datetime import datetime
from pathlib import Path
from typing import Callable, List, Optional

from tasks import ci_line, land_queue
from tasks.board import Board
from tasks.pr_github import GitHub

SCRIPT = Path(__file__).resolve().parent.parent / "scripts" / "land.py"
WORKFLOW_FILE = "ci.yml"
WORKFLOW_PATH = f".github/workflows/{WORKFLOW_FILE}"
Spawn = Callable[[List[str], Path], object]


def _spawn(args: List[str], log: Path) -> object:
    """Starts the command with its output appended to the log; the caller never waits for it."""
    log.parent.mkdir(parents=True, exist_ok=True)
    flags = {"creationflags": subprocess.CREATE_NO_WINDOW | subprocess.CREATE_NEW_PROCESS_GROUP} if os.name == "nt" \
        else {"start_new_session": True}
    with open(log, "a", encoding="utf-8") as out:
        return subprocess.Popen(args, stdin=subprocess.DEVNULL, stdout=out, stderr=subprocess.STDOUT, **flags)


def _note(log: Path, text: str) -> None:
    log.parent.mkdir(parents=True, exist_ok=True)
    with open(log, "a", encoding="utf-8") as out:
        out.write(f"{datetime.now().astimezone().isoformat(timespec='seconds')} {text}\n")


def fire(board: Board, project: str, github: Callable[[], GitHub], run: ci_line.Run,
         spawn: Optional[Spawn] = None) -> List[str]:
    """Starts the land step for the run's line when the run is of WORKFLOW_FILE, the workflow file land.py reads, the queue has an entry and the run is not a red attempt being rerun on infrastructure (ADR-0082); a run without its file path starts nothing; returns a line only when the start failed."""
    _, branch, sha, conclusion = run[:4]
    if len(run) < 8 or run[7] != WORKFLOW_PATH:
        return []
    if ci_line.held(board, project, run) or not land_queue.waiting(board, project):
        return []
    log = land_queue.log_path(board, project)
    args = [sys.executable, str(SCRIPT), "event", "--project", project, "--conclusion", conclusion,
            "--line", ci_line.text(github, run), branch, sha]
    try:
        _note(log, f"event {branch}@{sha[:12]} {conclusion}")
        (spawn or _spawn)(args, log)
    except (OSError, subprocess.SubprocessError) as exc:
        text = f"land event {branch}@{sha[:12]} did not start: {exc}"
        try:
            _note(log, text)
        except OSError:
            pass
        return [f"error: {text}"]
    return []
