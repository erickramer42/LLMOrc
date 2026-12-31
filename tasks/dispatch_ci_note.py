"""A job's brief note on CI: run ci-wait --block in the foreground, or under dispatch.end_at_push end at the push."""

from tasks import dispatch_env
from tasks.dispatch_config import Config

CI_NOTE = ("No CI line can reach this session: it has no inbox. When a step above says to wait for a CI callback or to register a "
           "CI waiter, run `python {root}/scripts/run_tasks.py ci-wait --project {project} --branch {branch} --sha <the pushed "
           "commit, 40 characters> --block` in the foreground instead: it prints the result and exits 0 on green, 1 on red, 2 "
           "when nothing finished in time.")
PUSH_END = ("This job ends at its push and does not wait for CI. When a step above says to wait for a CI callback, register a "
            "CI waiter or run ci-wait, skip it: push, post the pull request text, then end your turn, and never run ci-wait. "
            "The runner reads CI at your pushed head: green goes on with no turn of yours, and red starts a new round whose "
            "brief names the failing jobs and their log lines.")


def ci_note(cfg: Config, rec: dict) -> str:
    """The job's note on waiting for CI itself; under dispatch.end_at_push the note that it ends at its push instead and the
    runner reads CI; none for a report job, which pushes nothing."""
    if rec.get("report"):
        return ""
    if cfg.end_at_push:
        return PUSH_END
    return CI_NOTE.format(root=dispatch_env.REPO_ROOT.as_posix(), project=cfg.project, branch=rec["branch"])
