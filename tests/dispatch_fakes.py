"""Shared fakes for the dispatcher tests: a GitHub with pull requests as data and a config in a temp folder."""

import io
import json
import subprocess
import unittest
from pathlib import Path
from typing import Dict, List, Optional
from unittest import mock

from tasks import dispatch_acts
from tasks.dispatch_cold import Evidence
from tasks.dispatch_config import Config
from tasks.dispatch_hub import HubError, _pull, _pull_text


def make_config(root: Path, **kw) -> Config:
    base = dict(project="demo", repo=root / "repo", github="o/demo", state_dir=root / "state",
                worktree_root=root / "trees", safety_globs=("src/safe/**",), safety_label="safety",
                role_env="DEMO_ROLE", report_to="lane1", client="agent",
                settings_flag="--settings", coordinated=True)
    base.update(kw)
    return Config(**base)


BEGUN, ARMED_AT, PERSON_AT = "2026-12-23T00:00:00Z", "2026-12-24T00:00:00Z", "2026-12-24T12:00:00Z"


def raw_pull(number=7, head="a" * 40, draft=False, armed=False, files=("src/a.py",), labels=(), body="",
             state="OPEN", mergeable="MERGEABLE", review="", rollup=None, branch="dispatch/x", author="job", base="main") -> dict:
    ok = [{"status": "COMPLETED", "conclusion": "SUCCESS"}] if rollup is None else rollup
    return {"number": number, "state": state, "isDraft": draft, "headRefOid": head, "headRefName": branch,
            "files": [{"path": f} for f in files], "labels": [{"name": n} for n in labels], "body": body,
            "autoMergeRequest": {"enabledBy": {"login": armed if isinstance(armed, str) else "x"}, "enabledAt": PERSON_AT} if armed else None,
            "mergeable": mergeable,
            "reviewDecision": review, "statusCheckRollup": ok, "author": {"login": author}, "baseRefName": base}


class FakeHub:
    """Pull requests by number; arm and disarm are recorded in order with the other calls."""

    def __init__(self, *pulls: dict, arm_works: bool = True, disarm_works: bool = True):
        self.pulls: Dict[int, dict] = {p["number"]: p for p in pulls}
        self.calls: List[str] = []
        self.titles: List[str] = []
        self.methods: List[str] = []
        self.arm_works, self.disarm_works = arm_works, disarm_works
        self.down = False
        self.close_fails = False
        self.commit_lists: Dict[int, list] = {}
        self.create_fails, self.label_works, self.head = False, True, "a" * 40
        self.text_check = False
        self.base_works, self.base_error = True, ""
        self.person: Dict[int, List[dict]] = {}
        self.changes: Dict[int, List[str]] = {}
        self.readied: Dict[int, list] = {}
        self.acts: List[dict] = []

        self.bad: List[int] = []

    def own(self) -> dispatch_acts.Acts:
        if self.down:
            raise HubError("network down")
        return dispatch_acts.Acts(self.acts, self.bad, since=dispatch_acts._at(BEGUN))

    def _note(self, number: int, action: str, ref=None) -> None:
        """An arm note also confirms GitHub's arm time when the pull request shows one, as Hub.arm reads it back."""
        mark = f"{action}-{len(self.acts)}"
        self.acts.append({"pr": number, "head": None, "action": action, "utc": ARMED_AT, "id": mark, "ref": ref})
        at = (self.pulls.get(number, {}).get("autoMergeRequest") or {}).get("enabledAt")
        if action == "arm" and at:
            self.acts.append({"pr": number, "head": None, "action": "confirm", "utc": ARMED_AT, "id": f"confirm-{len(self.acts)}",
                              "ref": mark, "at": at})

    def readied_by(self, number: int) -> list:
        if self.down:
            raise HubError("network down")
        return [w if isinstance(w, tuple) else (w, None) for w in self.readied.get(number, [])]

    def change_heads(self, number: int) -> List[str]:
        if self.down:
            raise HubError("network down")
        return self.changes.get(number, [])

    def person_reviews(self, number: int, login: str, head: str) -> List[dict]:
        if self.down:
            raise HubError("network down")
        return [r for r in self.person.get(number, []) if r.get("head", head) == head]

    def view(self, number: int):
        self.calls.append(f"view {number}")
        if self.down:
            raise HubError("network down")
        if number not in self.pulls:
            raise HubError(f"gh pr view failed: no pull request #{number}")
        return _pull(self.pulls[number])

    def commits(self, number: int) -> list:
        self.calls.append(f"commits {number}")
        if self.down:
            raise HubError("network down")
        return self.commit_lists.get(number, [])

    def open_pulls(self, base: Optional[str] = None) -> List[dict]:
        self.calls.append("open pulls")
        if self.down:
            raise HubError("network down")
        return [{"number": n, "branch": p["headRefName"], "files": [f["path"] for f in p["files"]]}
                for n, p in self.pulls.items() if p["state"] == "OPEN"]

    def for_branch(self, branch: str) -> List[int]:
        self.calls.append(f"branch {branch}")
        if self.down:
            raise HubError("network down")
        return [n for n, p in self.pulls.items() if p["headRefName"] == branch and p["state"] == "OPEN"]

    def close(self, number: int, comment: str) -> None:
        self.calls.append(f"close {number}: {comment}")
        if self.close_fails:
            raise HubError("gh pr close failed: refused")
        self.pulls[number]["state"] = "CLOSED"

    def arm(self, number: int, method: str = "merge", head=None) -> None:
        self.calls.append(f"arm {number}")
        self.methods.append(method)
        if self.arm_works:
            self.pulls[number]["autoMergeRequest"] = {"enabledBy": {"login": "x"}, "enabledAt": ARMED_AT}
        self._note(number, "arm")

    def create(self, branch: str, title: str, body: str, base: str, labels: List[str]) -> int:
        self.calls.append(f"create {branch}")
        if self.text_check:
            _pull_text(f"the pull request for {branch}", title, body)
        self.titles.append(title)
        if self.create_fails:
            raise HubError("gh pr create failed: refused")
        number = max(self.pulls, default=0) + 1
        self.pulls[number] = raw_pull(number=number, head=self.head, draft=True, labels=labels, body=body, branch=branch)
        self._note(number, "create")
        return number

    def label(self, number: int, name: str) -> None:
        self.calls.append(f"label {number} {name}")
        if self.label_works:
            self.pulls[number]["labels"].append({"name": name})

    def edit_body(self, number: int, body: str) -> None:
        self.calls.append(f"body {number}")
        if self.text_check:
            _pull_text(f"the body of #{number}", None, body)
        self.pulls[number]["body"] = body

    def set_base(self, number: int, base: str) -> None:
        self.calls.append(f"base {number} {base}")
        if self.base_error:
            raise HubError(f"gh pr edit failed: {self.base_error}")
        if self.base_works:
            self.pulls[number]["baseRefName"] = base

    def draft(self, number: int) -> None:
        self.calls.append(f"draft {number}")
        self.pulls[number]["isDraft"] = True

    def disarm(self, number: int) -> None:
        self.calls.append(f"disarm {number}")
        if self.disarm_works:
            self.pulls[number]["autoMergeRequest"] = None
            arms = dispatch_acts.live_arms(self.acts, number)
            self._note(number, "disarm", arms[-1]["id"] if arms else None)


