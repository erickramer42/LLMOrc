"""A job's budget trips, read from its stream events and a clock, and the end of its client's process tree; no model."""

import contextlib
import json
import subprocess
import sys
from typing import Dict, NamedTuple, Optional

REPEAT = 8
USAGE = ("input_tokens", "output_tokens", "cache_read_input_tokens")


class Trip(NamedTuple):
    kind: str
    text: str


def _num(value) -> int:
    return value if isinstance(value, int) and not isinstance(value, bool) else 0


def _blocks(message: dict) -> list:
    content = message.get("content")
    return [b for b in content if isinstance(b, dict)] if isinstance(content, list) else []


class Monitor:
    """Tokens, wall time, a stalled stream, a tool call pending too long and a call repeated, from the events fed to it."""

    def __init__(self, budgets: Dict[str, float], now: float) -> None:
        self.budgets, self.start, self.last = budgets, now, now
        self.by_message: Dict[str, int] = {}
        self.pending: Dict[str, float] = {}
        self.background = 0
        self.signature: Optional[str] = None
        self.repeats = 0

    @property
    def tokens(self) -> int:
        return sum(self.by_message.values())

    def feed(self, event: object, now: float) -> None:
        self.last = now
        if not isinstance(event, dict):
            return
        message = event.get("message") if isinstance(event.get("message"), dict) else {}
        if event.get("type") == "assistant":
            self._assistant(message, now)
        elif event.get("type") == "system" and event.get("subtype") == "background_tasks_changed":
            tasks = event.get("tasks")
            self.background = len(tasks) if isinstance(tasks, list) else 0
        elif event.get("type") == "user":
            for block in _blocks(message):
                if block.get("type") == "tool_result":
                    self.pending.pop(str(block.get("tool_use_id")), None)

    def _assistant(self, message: dict, now: float) -> None:
        usage = message.get("usage") if isinstance(message.get("usage"), dict) else {}
        self.by_message[str(message.get("id") or f"anon{len(self.by_message)}")] = sum(_num(usage.get(k)) for k in USAGE)
        for block in _blocks(message):
            if block.get("type") != "tool_use":
                continue
            self.pending[str(block.get("id"))] = now
            signature = f"{block.get('name')} {json.dumps(block.get('input'), sort_keys=True, default=str)}"
            self.repeats = self.repeats + 1 if signature == self.signature else 1
            self.signature = signature

    def tripped(self, now: float) -> Optional[Trip]:
        """The first budget the stream has passed at this time, or None; the stall timer is idle while a tool call is pending or a background task the client started runs."""
        b = self.budgets
        if b.get("max_tokens") and self.tokens > b["max_tokens"]:
            return Trip("tokens", f"tokens: {self.tokens} is over max_tokens {b['max_tokens']:g}")
        if b.get("max_wall_min") and (now - self.start) / 60 > b["max_wall_min"]:
            return Trip("wall", f"wall: over max_wall_min {b['max_wall_min']:g}")
        if self.repeats >= REPEAT:
            return Trip("repeat", f"repeat: the same tool call {self.repeats} times in a row")
        if self.pending and b.get("max_tool_min") and (now - min(self.pending.values())) / 60 > b["max_tool_min"]:
            return Trip("tool", f"tool: one call pending over max_tool_min {b['max_tool_min']:g}")
        if not self.pending and not self.background and b.get("stall_min") and (now - self.last) / 60 > b["stall_min"]:
            return Trip("stall", f"stall: no stream event for over stall_min {b['stall_min']:g}")
        return None


def kill_tree(proc) -> None:
    """The client and every process it started end now."""
    if sys.platform == "win32":
        subprocess.run(["taskkill", "/PID", str(proc.pid), "/T", "/F"], capture_output=True, check=False)
    with contextlib.suppress(OSError):
        proc.kill()
