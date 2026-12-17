"""Shared fakes for the dispatcher tests: a GitHub with pull requests as data and a config in a temp folder."""

import subprocess
from pathlib import Path
from typing import Dict, List

from tasks.dispatch_config import Config
from tasks.dispatch_hub import HubError, _pull


def make_config(root: Path, **kw) -> Config:
    base = dict(project="demo", repo=root / "repo", github="o/demo", state_dir=root / "state",
                worktree_root=root / "trees", safety_globs=("src/safe/**",), safety_label="safety",
                role_env="DEMO_ROLE", report_to="lane1", client="agent",
                settings_flag="--settings", coordinated=True)
    base.update(kw)
    return Config(**base)


def raw_pull(number=7, head="a" * 40, draft=False, armed=False, files=("src/a.py",), labels=(), body="",
             state="OPEN", mergeable="MERGEABLE", review="", rollup=None, branch="dispatch/x") -> dict:
    ok = [{"status": "COMPLETED", "conclusion": "SUCCESS"}] if rollup is None else rollup
    return {"number": number, "state": state, "isDraft": draft, "headRefOid": head, "headRefName": branch,
            "files": [{"path": f} for f in files], "labels": [{"name": n} for n in labels], "body": body,
            "autoMergeRequest": {"enabledBy": "x"} if armed else None, "mergeable": mergeable,
            "reviewDecision": review, "statusCheckRollup": ok}


class FakeHub:
    """Pull requests by number; arm and disarm are recorded in order with the other calls."""

    def __init__(self, *pulls: dict, arm_works: bool = True, disarm_works: bool = True):
        self.pulls: Dict[int, dict] = {p["number"]: p for p in pulls}
        self.calls: List[str] = []
        self.arm_works, self.disarm_works = arm_works, disarm_works
        self.down = False

    def view(self, number: int):
        self.calls.append(f"view {number}")
        if self.down:
            raise HubError("network down")
        return _pull(self.pulls[number])

    def for_branch(self, branch: str) -> List[int]:
        self.calls.append(f"branch {branch}")
        if self.down:
            raise HubError("network down")
        return [n for n, p in self.pulls.items() if p["headRefName"] == branch and p["state"] == "OPEN"]

    def arm(self, number: int) -> None:
        self.calls.append(f"arm {number}")
        if self.arm_works:
            self.pulls[number]["autoMergeRequest"] = {"enabledBy": "x"}

    def disarm(self, number: int) -> None:
        self.calls.append(f"disarm {number}")
        if self.disarm_works:
            self.pulls[number]["autoMergeRequest"] = None


def completed(out: str = "", code: int = 0, err: str = "") -> subprocess.CompletedProcess:
    return subprocess.CompletedProcess([], code, out, err)
