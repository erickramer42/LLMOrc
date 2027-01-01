#!/usr/bin/env python3
"""The landing spec's adapter (docs/landing-spec.md): one case on stdin, this repository's decision code run on it with git, gh and the model faked at their edges, one JSON decision on stdout."""

import hashlib
import importlib.util
import json
import os
import subprocess
import sys
import tempfile
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
for _p in (str(ROOT), str(ROOT / "tests"), str(ROOT / "scripts")):
    if _p not in sys.path:
        sys.path.insert(0, _p)

import clean_env  # noqa: E402,F401  # isort: skip
import requests  # noqa: E402

from llmorch import adjudication, agent_client, debate  # noqa: E402
from llmorch.config import MODELS  # noqa: E402
from tasks import dispatch_cap, dispatch_cold, dispatch_end, dispatch_state, pr_arm_approved  # noqa: E402
from tasks.board import Board  # noqa: E402
from tasks.dispatch_budget import Monitor  # noqa: E402

APPROVALS = {adjudication.APPROVED_FOR_MERGE: "approve", adjudication.APPROVED_WITH_OPEN_QUESTIONS: "approve_with_questions"}
PERSON = "person"


class Reply:
    """An Ollama /api/chat answer carrying the case's reply text."""

    def __init__(self, content: str):
        self.text = json.dumps({"message": {"content": content}, "done_reason": "stop"})

    def raise_for_status(self) -> None:
        return None

    def json(self) -> dict:
        return json.loads(self.text)


def _answer(reply):
    """The fake model's answer for one call: a reply object, or the failure the case names."""
    fail = reply.get("fail") if isinstance(reply, dict) else None
    if fail == "timeout":
        raise requests.exceptions.Timeout("read timed out")
    if fail == "refused":
        raise requests.exceptions.ConnectionError("connection refused")
    if fail == "garbled":
        return Reply("the model wrote prose and no JSON")
    if fail == "empty":
        return Reply("")
    return Reply(json.dumps(reply))


def review(state: dict) -> dict:
    """The debate (llmorch/debate.run_debate) on the case's diff, each agent answering every call with its reply."""
    roles = {MODELS["code_reviewer"]: state.get("reviewer"), MODELS["auto_engineer"]: state.get("engineer")}

    def post(url, json=None, **_):  # noqa: A002  # requests.post's own keyword
        return _answer(roles[json["model"]])
    diff = state.get("diff", "")
    with tempfile.TemporaryDirectory() as tmp, mock.patch.object(agent_client.requests, "post", side_effect=post), \
            mock.patch.object(agent_client.time, "sleep"):
        result = debate.run_debate(state.get("proposal", "change"), diff, state.get("context", ""), records_dir=Path(tmp))
        path = Path(result["decision_record_path"])
        rec = json.loads(path.read_text(encoding="utf-8")) if path.is_file() else {}
    rounds = (rec.get("outputs") or {}).get("round_history") or []
    last = (rounds[-1].get("reviewer") or {}) if rounds else {}
    verdict = result["final_verdict"]
    written = ((rec.get("outputs") or {}).get("final_verdict") == verdict
               and (rec.get("inputs") or {}).get("diff_sha256") == (hashlib.sha256(diff.encode("utf-8")).hexdigest() if diff else None)
               and bool((rec.get("metadata") or {}).get("judge_version")))
    blockers = 0 if result.get("agent_failures") else len(last.get("blockers") or [])
    return {"decision": APPROVALS.get(verdict, PERSON), "blockers": blockers, "record": written}


SHA = {"A": "a" * 40, "B": "b" * 40, "D": "d" * 40}


def _sha(name):
    return SHA.get(name, name) if name else ""


