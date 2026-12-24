"""A person's own records refuse a dispatcher job: a job runs with LLMORCH_JOB_DENY_FILE set (dispatch_job.env), so a hand check, a decision, a hold clear or a refutation by hand written under it is refused, whatever route called the writer."""

import os
from typing import Optional

from tasks.board import TaskError

ENV = "LLMORCH_JOB_DENY_FILE"
HAND_COMMANDS = ("pr-hand-check", "pr-hand-check-blocker", "pr-decide", "pr-hold-clear")


class JobRefused(TaskError):
    """A person's record was asked for under a dispatcher job."""


def in_job() -> bool:
    return bool(os.environ.get(ENV, "").strip())


def refuse(what: str) -> None:
    """Raises JobRefused when this process runs under a dispatcher job."""
    if in_job():
        raise JobRefused(f"{what} is a person's, never a dispatcher job's: this process runs under {ENV}, "
                         "so nothing was written")


def refuse_command(command: str, refuted: Optional[object] = None) -> None:
    """refuse for a command that writes a person's record: HAND_COMMANDS, and pr-review with --refuted."""
    if command in HAND_COMMANDS or (command == "pr-review" and refuted):
        refuse(f"`{command}`")
