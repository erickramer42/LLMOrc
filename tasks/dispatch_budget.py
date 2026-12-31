"""A job's budget trips, read from its stream events and a clock, and the end of its client's process tree; no model."""

import contextlib
import json
import os
import signal
import subprocess
import sys
from typing import Callable, Dict, NamedTuple, Optional

from tasks.client_adapter import CACHE_READ, PRICED, USAGE

PR_SET_PDEATHSIG = 1
KILL = getattr(signal, "SIGKILL", 9)
REPEAT = 8
PUSH_LEAD_MIN = 3.0
PAUSE_SHARE = 0.9
COST_PAUSE_SHARE = 0.8
PAUSE_LEAD_MIN = 5.0
PAUSE_MARK = "budget pause:"
TOOL_WAIT_MIN = 120.0
CONTEXT = ("input_tokens", "cache_creation_input_tokens", CACHE_READ)
SUBAGENT_TOOLS = ("Task", "Agent")


PERSON = "person"
SWITCH_BY = "stop-writes"
SWITCH_NOTE = "stopped by the stop-writes switch: "


class Trip(NamedTuple):
    kind: str
    text: str
    call: str = ""


def switch_trip(why: str) -> Trip:
    """The stop of a job whose project's stop-writes switch came on: a person's stop, so it spends no retry (ADR-0103)."""
    return Trip(PERSON, SWITCH_NOTE + why)


def _num(value) -> int:
    return value if isinstance(value, int) and not isinstance(value, bool) else 0


def price_of(prices, model: str) -> Dict[str, float]:
    """The per-million-token prices of the first model class whose name the model's name contains, or none."""
    name = (model or "").lower()
    for label, table in prices:
        if label in name:
            return dict(table)
    return {}


def _blocks(message: dict) -> list:
    content = message.get("content")
    return [b for b in content if isinstance(b, dict)] if isinstance(content, list) else []


