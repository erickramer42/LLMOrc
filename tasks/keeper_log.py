"""Lumo desktop's log as events for the keeper (ADR-0089); no model."""

import re
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import List, Optional

TOOL, TOOL_FAILED, NOTIFY, START = "tool", "tool_failed", "notify", "start"
NOTIFY_MODULE = "lumo_lib::notifications"
TAIL_BYTES = 262144
LINE = re.compile(r"^\[(\d{4}-\d{2}-\d{2})\]\[(\d{2}:\d{2}:\d{2})\]\[([^\]]+)\]\[(\w+)\] (.*)$")
CALL = re.compile(r"^invoke_tool connector=(\S+) tool=(\S+)\s*$")
FAILED = re.compile(r"^invoke_tool (\S+?)\.(\S+) failed: (.*)$")
STARTING = re.compile(r"^Lumo \S+ starting on ")
TIMEZONES = ("utc", "local")


@dataclass(frozen=True)
class Event:
    ts: datetime
    kind: str
    connector: str = ""
    tool: str = ""
    detail: str = ""


def _stamp(day: str, clock: str, zone: str) -> datetime:
    naive = datetime.strptime(f"{day} {clock}", "%Y-%m-%d %H:%M:%S")
    return naive.replace(tzinfo=timezone.utc) if zone == "utc" else naive.astimezone()


def parse(text: str, notify_module: str = NOTIFY_MODULE, zone: str = "utc") -> List[Event]:
    """The log's tool calls, failed calls, reply-done notifications and app starts, in file order; stamps are read in zone (utc or local) and become aware."""
    if zone not in TIMEZONES:
        raise ValueError(f"log timezone {zone!r} is not one of {TIMEZONES}")
    events = []
    for raw in text.splitlines():
        m = LINE.match(raw)
        if not m:
            continue
        day, clock, module, _level, body = m.groups()
        ts = _stamp(day, clock, zone)
        if module == "lumo_lib::tools::commands":
            call, failed = CALL.match(body), FAILED.match(body)
            if call:
                events.append(Event(ts, TOOL, call.group(1), call.group(2)))
            elif failed:
                events.append(Event(ts, TOOL_FAILED, failed.group(1), failed.group(2), failed.group(3)))
        elif module.startswith(notify_module):
            events.append(Event(ts, NOTIFY, detail=body))
        elif module == "lumo_lib::app" and STARTING.match(body):
            events.append(Event(ts, START, detail=body))
    return events


def tail_text(path: Path, max_bytes: int = TAIL_BYTES) -> str:
    """The log's last max_bytes, cut to whole lines; empty when the file is missing."""
    try:
        with path.open("rb") as handle:
            handle.seek(0, 2)
            size = handle.tell()
            handle.seek(max(0, size - max_bytes))
            data = handle.read()
    except OSError:
        return ""
    text = data.decode("utf-8", errors="replace")
    return text.split("\n", 1)[1] if size > max_bytes and "\n" in text else text


def latest(events: List[Event], *kinds: str) -> Optional[datetime]:
    return max((e.ts for e in events if e.kind in kinds), default=None)