def land(state: dict) -> dict:
    """scripts/land.py's check of a branch at the checked sha, with git and gh answering from the case: the branch's head at
    the check and at the land, and the newest CI run at the checked sha."""
    spec = importlib.util.spec_from_file_location("land", ROOT / "scripts" / "land.py")
    lander = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(lander)
    checked, heads = _sha(state["checked"]), [_sha(state["at_check"]), _sha(state.get("at_land", state["at_check"]))]
    pushed, ci = [], state.get("ci", "none")

    def run(args, env=None):
        done = lambda out="", rc=0: subprocess.CompletedProcess(args, rc, out, "")  # noqa: E731
        if args[0] == "gh":
            if ci == "timeout":
                raise subprocess.TimeoutExpired(args, 300)
            if ci == "none":
                return done("[]")
            status, conclusion = ("in_progress", None) if ci == "pending" else ("completed", ci)
            return done(json.dumps([{"databaseId": 1, "status": status, "conclusion": conclusion, "headSha": checked}]))
        cmd = args[1]
        if cmd == "ls-remote":
            at = heads.pop(0) if len(heads) > 1 else heads[0]
            return done(f"{at}\trefs/heads/{args[3].split('refs/heads/')[1]}" if at else "")
        if cmd in ("fetch", "merge-base"):
            return done()
        if cmd == "rev-parse":
            return done(SHA["D"])
        if cmd == "push":
            pushed.append(args[3].split(":")[0])
            return done()
        raise AssertionError(f"unexpected {args}")
    with tempfile.TemporaryDirectory() as tmp:
        projects = Path(tmp) / "projects.json"
        projects.write_text(json.dumps({"projects": {"demo": {"root": ".", "github": "o/demo"}}}), encoding="utf-8")
        board = Board(Path(tmp) / "records" / "tasks", projects)
        with open(os.devnull, "w", encoding="utf-8") as sink, mock.patch("sys.stdout", sink):
            lander.main(["check", "--project", "demo", "--lane", "lane1", "--lane-inbox", "lane1.json", "feat/x", checked],
                        run, lambda: "pulled", lambda inbox, text: "", board, Path(tmp))
    return {"landed": next((k for k, v in SHA.items() if v == pushed[0]), pushed[0]) if pushed else None}


def rounds(state: dict) -> dict:
    """Whether another fix round may start after `fix_rounds` ran, the last `extra` of them asked past the cap by a person:
    tasks/dispatch_cap.reached over that lineage, passed only by a round a person asks for now (`asked`), as
    tasks/dispatch_run.launch passes a `cap_extra` round."""
    records = [dispatch_state.new_record("x", "task", "do x", "m", "high", False, None)]
    for n in range(1, state["fix_rounds"] + 1):
        rec = dispatch_state.new_record("x", "fix", "fix x", "m", "high", False, None, rnd=n)
        rec.update(client_started=True, cap_extra=n > state["fix_rounds"] - state.get("extra", 0))
        records.append(rec)
    capped = dispatch_cap.reached(SimpleNamespace(round_cap=state["cap"]), records, "x")
    return {"another_round": bool(state.get("asked")) or not capped}


def budget(state: dict) -> dict:
    """tasks/dispatch_budget.Monitor.tripped after one assistant message with the case's usage, `minutes` after the start."""
    prices = state.get("prices") or {}
    monitor = Monitor(state.get("budgets") or {}, 0.0, prices)
    usage = {f"{k}_tokens": v for k, v in (state.get("tokens") or {}).items()}
    monitor.feed({"type": "assistant", "message": {"id": "m1", "usage": usage}}, 0.0)
    monitor.last = state.get("minutes", 0) * 60
    trip = monitor.tripped(state.get("minutes", 0) * 60)
    return {"stop": trip.kind if trip else None}


def safety(state: dict) -> dict:
    """Whether pr-watch may arm a pull request on approval with no person (tasks/pr_arm_approved._safety), and the
    dispatcher's settle of an armed safety pull request (tasks/dispatch_end.settle): merge-ready only on the named owner's arm."""
    from dispatch_fakes import FakeHub, good_evidence, make_config, raw_pull
    gh = SimpleNamespace(pull_files=lambda n: None if state.get("files_unreadable") else list(state.get("files", ())))
    cfg = SimpleNamespace(safety_label="safety", safety_globs=tuple(state.get("safety_globs", ("src/safe/**",))))
    pull = {"number": 7, "labels": list(state.get("labels", ()))}
    auto = pr_arm_approved._safety(cfg, gh, pull) == ""
    out = {"auto_arm": auto}
    if "armed_by" in state:
        with tempfile.TemporaryDirectory() as tmp:
            config = make_config(Path(tmp), owner=state.get("owner"))
            intent = "keep the gate closed."
            hub = FakeHub(raw_pull(files=tuple(state.get("files", ())), labels=tuple(state.get("labels", ())),
                                   body=f"Design intent: {intent}", armed=state["armed_by"] or False))
            rec = dispatch_state.new_record("x", "task", "do x", "m", "high", True, None, intent=intent)
            rec.update({"pr": 7, "head": "a" * 40, "lane": "dispatch1", "state": "draft"})
            with mock.patch.object(dispatch_cold, "evidence", return_value=good_evidence()):
                got = dispatch_end.settle(config, hub, rec, hub.view(7), [])
        out["merge_ready"] = got["state"] == "merge-ready"
    return out


DECISIONS = {"review": review, "land": land, "rounds": rounds, "budget": budget, "safety": safety}


def main() -> int:
    case = json.loads(sys.stdin.read())
    decide = DECISIONS.get(case.get("decision"))
    if decide is None:
        print(json.dumps({"error": f"unknown decision {case.get('decision')!r}"}))
        return 2
    print(json.dumps(decide(case.get("state") or {})))
    return 0


if __name__ == "__main__":
    sys.exit(main())
