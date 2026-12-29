"""The Lumo keeper's decision: one pure function from a snapshot to at most one action (ADR-0089); no model, no clock, no I/O."""

import re
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from typing import Dict, List, Optional, Set, Tuple

from tasks import keeper_log

HOLD, RELAUNCH, START_WORKER, CONTINUE, NEW_CHAT, RETRY = "hold", "relaunch", "start_worker", "continue", "new_chat", "retry"
RUNNING, NO_PORT, GONE, UNKNOWN = "running", "no_debug_port", "gone", "unknown"
IDLE = "idle"
FRESH_CHAT = "fresh-chat"
LIMITED = "limited"


@dataclass(frozen=True)
class Policy:
    idle_minutes: float = 3
    stall_minutes: float = 10
    max_nudges: int = 3
    min_gap_seconds: float = 90
    settle_seconds: float = 3
    max_per_hour: int = 12
    start_line: str = "/task-board-worker"
    limit_pattern: str = r"(?i)too many requests"
    backoff_start_minutes: float = 15
    backoff_cap_minutes: float = 240
    backoff_starts: int = 6
    new_chat_before_start: bool = False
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
class Backoff:
    level: int
    at: datetime
    retried: Optional[datetime] = None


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
    page_text: str = ""
    limit: Optional[Backoff] = None
    starts: Optional[Tuple[int, datetime]] = None
    notice: Optional[str] = None
    retry: bool = False


@dataclass(frozen=True)
class Decision:
    action: str
    reason: str
    key: str = ""
    line: str = ""
    count: int = 0
    release: str = ""
    reply_class: str = ""
    starts: int = 0


def classify(text: str, policy: Policy) -> Tuple[str, str]:
    """The first class whose pattern matches the reply's last 600 characters, with its fixed line."""
    tail = text[-600:]
    if re.search(policy.limit_pattern, tail):
        return LIMITED, ""
    for name, pattern, line in policy.classes:
        if re.search(pattern, tail):
            return name, line
    return "default", policy.default_line


def _hold(reason: str) -> Decision:
    return Decision(HOLD, reason)


def _wait(p: Policy, level: int) -> timedelta:
    return timedelta(minutes=min(p.backoff_cap_minutes, p.backoff_start_minutes * 2 ** max(level - 1, 0)))


def fresh_notice(s: Snapshot, p: Policy) -> bool:
    """A limit notice that belongs to the newest request: the notice is up, the newest message is an unanswered user message, and the page has been quiet for the settle time; a notice left over from an earlier request does not count."""
    if not re.search(p.limit_pattern, s.notice or ""):
        return False
    return s.generating is None or (s.quiet_since is not None and s.now - s.quiet_since >= timedelta(seconds=p.settle_seconds))


def _limited(s: Snapshot, p: Policy) -> bool:
    return classify(s.page_text, p)[0] == LIMITED if s.notice is None else fresh_notice(s, p)


def limit_state(s: Snapshot, p: Policy) -> Optional[Backoff]:
    """The rate-limit backoff after this read: a fresh notice opens it, a fresh notice after a retry deepens it, a tool call or a reply finished after the retry ends it; a streaming read changes nothing."""
    last_tool = keeper_log.latest(s.events, keeper_log.TOOL, keeper_log.TOOL_FAILED)
    b = s.limit
    if b and last_tool and last_tool > b.at:
        b = None
    if s.generating:
        return b
    if _limited(s, p):
        if b is None:
            return Backoff(1, s.now)
        return Backoff(b.level + 1, s.now) if b.retried else b
    if b and b.retried:
        done = keeper_log.latest(s.events, keeper_log.NOTIFY)
        return None if done and done > b.retried else b
    return b


def fruitless_starts(s: Snapshot) -> int:
    """Start lines typed since the last tool call."""
    if s.starts is None:
        return 0
    last_tool = keeper_log.latest(s.events, keeper_log.TOOL, keeper_log.TOOL_FAILED)
    return 0 if last_tool and last_tool > s.starts[1] else s.starts[0]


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
    if s.app == UNKNOWN:
        return _hold("app-unknown")
    if s.generating:
        return _hold("generating")
    backoff = limit_state(s, p)
    if backoff and s.now - backoff.at < _wait(p, backoff.level):
        return _hold("rate-limited")
    if backoff and s.retry and s.notice is not None and fresh_notice(s, p):
        return Decision(RETRY, "rate-limit-over")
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
    fruitless = fruitless_starts(s)
    if not claim and s.starts and fruitless >= p.backoff_starts:
        if s.now - s.starts[1] < _wait(p, fruitless - p.backoff_starts + 1):
            return _hold("start-backoff")
    if count >= p.max_nudges:
        return Decision(NEW_CHAT, "no-progress", key=key, release=claim.task_id if claim else "")
    if not claim:
        if s.claimable is False:
            return _hold("board-empty")
        if p.new_chat_before_start and s.last_action != NEW_CHAT:
            return Decision(NEW_CHAT, FRESH_CHAT, key=key)
        return Decision(START_WORKER, "idle", key=key, line=p.start_line, count=count + 1, starts=fruitless + 1)
    name, line = classify(s.reply_text, p)
    return Decision(CONTINUE, "stalled", key=key, line=line, count=count + 1, reply_class=name)
