"""`ci-wait --block`: wait inside the command for the CI of a pushed commit and print its line, for a session with no inbox (ADR-0143)."""

import time
from datetime import datetime, timezone
from typing import Callable, Optional, Tuple

from tasks import pr_ci
from tasks.board import TaskError
from tasks.pr_github import GitHub

POLL_S = 30.0
TIMEOUT_MIN = 20.0
HEAD_AGE_S = 180.0
GREEN_CODE, RED_CODE, OPEN_CODE, CONFLICT_CODE = 0, 1, 2, 3


def _conflict(gh: GitHub, branch: str, sha: str, label: str, now: datetime) -> str:
    """The line that ends the wait when the head has no run, is HEAD_AGE_S old or more, and the branch's open pull request is
    conflicted (GitHub starts no run for one); empty when the head is younger, there is no pull request, or GitHub has not
    worked out its mergeable state."""
    try:
        committed = datetime.strptime(gh.commit_date(sha) or "", pr_ci.STAMP).replace(tzinfo=timezone.utc)
    except ValueError:
        return ""
    if (now - committed).total_seconds() < HEAD_AGE_S:
        return ""
    pull = gh.branch_pull(branch)
    if not pull or pull["mergeable"] is not False:
        return ""
    return f"CI {label}: no CI runs while the branch conflicts with {pull['base_ref']}; merge the base in, resolve, and push"


def block(github: Callable[[], GitHub], branch: str, sha: str, run_id: Optional[int] = None, dispatch: bool = False,
          timeout_min: float = TIMEOUT_MIN, poll_s: float = POLL_S, sleep: Callable[[float], None] = time.sleep,
          clock: Callable[[], datetime] = lambda: datetime.now(timezone.utc)) -> Tuple[int, str]:
    """(exit code, line): 0 and the green line, 1 and the red line with its failed jobs, 2 when a later commit's run
    replaced the wait, nothing finished within timeout_min, or GitHub could not be read, 3 when the head has no run and
    its open pull request is conflicted (no run will start until the base is merged in)."""
    began = clock()
    waiter = {"session": "", "branch": branch, "sha": sha, "registered_utc": began.astimezone(timezone.utc).strftime(pr_ci.STAMP),
              **({"run_id": run_id} if run_id is not None else {}), **({"dispatch": True} if dispatch else {})}
    label = f"{branch}@{sha[:12]}"
    try:
        gh = github()
        while True:
            _, runs = gh.branch_runs(branch, None)
            verdict, chosen = pr_ci.judge(waiter, runs or [], clock())
            if verdict == pr_ci.SUPERSEDED:
                return OPEN_CODE, f"CI {label}: a later commit's run started on {branch}; wait on that commit instead"
            if verdict in (pr_ci.GREEN, pr_ci.RED):
                failed = {r["id"]: [j["name"] for j in gh.red_jobs(r["id"])] for r in chosen
                          if verdict == pr_ci.RED and r.get("conclusion") not in pr_ci.PASSED_CHECKS}
                return (GREEN_CODE if verdict == pr_ci.GREEN else RED_CODE), pr_ci.text(waiter, verdict, chosen, failed)
            if not dispatch and run_id is None and not any(r.get("head_sha") == sha for r in runs or []):
                said = _conflict(gh, branch, sha, label, clock())
                if said:
                    return CONFLICT_CODE, said
            if (clock() - began).total_seconds() >= timeout_min * 60:
                return OPEN_CODE, f"CI {label}: no finished run in {timeout_min:g} min; run the command again to keep waiting"
            sleep(poll_s)
    except (TaskError, OSError) as exc:
        return OPEN_CODE, f"CI {label}: could not be read: {exc}"