class Sink:
    """A client's stdin that keeps what was written."""

    def __init__(self):
        self.data = b""
        self.closed = False

    def write(self, data: bytes) -> None:
        self.data += data

    def close(self) -> None:
        self.closed = True


class FakeClient:
    """A client process: its stream as lines, its exit code, and whether it was killed."""

    def __init__(self, events=(), code: int = 0, pid: int = 555):
        self.pid, self.returncode, self.killed = pid, code, False
        self.stdout = io.BytesIO(b"".join(json.dumps(e).encode() + b"\n" for e in events))
        self.stdin = Sink()

    def wait(self, *a, **k) -> int:
        return self.returncode

    def poll(self) -> None:
        return None

    def kill(self) -> None:
        self.killed = True


ALL_MODELS = {f"m-{name}-5": {} for name in ("opus", "sonnet", "haiku", "fable")}


def result(tokens_in: int = 100, tokens_out: int = 20, cost: float = 0.4, models: Optional[dict] = None) -> dict:
    """A stream's result event; it lists every model a job may ask for unless `models` names what ran."""
    return {"type": "result", "total_cost_usd": cost, "usage": {"input_tokens": tokens_in, "output_tokens": tokens_out},
            "modelUsage": ALL_MODELS if models is None else models}


def assistant(msg_id: str, tokens: int = 10, tool=None, args=None, call_id=None) -> dict:
    blocks = [{"type": "tool_use", "id": call_id or msg_id + "t", "name": tool, "input": args or {}}] if tool else []
    return {"type": "assistant", "message": {"id": msg_id, "usage": {"output_tokens": tokens}, "content": blocks}}


def tool_done(call_id: str) -> dict:
    return {"type": "user", "message": {"content": [{"type": "tool_result", "tool_use_id": call_id}]}}


def completed(out: str = "", code: int = 0, err: str = "") -> subprocess.CompletedProcess:
    return subprocess.CompletedProcess([], code, out, err)


def with_hooks(run, folder: Path):
    """The fake git run, answering the push guard's read of the repository's hooks folder with the folder."""
    def answer(args, *rest, **kw):
        return completed(str(folder)) if "--git-path" in args else run(args, *rest, **kw)
    return answer


def good_evidence(**kw):
    """pr-watch's labeled full read by a pool worker, posted as an approval at the default head."""
    base = dict(head="a" * 40, labels=["safety"], read="full", event="APPROVE", clean_draft=False, done=True, in_part=[],
                worker="havne-sub-pool-1", model="pool-model-1", pool="havne-sub-pool-", shadow=["tribunal*", "stdio*"],
                for_owner=0)
    base.update(kw)
    return Evidence(**base)


def unguarded() -> None:
    """A test module's run_job calls with the push guard's worktree setup left out, for a module whose trees are fakes;
    tests/test_dispatch_push_guard.py runs the setup on real git and pins that its failure starts no client."""
    patcher = mock.patch("tasks.dispatch_env.guard")
    patcher.start()
    unittest.addModuleCleanup(patcher.stop)
