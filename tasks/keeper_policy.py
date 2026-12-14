"""The Lumo keeper's decision: one pure function from a snapshot to at most one action (ADR-0089); no model, no clock, no I/O."""

import re
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from typing import Dict, List, Optional, Set, Tuple

from tasks import keeper_log

HOLD, RELAUNCH, START_WORKER, CONTINUE, NEW_CHAT = "hold", "relaunch", "start_worker", "continue", "new_chat"
RUNNING, NO_PORT, GONE = "running", "no_debug_port", "gone"
IDLE = "idle"


@dataclass(frozen=True)
class Policy:
    idle_minutes: float = 3
    stall_minutes: float = 10
    max_nudges: int = 3
    min_gap_seconds: float = 90
    settle_seconds: float = 3
    max_per_hour: int = 12
    start_line: str = "/task-board-worker"
    default_line: str = "Continue the task. Read what you need with your tools and answer it with submit_result."
    classes: Tuple[Tuple[str, str, str], ...] = (
        ("ask", r"(?i)(shall i|should i|do you want|would you like|want me to|let me know)",
         "Yes. Continue the task as written and submit_result when it is read."),
        ("blocked", r"(?i)(not approved|access denied|cannot|can't|unable to|failed)",
         "Try the other tools you have, or submit_result with what you could read and say what you could not."),
        ("done", r"(?i)(submitted|submit_result|finished|complete)",
         "Check the task with list_tasks. If it is still claimed by you, submit_result; else /task-board-worker."),
    )


@dataclass(frozen=True)
class Claim:
    task_id: str
    claimed: datetime


@dataclass(frozen=True)
class Snapshot:
    now: datetime
    app: str
    events: List[keeper_log.Event]
    generating: Optional[bool] = None
    reply_text: str = ""
    claim: Optional[Claim] = None
    killed: bool = False
    actions: List[datetime] = field(default_factory=list)
    nudges: Dict[str, Tuple[int, datetime]] = field(default_factory=dict)
    abandoned: Set[str] = field(default_factory=set)
    last_action: str = ""
    quiet_since: Optional[datetime] = None
    claimable: Optional[bool] = None


@dataclass(frozen=True)
class Decision:
    action: str
    reason: str
    key: str = ""
    line: str = ""
    count: int = 0
    release: str = ""
    reply_class: str = ""


def classify(text: str, policy: Policy) -> Tuple[str, str]:
    """The first class whose pattern matches the reply's last 600 characters, with its fixed line."""
    tail = text[-600:]
    for name, pattern, line in policy.classes:
        if re.search(pattern, tail):
            return name, line
    return "default", policy.default_line


def _hold(reason: str) -> Decision:
    return Decision(HOLD, reason)


def _held_claim(s: Snapshot) -> Optional[Claim]:
    return s.claim if s.claim and s.claim.task_id not in s.abandoned else None


def decide(s: Snapshot, p: Policy) -> Decision:
    if s.killed:
        return _hold("kill-switch")
    recent = [a for a in s.actions if s.now - a < timedelta(hours=1)]
    if len(recent) >= p.max_per_hour:
        return _hold("hourly-cap")
    if recent and s.now - max(recent) < timedelta(seconds=p.min_gap_seconds):
        return _hold("min-gap")
    if s.app == GONE:
        return Decision(RELAUNCH, "app-gone")
    if s.app == NO_PORT:
        return _hold("app-without-debug-port")
    if s.generating:
        return _hold("generating")
    if s.generating is False and (s.quiet_since is None or s.now - s.quiet_since < timedelta(seconds=p.settle_seconds)):
        return _hold("not-settled")
    last_tool = keeper_log.latest(s.events, keeper_log.TOOL, keeper_log.TOOL_FAILED)
    last_done = keeper_log.latest(s.events, keeper_log.NOTIFY)
    if s.generating is None and not (last_done and (last_tool is None or last_done >= last_tool)):
        return _hold("reply-not-finished")
    claim = _held_claim(s)
    key = claim.task_id if claim else IDLE
    count, last = s.nudges.get(key, (0, None))
    if last is not None and last_tool is not None and last_tool > last:
        count = 0
    wait = 0 if s.last_action == NEW_CHAT else (p.stall_minutes if claim else p.idle_minutes)
    marks = [t for t in (last_tool, last, keeper_log.latest(s.events, keeper_log.START),
                         claim.claimed if claim else None) if t]
    if marks and s.now - max(marks) < timedelta(minutes=wait):
        return _hold("waiting")
    if count >= p.max_nudges:
        return Decision(NEW_CHAT, "no-progress", key=key, release=claim.task_id if claim else "")
    if not claim:
        if s.claimable is False:
            return _hold("board-empty")
        return Decision(START_WORKER, "idle", key=key, line=p.start_line, count=count + 1)
    name, line = classify(s.reply_text, p)
    return Decision(CONTINUE, "stalled", key=key, line=line, count=count + 1, reply_class=name)
