"""A job near its wall or token budget, or, in a project that sets `cost_pause`, at 80 percent of max_cost_usd by the estimated spend, is told once, through its deny file, to commit, push and end on a `RESUME:` line; one that does ends stopped on that budget with the line kept, and a wall or token stop's one continued round starts from it (ADR-0143)."""

import json
import os
import re
import subprocess
import time
from pathlib import Path
from typing import Callable, Dict, List, Optional

from plugin.hooks.deny_rules import GROUPS
from tasks import client_adapter, dispatch_deny, dispatch_end, dispatch_job
from tasks.dispatch_budget import PAUSE_MARK
from tasks.dispatch_config import Config
from tasks.dispatch_hub import Hub, HubError

RULE = "job-budget-pause"
TOLD = (PAUSE_MARK + " this run is near its {kind} budget and ends soon. This call was refused once so that you read this; "
        "your next call runs. If only the land step is left, finish it as the brief says. Otherwise start nothing new: "
        "commit what you have, push the branch, open no pull request, and end your final message with one line "
        "`RESUME: <what is left to do>`. One more round then continues from that line in this worktree.")
COST_TOLD = (PAUSE_MARK + " this run has spent 80 percent of its cost budget (max_cost_usd, by the estimated spend) and ends soon. "
             "This call was refused once so that you read this; your next call runs. If only the land step is left, finish it as the "
             "brief says. Otherwise start nothing new: commit what you have, push the branch, {land}and end your final message with one "
             "line `RESUME: <what is left to do>`. The run ends there, and a person decides whether another round goes on from that line.")
COST_PUSH = "open no pull request (one is open), "
COST_OPEN = ("and, since your branch has no open pull request, do the brief's land step for it as a draft (a batch or safety job writes its "
             "body file instead, and the runner opens the draft) with what is left to do in its body, ")
FRESH_TOLD = (PAUSE_MARK + " this run has gone on long enough that a fresh context is cheaper than this one (dispatch.fresh_context). "
              "This call was refused once so that you read this; your next call runs. If only the land step is left, finish it as the "
              "brief says. Otherwise start nothing new: commit what you have, push the branch, open no pull request, and end your "
              "final message with one line `RESUME: <done: ...; left: ...; open: ...>`, at most 2000 characters, since the next round "
              "starts in a fresh context with nothing but that line and this worktree. Say what is done, what is left, and every "
              "piece of open work, each with how to find it: a pull request, a CI waiter, a background run, a question to a person, "
              "a decision made and why. Drop none. The dispatcher starts that round by itself.")
RESUME = re.compile(r"^RESUME:\s*(\S.*)$")
LEFT_CAP = 600
FRESH_CAP = 2000
REFUSABLE = (*GROUPS["shell"], *GROUPS["edit"])
REPLACE_TRIES = 20
REPLACE_WAIT_S = 0.05


def _replace(path: Path, text: str) -> None:
    tmp = path.with_suffix(f".{os.getpid()}.tmp")
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp.write_text(text, encoding="utf-8")
    for attempt in range(REPLACE_TRIES):
        try:
            os.replace(tmp, path)
            return
        except PermissionError:
            if attempt == REPLACE_TRIES - 1:
                raise
            time.sleep(REPLACE_WAIT_S)


def told(cfg: Config, event: object, calls: Dict[str, str]) -> bool:
    """Whether a stream event carries the refusal of a shell or edit call (calls: the job's tool call ids to their tool
    names) with the pause text: the refusal reached the job itself, not an agent it delegated to, whose events name the call
    that started it; a read of a file that holds the text is no refusal."""
    if isinstance(event, dict) and event.get("parent_tool_use_id"):
        return False
    return any(b.get("type") == "tool_result" and b.get("is_error") and calls.get(str(b.get("tool_use_id"))) in REFUSABLE
               and PAUSE_MARK in str(b.get("content")) for b in client_adapter.of(cfg).blocks(event))


