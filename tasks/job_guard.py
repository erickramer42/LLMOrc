"""A person's own records refuse a dispatcher job: a job runs with LLMORCH_JOB_DENY_FILE set (dispatch_job.env), so a hand check, a decision, a hold clear, a check pass, a check, read or refutation by hand, or the release of a person's hold written under it is refused, whatever route called the writer."""

import os
from typing import Dict, List, Mapping, Optional, Tuple

from tasks.board import TaskError
from tasks.pr_github import JOB_VAR

ENV = JOB_VAR
BASES_ENV = "LLMORCH_JOB_BASES"
MULTI_READ_ENV = "LLMORCH_MULTI_READ"
HAND_COMMANDS = ("pr-hand-check", "pr-hand-check-blocker", "pr-decide", "pr-hold-clear", "pr-check-pass")


class JobRefused(TaskError):
    """A person's record was asked for under a dispatcher job."""


def in_job() -> bool:
    return bool(os.environ.get(ENV, "").strip())


def job_bases(trunk: str, own: Optional[str] = None, batch: Optional[str] = None) -> List[str]:
    """The branches a job's pull request may target, the right one first: the job's own base (a batch member's earlier
    batch branch), else the project's trunk; then the trunk and the job's batch branch."""
    return list(dict.fromkeys(b for b in (own, trunk, batch) if b))


def own_bases(env: Optional[Mapping[str, str]] = None) -> List[str]:
    """The bases the runner named for this job in BASES_ENV, the right one first; empty outside a dispatcher job and for
    a job whose runner named none."""
    env = os.environ if env is None else env
    return env.get(BASES_ENV, "").split() if env.get(ENV, "").strip() else []


def refuse(what: str) -> None:
    """Raises JobRefused when this process runs under a dispatcher job."""
    if in_job():
        raise JobRefused(f"{what} is a person's, never a dispatcher job's: this process runs under {ENV}, "
                         "so nothing was written")


def refuse_command(command: str, args: object) -> None:
    """refuse for a command that writes a person's record: HAND_COMMANDS, and pr-review with --refuted,
    --confirmed or --read-in-full."""
    by_hand = any(getattr(args, k, None) for k in ("refuted", "confirmed", "read_in_full"))
    if command in HAND_COMMANDS or (command == "pr-review" and by_hand):
        refuse(f"`{command}`")


def hand_inputs(confirmed: Optional[Dict[int, str]], refuted: Optional[Dict[int, str]],
                read_by_hand: Optional[Tuple[list, str]]) -> Tuple[Dict[int, str], Dict[int, str]]:
    """The checks and refutations given by hand to a review, as dicts; any of them, or a read by hand,
    refuses a dispatcher job."""
    if confirmed or refuted or read_by_hand is not None:
        refuse("a check, a refutation or a full read by hand")
    return confirmed or {}, refuted or {}
