"""A job near its wall or token budget is told once, through its deny file, to commit, push and end on a `RESUME:` line; one that does ends stopped on that budget with the line kept, and its one continued round starts from it (ADR-0143)."""

import json
import os
import re
import time
from pathlib import Path
from typing import List, Optional

from tasks import dispatch_deny, dispatch_end, dispatch_job
from tasks.dispatch_budget import PAUSE_MARK
from tasks.dispatch_config import Config
from tasks.dispatch_hub import Hub

RULE = "job-budget-pause"
TOLD = (PAUSE_MARK + " this run is near its {kind} budget and ends soon. This call was refused once so that you read this; "
        "your next call runs. If only the land step is left, finish it as the brief says. Otherwise start nothing new: "
        "commit what you have, push the branch, open no pull request, and end your final message with one line "
        "`RESUME: <what is left to do>`. One more round then continues from that line in this worktree.")
RESUME = re.compile(r"^RESUME:\s*(\S.*)$")
LEFT_CAP = 600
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


def told(event: object) -> bool:
    """Whether a stream event carries a tool result with the pause text: the refusal reached the job itself, not an agent
    it delegated to, whose events name the call that started it."""
    if isinstance(event, dict) and event.get("parent_tool_use_id"):
        return False
    return any(b.get("type") == "tool_result" and PAUSE_MARK in str(b.get("content")) for b in dispatch_job.blocks(event))


class Pause:
    """The one telling of a running job. `arm` adds a rule to the job's deny file that refuses every shell and edit call with
    the text, and `feed` takes the rule out at the first tool result that carries the text, so one call is refused and the
    next runs. `told` is then the budget's kind. A report job, which pushes nothing, is never told."""

    def __init__(self, cfg: Config, rec: dict, deny: Path) -> None:
        self.cfg, self.rec, self.deny = cfg, rec, deny
        self.kind: Optional[str] = None
        self.armed = False
        self.told: Optional[str] = None

    def _write(self, extra: List[dict]) -> bool:
        rec = self.rec
        try:
            rules = dispatch_deny.merged(self.cfg, bool(rec.get("safety")), bool(rec.get("report")), bool(rec.get("batch")))["rules"]
            _replace(self.deny, json.dumps({"rules": [*rules, *extra]}, indent=1))
        except (OSError, ValueError):
            return False
        return True

    def arm(self, kind: str) -> None:
        if self.kind or self.rec.get("report"):
            return
        self.kind = kind
        self.armed = self._write([{"id": RULE, "tools": ["shell", "edit"], "match": "(?s)^", "message": TOLD.format(kind=kind)}])

    def feed(self, event: object) -> None:
        if not self.armed or not told(event):
            return
        self.told = self.kind
        self.armed = not self._write([])


def left(log: Path) -> Optional[str]:
    """What follows `RESUME:` when that is the last line of the client's final message, cut to LEFT_CAP; else None."""
    message = dispatch_job.final(log)
    found = RESUME.match(message[-1].strip()) if message else None
    return found.group(1).strip()[:LEFT_CAP] if found else None


def ended(hub: Hub, rec: dict, kind: str, note: str, pushed: Optional[str]) -> dict:
    """The record's change when a told job ended on its `RESUME:` line: stopped on that budget with the line kept for the
    continued round, the head it pushed, and the pull request its branch has."""
    found = dispatch_end.end_check(hub, rec) if rec["kind"] == "task" else {}
    out = {"state": "stopped", "stop": kind, "paused": True, "resume_note": note, "note": f"paused near its {kind} budget; left: {note}"}
    out.update({k: found[k] for k in ("pr", "head") if found.get(k)})
    if pushed:
        out["head"] = pushed
    return out