class Pause:
    """The one telling of a running job (a `fresh` one, which the job may go on past, does not use it up: a budget kind arms again). `arm` adds a rule to the job's deny file that refuses every shell and edit call with
    the text, and `feed` takes the rule out at the first tool result that carries the text, so one call is refused and the
    next runs. `told` is then the budget's kind. A report job, which pushes nothing, is never told."""

    def __init__(self, cfg: Config, rec: dict, deny: Path, hub: Optional[Hub] = None) -> None:
        self.cfg, self.rec, self.deny, self.hub = cfg, rec, deny, hub
        self.kind: Optional[str] = None
        self.armed = False
        self.told: Optional[str] = None
        self.calls: Dict[str, str] = {}

    def _write(self, extra: List[dict]) -> bool:
        rec = self.rec
        try:
            rules = dispatch_deny.merged(self.cfg, bool(rec.get("safety")), bool(rec.get("report")), bool(rec.get("batch")),
                                  rec.get("branch") or "")["rules"]
            _replace(self.deny, json.dumps({"rules": [*rules, *extra]}, indent=1))
        except (OSError, ValueError):
            return False
        return True

    def _open(self) -> bool:
        """Whether the job's branch has an open pull request: the record's own, else the branch's on GitHub (an unread answer counts as none)."""
        if self.rec.get("pr"):
            return True
        try:
            return bool(self.hub and self.hub.for_branch(self.rec["branch"]))
        except HubError:
            return False

    def text(self, kind: str) -> str:
        """The refusal's text: the cost telling adds the draft pull request to the push when the branch has none open."""
        if kind == "cost":
            return COST_TOLD.format(land=COST_PUSH if self._open() else COST_OPEN)
        if kind == "fresh":
            return FRESH_TOLD
        return TOLD.format(kind=kind)

    def arm(self, kind: str) -> None:
        if self.rec.get("report") or (self.kind and not (self.kind == "fresh" and kind != "fresh")):
            return
        self.kind = kind
        self.armed = self._write([{"id": RULE, "tools": ["shell", "edit"], "match": "(?s)^", "message": self.text(kind)}])

    def feed(self, event: object) -> None:
        for block in client_adapter.of(self.cfg).blocks(event):
            if block.get("type") == "tool_use":
                self.calls[str(block.get("id"))] = str(block.get("name"))
        if not self.armed or not told(self.cfg, event, self.calls):
            return
        self.told = self.kind
        self.armed = not self._write([])


def fresh_for(cfg: Config, rec: dict, records: List[dict]) -> Optional[object]:
    """The project's `fresh_context` while the item has handovers left (at most `max` rounds of it ended on one), else None: the
    key absent, or the item's bound spent, is off; a report job, which pushes nothing, has none, nor has a safety job with a
    pull request or an adopted one, which the dispatcher would not continue (`dispatch_retry._budget_fix`) and `resume` refuses."""
    if not cfg.fresh_context or rec.get("report") or (rec.get("pr") and (rec.get("safety") or rec.get("adopted"))):
        return None
    done = {r["round"] for r in records if r["item"] == rec["item"] and r.get("stop") == "fresh" and r.get("paused")}
    return cfg.fresh_context if len(done) < cfg.fresh_context.max else None


def continues(rec: dict) -> bool:
    """Whether the record is a fresh-context handover the dispatcher continues by itself (`dispatch_retry.paused`: a task with no
    pull request, or a non-safety, unadopted one with a pull request, its worktree still there): its next round starts with no
    word to anyone, so the handover's own report is not sent."""
    mine = rec["kind"] == "task" and not rec.get("pr") or bool(rec.get("pr")) and not rec["safety"] and not rec.get("adopted")
    return (rec["state"] == "stopped" and rec.get("stop") == "fresh" and bool(rec.get("paused")) and not rec.get("trunk_moved")
            and not rec.get("unstarted")
            and mine and bool(rec.get("worktree")) and Path(rec["worktree"]).is_dir())


def left(cfg: Config, log: Path, kind: Optional[str] = None) -> Optional[str]:
    """What follows the last `RESUME:` line of the client's final message, wherever it stands in it (a report line such as
    `Reported to ...` may follow it), cut to LEFT_CAP (a fresh-context handover's, which carries the whole state, to
    FRESH_CAP); else None."""
    found = [hit for hit in (RESUME.match(line.strip()) for line in dispatch_job.final(cfg, log)) if hit]
    return found[-1].group(1).strip()[:FRESH_CAP if kind == "fresh" else LEFT_CAP] if found else None


def ended(hub: Hub, rec: dict, kind: str, note: str, pushed: Optional[str], cfg: Optional[Config] = None,
          run: Callable = subprocess.run) -> dict:
    """The record's change when a told job ended on its `RESUME:` line: stopped on that budget with the line kept for the
    continued round, the head it pushed, and the pull request its branch has. A safety job told on cost that pushed and left
    its body file has the runner open its labeled draft from it first, as a normal finish does (its land step only writes the
    file); a draft that cannot be opened is that job's block, with the line kept."""
    if (kind == "cost" and cfg is not None and pushed and rec["kind"] == "task" and rec.get("safety") and not rec.get("pr")
            and (Path(rec.get("worktree") or "") / dispatch_job.BODY_FILE).is_file()):
        blocked = dispatch_end.open_safety(cfg, hub, rec, run)
        if blocked:
            return {**blocked, "head": pushed, "resume_note": note}
    found = dispatch_end.end_check(hub, rec) if rec["kind"] == "task" else {}
    out = {"state": "stopped", "stop": kind, "paused": True, "resume_note": note, "note": f"paused near its {kind} budget; left: {note}"}
    if kind == "fresh":
        out["note"] = f"handed over to a fresh round; left: {note}"
    out.update({k: found[k] for k in ("pr", "head") if found.get(k)})
    if pushed:
        out["head"] = pushed
    return out