class Monitor:
    """Tokens, wall time, a stalled stream, a tool call pending too long and a call repeated, from the events fed to it."""

    def __init__(self, budgets: Dict[str, float], now: float, prices: Optional[Dict[str, float]] = None, cost_pause: bool = False,
                 fresh=None) -> None:
        self.budgets, self.start, self.last, self.prices, self.cost_pause = budgets, now, now, prices or {}, cost_pause
        self.fresh = fresh
        self.turns: set = set()
        self.context = 0
        self.by_message: Dict[str, Dict[str, int]] = {}
        self.pending: Dict[str, float] = {}
        self.pending_idle: Dict[str, float] = {}
        self.pending_kinds: Dict[str, Dict[str, float]] = {}
        self.calls: Dict[str, str] = {}
        self.delegated: set = set()
        self.waits: Dict[str, float] = {}
        self.wait_kind: Optional[str] = None
        self.wait_since = 0.0
        self.background = 0
        self.signature: Optional[str] = None
        self.repeats = 0
        self.pushed = False
        self.paused = False
        self.freshed = False

    def observe(self, now: float, kind: Optional[str]) -> None:
        """What the job's pending call waits on at this time: `slot`, `memory`, `test` or None; the time spent in either is kept apart from work."""
        if kind == self.wait_kind:
            return
        if self.wait_kind:
            self.waits[self.wait_kind] = self.waits.get(self.wait_kind, 0.0) + now - self.wait_since
        self.wait_kind, self.wait_since = kind, now

    def idle(self, now: float) -> float:
        """Seconds spent waiting on the build slot or the memory floor so far, the wait in progress included."""
        return sum(self.waits.values()) + (now - self.wait_since if self.wait_kind else 0.0)

    def _waited(self, now: float) -> Dict[str, float]:
        """Seconds waited per kind, the wait in progress included."""
        out = dict(self.waits)
        if self.wait_kind:
            out[self.wait_kind] = out.get(self.wait_kind, 0.0) + now - self.wait_since
        return out

    def waited_min(self, now: float) -> Dict[str, float]:
        """Minutes waited per kind, the wait in progress included."""
        return {k: round(v / 60, 1) for k, v in self._waited(now).items() if v > 0}

    def _sum(self, keys) -> int:
        return sum(m.get(k, 0) for m in self.by_message.values() for k in keys)

    @property
    def tokens(self) -> int:
        """Input, output and cache creation tokens; the cache reads are counted apart."""
        return self._sum(USAGE)

    @property
    def cache_read(self) -> int:
        return self._sum((CACHE_READ,))

    @property
    def cost_est(self) -> Optional[float]:
        """The stream's cost at the model's per-million-token prices, cache reads included; None without prices."""
        if not self.prices:
            return None
        return sum(self._sum((key,)) * self.prices.get(kind, 0.0) for kind, key in PRICED.items()) / 1_000_000

    def feed(self, event: object, now: float) -> None:
        self.last = now
        if not isinstance(event, dict):
            return
        message = event.get("message") if isinstance(event.get("message"), dict) else {}
        if event.get("type") == "assistant":
            self._assistant(message, now, bool(event.get("parent_tool_use_id")))
        elif event.get("type") == "system" and event.get("subtype") == "background_tasks_changed":
            tasks = event.get("tasks")
            self.background = len(tasks) if isinstance(tasks, list) else 0
        elif event.get("type") == "user":
            for block in _blocks(message):
                if block.get("type") == "tool_result":
                    self.pending.pop(str(block.get("tool_use_id")), None)
                    self.pending_idle.pop(str(block.get("tool_use_id")), None)
                    self.pending_kinds.pop(str(block.get("tool_use_id")), None)
                    self.calls.pop(str(block.get("tool_use_id")), None)
            if not self.pending:
                self.observe(now, None)

    def _assistant(self, message: dict, now: float, parent: bool = False) -> None:
        usage = message.get("usage") if isinstance(message.get("usage"), dict) else {}
        self.by_message[str(message.get("id") or f"anon{len(self.by_message)}")] = {
            k: _num(usage.get(k)) for k in (*USAGE, CACHE_READ)}
        if not parent:
            self.turns.add(str(message.get("id") or f"anon{len(self.turns)}"))
            self.context = sum(_num(usage.get(k)) for k in CONTEXT)
        for block in _blocks(message):
            if block.get("type") != "tool_use":
                continue
            self.pending[str(block.get("id"))] = now
            self.pending_idle[str(block.get("id"))] = self.idle(now)
            self.pending_kinds[str(block.get("id"))] = self._waited(now)
            if block.get("name") in SUBAGENT_TOOLS:
                self.delegated.add(str(block.get("id")))
            signature = f"{block.get('name')} {json.dumps(block.get('input'), sort_keys=True, default=str)}"
            self.calls[str(block.get("id"))] = signature
            self.repeats = self.repeats + 1 if signature == self.signature else 1
            self.signature = signature

    def worked_min(self, now: float) -> float:
        """Minutes since the start, less the time spent waiting on the build slot or the memory floor."""
        return (now - self.start - self.idle(now)) / 60

    def push_due(self, now: float) -> bool:
        """True once, PUSH_LEAD_MIN (at most half of max_wall_min) before the wall budget ends, so the job branch is pushed first."""
        wall = self.budgets.get("max_wall_min")
        if self.pushed or not wall or self.worked_min(now) < wall - min(PUSH_LEAD_MIN, wall / 2):
            return False
        self.pushed = True
        return True

    def pause_due(self, now: float) -> Optional[str]:
        """`tokens`, `cost`, `wall` or `fresh`, once: the budget the job is in the last tenth of (for the wall PAUSE_LEAD_MIN at
        least, half the budget at most), or, for a project that sets `cost_pause`, past COST_PAUSE_SHARE of max_cost_usd by the
        estimated spend, or, last, for a project that sets `fresh_context`, at its turn count or context size (the job's own
        assistant turns, never a helper's), which is when it is told to wind up; None before that and after the one telling of
        each: the fresh telling is kept apart from the budget one, so a job told `fresh` that goes on is still told its budget
        once, and none comes after a budget telling."""
        if self.paused:
            return None
        tokens, wall = self.budgets.get("max_tokens"), self.budgets.get("max_wall_min")
        cap, spent = self.budgets.get("max_cost_usd"), self.cost_est
        kind = None
        if tokens and self.tokens >= tokens * PAUSE_SHARE:
            kind = "tokens"
        elif self.cost_pause and cap and spent is not None and spent >= cap * COST_PAUSE_SHARE:
            kind = "cost"
        elif wall and self.worked_min(now) >= wall - min(max(wall * (1 - PAUSE_SHARE), PAUSE_LEAD_MIN), wall / 2):
            kind = "wall"
        elif (self.fresh and not self.freshed and ((self.fresh.turns and len(self.turns) >= self.fresh.turns)
                                                   or (self.fresh.context_tokens and self.context >= self.fresh.context_tokens))):
            kind = "fresh"
            self.freshed = True
        self.paused = kind not in (None, "fresh")
        return kind

    def tripped(self, now: float) -> Optional[Trip]:
        """The first budget the stream has passed at this time, or None; the stall timer is idle while a tool call is pending or a background task the client started runs."""
        b = self.budgets
        if b.get("max_tokens") and self.tokens > b["max_tokens"]:
            return Trip("tokens", f"tokens: {self.tokens} is over max_tokens {b['max_tokens']:g}")
        spent = self.cost_est
        if b.get("max_cost_usd") and spent is not None and spent > b["max_cost_usd"]:
            return Trip("cost", f"cost: an estimated ${spent:.2f} is over max_cost_usd {b['max_cost_usd']:g}")
        if b.get("max_wall_min") and self.worked_min(now) > b["max_wall_min"]:
            return Trip("wall", f"wall: over max_wall_min {b['max_wall_min']:g}")
        if self.repeats >= REPEAT:
            return Trip("repeat", f"repeat: the same tool call {self.repeats} times in a row")
        idle = self.idle(now)
        bound = b.get("max_tool_wait_min", TOOL_WAIT_MIN) * 60
        calls, booked = {}, {}
        for k, t in self.pending.items():
            if k in self.delegated:
                continue
            booked[k] = idle - self.pending_idle.get(k, idle)
            calls[k] = now - t - min(booked[k], bound)
        if calls and b.get("max_tool_min") and max(calls.values()) / 60 > b["max_tool_min"]:
            text = f"tool: one call pending over max_tool_min {b['max_tool_min']:g}"
            worst = max(calls, key=calls.get)
            if booked[worst] > bound:
                then, nowk = self.pending_kinds.get(worst, {}), self._waited(now)
                kinds = "/".join(sorted(k for k, v in nowk.items() if v - then.get(k, 0.0) > 0)) or "build line"
                text += (f"; its {booked[worst] / 60:.0f} min wait on the {kinds} counted only up to "
                         f"max_tool_wait_min {bound / 60:g}")
            return Trip("tool", text, self.calls.get(worst, ""))
        if not self.pending and not self.background and b.get("stall_min") and (now - self.last) / 60 > b["stall_min"]:
            return Trip("stall", f"stall: no stream event for over stall_min {b['stall_min']:g}")
        return None


