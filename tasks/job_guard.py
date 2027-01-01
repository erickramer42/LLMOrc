"""A person's own records refuse a dispatcher job: a job runs with LLMORCH_JOB_DENY_FILE set (dispatch_job.env), so a hand check, a decision, a hold clear, a check pass, a check, read or refutation by hand, or the release of a person's hold written under it is refused, whatever route called the writer; so is a write of the projects file outside the job's scratch folder (profile-init, plugin install), which the runner names in LLMORCH_JOB_SCRATCH beside it."""

import os
from pathlib import Path
from typing import Dict, List, Mapping, Optional, Tuple

from tasks.board import TaskError
from tasks.pr_github import JOB_VAR

ENV = JOB_VAR
BASES_ENV = "LLMORCH_JOB_BASES"
SCRATCH_ENV = "LLMORCH_JOB_SCRATCH"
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


def scratch_folder(env: Optional[Mapping[str, str]] = None) -> Optional[Path]:
    """The job's scratch folder: the one the runner named in SCRATCH_ENV (tasks/scratch_run.py folder of the job's own worktree),
    None when it named none. The working directory is never consulted: a job runs in its scratch folder, outside any repository,
    or in a worktree nested there."""
    env = os.environ if env is None else env
    value = env.get(SCRATCH_ENV, "").strip()
    return Path(value) if value else None


def _under(path: Path, folder: Path) -> bool:
    real = [os.path.normcase(os.path.realpath(p)) for p in (path, folder)]
    try:
        return os.path.commonpath(real) == real[1]
    except ValueError:
        return False


def refuse_projects_write(path: Path, what: str, scratch: Optional[Path] = None) -> None:
    """Raises JobRefused when this process runs under a dispatcher job and `what` would write the projects file `path`
    outside the job's scratch folder: a job reads the live configuration and never changes it, whatever route (plugin install,
    profile-init) called the writer. A file in the scratch folder, named by LLMORCH_PROJECTS_FILE or --projects-file, is
    the way to try one. The folder is the one SCRATCH_ENV names; with it missing, every projects file is refused."""
    if not in_job():
        return
    folder = scratch or scratch_folder()
    if folder is not None and _under(Path(path), folder):
        return
    where = f"{folder.as_posix()}/projects.json" if folder is not None else "a file in your scratch folder"
    raise JobRefused(f"{what} writes the projects file {path}, which is a person's, never a dispatcher job's: this process "
                     f"runs under {ENV}, so nothing was written; to try one, set LLMORCH_PROJECTS_FILE to {where} "
                     "(a file in your scratch folder) and run it again")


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
