"""The pull request, check and workflow run shapes every code host's client answers with."""

from collections import Counter
from typing import Dict, List, NamedTuple, Sequence, Tuple

from tasks import pr_intent
from tasks.board import TaskError

PASSED_CHECKS = {"success", "neutral", "skipped"}
PULL_REQUEST_EVENTS = ("pull_request", "pull_request_target")


class Checks(NamedTuple):
    passed: List[str]
    pending: List[str]
    failed: List[str]
    excused: List[str]
    advisory: Sequence[str] = ()

    @property
    def green(self) -> bool:
        return bool(self.passed) and not self.pending and not self.failed

    def passed_text(self) -> str:
        """A green head's checks line: the count passed, and by name only
        those excused, which did not pass (ADR-0036); an advisory check
        excused is named with its conclusion."""
        n = len(self.passed)
        out = f"every check at this head passed ({n} check{'s' * (n != 1)})"
        if self.excused:
            out += (f", apart from {', '.join(self.excused)}, canceled before a runner "
                    "took it")
        if self.advisory:
            out += (f"; excused as advisory (projects.json advisory_checks, not required by the "
                    f"branch rules): {', '.join(self.advisory)}")
        return out

    def waiting(self) -> str:
        """The pending checks as a count per state, such as "24 queued, 2 in progress"."""
        states = Counter(p.rpartition("=")[2].replace("_", " ") for p in self.pending)
        return ", ".join(f"{n} {state}" for state, n in states.most_common())

    def why(self, commit: str) -> str:
        parts = [f"failed {', '.join(self.failed)}"] if self.failed else []
        parts += [self.waiting()] if self.pending else []
        return (f"the checks at {commit[:12]} have not all passed: "
                f"{'; '.join(parts) or 'none ran'}")


class NotGreen(TaskError):
    """An approval refused because a check at the head failed, is pending or none ran."""

    def __init__(self, commit: str, checks: Checks):
        super().__init__(checks.why(commit))
        self.checks = checks


def _pull(data: dict) -> dict:
    return {"number": data.get("number"), "state": data["state"], "draft": bool(data.get("draft")),
            "merged": bool(data.get("merged_at")), "merge_sha": data.get("merge_commit_sha"),
            "head": data["head"]["sha"], "branch": data["head"].get("ref"),
            "head_repo": ((data["head"].get("repo") or {}).get("full_name") or ""), "base": data["base"]["sha"],
            "base_ref": data["base"].get("ref"),
            "labels": [label["name"] for label in data.get("labels") or []],
            "auto_merge": bool(data.get("auto_merge")),
            "armed_by": ((data.get("auto_merge") or {}).get("enabled_by") or {}).get("login"),
            "author": (data.get("user") or {}).get("login"),
            "intent": pr_intent.design_intent(data.get("body")), "body": data.get("body") or ""}


def _started(run: dict) -> Tuple[bool, str, int]:
    """A check run's order among runs of its name: a run not yet started is
    the newest, then the latest started_at, then the highest id."""
    return run.get("started_at") is None, run.get("started_at") or "", run.get("id") or 0


def _origin(run: dict, workflows: dict) -> Tuple[str, object]:
    """What a check run reruns within: its workflow, else its suite, else itself."""
    suite = (run.get("check_suite") or {}).get("id")
    if suite is not None and workflows.get(suite) is not None:
        return "workflow", workflows[suite]
    return ("suite", suite) if suite is not None else ("run", id(run))


def _created(workflow_run: dict) -> Tuple[bool, str, int, int]:
    """A workflow run's order among its workflow's runs: one with no created_at
    is the newest, then the latest created_at, the highest attempt, the highest id."""
    created = workflow_run.get("created_at")
    return (created is None, created or "", workflow_run.get("run_attempt") or 0,
            workflow_run.get("id") or 0)


def pull_request_runs(workflow_runs: List[dict]) -> Tuple[List[dict], set]:
    """The workflow runs that decide a pull request's head, and the suites left out: where a
    workflow has a run of the pull request's own events, only those; a workflow with none
    keeps every run it has."""
    own = {wr.get("workflow_id") for wr in workflow_runs if wr.get("event") in PULL_REQUEST_EVENTS}
    kept = [wr for wr in workflow_runs
            if wr.get("workflow_id") not in own or wr.get("event") in PULL_REQUEST_EVENTS]
    return kept, {wr.get("check_suite_id") for wr in workflow_runs if wr not in kept} - {None}


def newest_workflow_runs(workflow_runs: List[dict]) -> Dict[object, dict]:
    newest = {}
    for wr in workflow_runs:
        flow = wr.get("workflow_id")
        if flow is not None and (flow not in newest or _created(wr) > _created(newest[flow])):
            newest[flow] = wr
    return newest


def _unsettled(newest: Dict[object, dict], kept: List[dict]) -> List[dict]:
    """A check run standing for each newest workflow run that is unfinished or
    did not pass while none of its kept check runs shows that."""
    shown = {(run.get("check_suite") or {}).get("id") for run in kept
             if run["status"] != "completed" or run["conclusion"] not in PASSED_CHECKS}
    out = []
    for wr in newest.values():
        done = wr.get("status") == "completed"
        if (done and wr.get("conclusion") in PASSED_CHECKS) or wr.get("check_suite_id") in shown:
            continue
        out.append({"name": f"workflow {wr.get('name') or wr['workflow_id']} run {wr.get('id')}",
                    "status": wr.get("status") or "unknown",
                    "conclusion": wr.get("conclusion") if done else None, "app": {}})
    return out