def _die_with_parent(prctl: Optional[Callable] = None) -> Optional[Callable[[], None]]:
    """A function for Popen's preexec_fn that has the Linux kernel send SIGKILL to the child when its parent dies, so a dead
    runner leaves no client running; None where prctl cannot be reached through ctypes (macOS, the BSDs), which gets the
    group kill of the next stop or prune instead. The library is loaded here, not in the child, which only makes the call."""
    if prctl is None:
        if not sys.platform.startswith("linux"):
            return None
        try:
            import ctypes
            prctl = ctypes.CDLL(None, use_errno=True).prctl
        except (OSError, AttributeError):
            return None
    return lambda: prctl(PR_SET_PDEATHSIG, KILL)


def own_session(prctl: Optional[Callable] = None) -> dict:
    """Popen keywords that start the client as the leader of its own session and process group off Windows, so kill_tree
    signals it and everything it started and no terminal signal to the runner reaches it; on Linux also that the kernel ends
    it when the runner dies. Nothing on Windows, where the job object holds the client."""
    if sys.platform == "win32":
        return {}
    keywords: dict = {"start_new_session": True}
    die = _die_with_parent(prctl)
    if die is not None:
        keywords["preexec_fn"] = die
    return keywords


def kill_tree(proc, killpg: Callable = None, getpgid: Callable = None, own: Optional[int] = None) -> None:
    """The client and every process it started end now: taskkill /T on Windows; elsewhere SIGKILL to its process group when
    it leads one of its own (own_session), never this process's group."""
    if sys.platform == "win32":
        subprocess.run(["taskkill", "/PID", str(proc.pid), "/T", "/F"], capture_output=True, check=False)
    else:
        with contextlib.suppress(OSError):
            group = (getpgid or os.getpgid)(proc.pid)
            if group == proc.pid != (os.getpgrp() if own is None else own):
                (killpg or os.killpg)(group, KILL)
    with contextlib.suppress(OSError):
        proc.kill()
