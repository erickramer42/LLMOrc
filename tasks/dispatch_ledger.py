"""A job's usage ledger: one line per model message id beside its stream log (model, usage, tool names, result sizes, times; no text, argument, path or command), stdlib only."""

import contextlib
import json
from pathlib import Path
from typing import Callable, Dict, List, Optional, Tuple

SUFFIX = ".usage.jsonl"
STREAM_SUFFIXES = (".stream.log", ".log")
USAGE_KEYS = ("input_tokens", "output_tokens", "cache_read_input_tokens", "cache_creation_input_tokens")
PRICED = {"input": "input_tokens", "output": "output_tokens", "cache_read": "cache_read_input_tokens",
          "cache_creation": "cache_creation_input_tokens"}
LINE_KEYS = ("id", "model", "usage", "tools", "start", "end", "sub")
TOOL_KEYS = ("name", "bytes", "s", "wait_s")
SUBAGENT_TOOLS = ("Task", "Agent")
NAME_MAX = 80


def path_of(log: Path) -> Path:
    """The ledger beside a stream log: the log's name with its `.stream.log` or `.log` ending replaced by `.usage.jsonl`."""
    for ending in STREAM_SUFFIXES:
        if log.name.endswith(ending) and len(log.name) > len(ending):
            return log.with_name(log.name[:-len(ending)] + SUFFIX)
    return log.with_name(log.name + SUFFIX)


def _num(value) -> int:
    return value if isinstance(value, int) and not isinstance(value, bool) and value > 0 else 0


def _size(content) -> int:
    """The bytes of a tool result's text; other blocks (an image) count as none."""
    if isinstance(content, str):
        return len(content.encode("utf-8", "replace"))
    if isinstance(content, list):
        return sum(len(str(c.get("text") or "").encode("utf-8", "replace")) for c in content if isinstance(c, dict))
    return 0


def _blocks(event: dict) -> List[dict]:
    message = event.get("message")
    content = message.get("content") if isinstance(message, dict) else None
    return [b for b in content if isinstance(b, dict)] if isinstance(content, list) else []


class Ledger:
    """The ledger of one stream, fed each event with its time on the job's clock. A message is written once it will get no more
    rows and each of its tools has its result (or at close); `idle` gives the seconds the job has waited on the build slot, the
    memory floor or the test line so far, so a tool's wait is kept apart from its work. With no path the lines are kept in `lines`. A ledger that
    cannot be opened or written ends itself, says so once in `error`, and never raises into the job."""

    def __init__(self, path: Optional[Path] = None, start: float = 0.0, idle: Callable[[float], float] = lambda now: 0.0) -> None:
        self.path, self.start, self.idle = path, start, idle
        self.lines: List[dict] = []
        self.error = ""
        self._out = None
        self._rows: Dict[str, dict] = {}
        self._latest: Dict[str, str] = {}
        self._calls: Dict[str, Tuple[str, int, float, float]] = {}
        self._last_in: Dict[str, float] = {"main": 0.0}
        self._left: Dict[str, int] = {}
        self._chain_of: Dict[str, str] = {}
        if path is not None:
            try:
                path.parent.mkdir(parents=True, exist_ok=True)
                self._out = path.open("wb")
            except OSError as exc:
                self._fail(exc)

    def _fail(self, exc: Exception) -> None:
        self.error = self.error or f"the usage ledger could not be written ({type(exc).__name__}); the job went on without it"
        self._rows.clear()
        self._calls.clear()
        if self._out is not None:
            with contextlib.suppress(OSError):
                self._out.close()
            self._out = None
        self.path = None

    def _write(self, line: dict) -> None:
        if self.path is None and not self.error:
            self.lines.append(line)
        elif self._out is not None:
            self._out.write(json.dumps(line, separators=(",", ":")).encode("utf-8") + b"\n")
            self._out.flush()

    def _release(self, mid: str, force: bool = False) -> None:
        """Writes the message when it is closed to more rows and has no tool left without its result (at close, whatever it lacks)."""
        if mid in self._rows and (force or (self._latest.get(self._chain_of[mid]) != mid and not self._left.get(mid))):
            self._write({k: v for k, v in self._rows.pop(mid).items() if k in LINE_KEYS})
            self._left.pop(mid, None)
            self._chain_of.pop(mid, None)

    def feed(self, event: object, now: float) -> None:
        if self.error or not isinstance(event, dict):
            return
        try:
            self._feed(event, round(now - self.start, 1))
        except Exception as exc:  # noqa: BLE001  # a ledger never stops a job
            self._fail(exc)

    def _feed(self, event: dict, at: float) -> None:
        chain = str(event.get("parent_tool_use_id") or "main")
        if event.get("type") == "assistant":
            self._assistant(event, chain, at)
        elif event.get("type") == "user":
            self._last_in[chain] = at
            for block in _blocks(event):
                call = self._calls.pop(str(block.get("tool_use_id")), None) if block.get("type") == "tool_result" else None
                if call is None:
                    continue
                mid, index, since, idle = call
                tool = self._rows[mid]["tools"][index] if mid in self._rows else {}
                waited = max(0.0, self.idle(at + self.start) - idle)
                tool.update(bytes=_size(block.get("content")), s=round(max(0.0, at - since), 1), wait_s=round(min(waited, max(0.0, at - since)), 1))
                self._left[mid] -= 1
                self._release(mid)

    def _assistant(self, event: dict, chain: str, at: float) -> None:
        message = event.get("message") if isinstance(event.get("message"), dict) else {}
        mid = str(message.get("id") or f"anon{len(self._rows) + len(self.lines)}")
        before = self._latest.get(chain)
        self._latest[chain] = mid
        if before and before != mid:
            self._release(before)
        if mid not in self._rows:
            self._chain_of[mid] = chain
            self._rows[mid] = {"id": mid, "model": "", "usage": {}, "tools": [], "start": self._last_in.get(chain, at), "end": at,
                               **({"sub": True} if chain != "main" else {})}
        row = self._rows[mid]
        row["end"] = at
        if isinstance(message.get("model"), str):
            row["model"] = message["model"][:NAME_MAX]
        usage = message.get("usage") if isinstance(message.get("usage"), dict) else {}
        row["usage"] = {k: max(row["usage"].get(k, 0), _num(usage.get(k))) for k in USAGE_KEYS}
        for block in _blocks(event):
            if block.get("type") == "tool_use":
                row["tools"].append({"name": str(block.get("name"))[:NAME_MAX]})
                self._calls[str(block.get("id"))] = (mid, len(row["tools"]) - 1, at, self.idle(at + self.start))
                self._left[mid] = self._left.get(mid, 0) + 1

    def close(self) -> str:
        """Writes what is left, in the order the messages began, closes the file and returns the one thing said of a failure ('' when none)."""
        if not self.error:
            try:
                for mid in list(self._rows):
                    self._release(mid, force=True)
            except Exception as exc:  # noqa: BLE001
                self._fail(exc)
        if self._out is not None:
            with contextlib.suppress(OSError):
                self._out.close()
            self._out = None
        return self.error


def from_events(events: List[dict]) -> List[dict]:
    """The ledger lines of a stream's events with no times (every time 0): what a log with no ledger beside it gives."""
    ledger = Ledger()
    for event in events:
        ledger.feed(event, 0.0)
    ledger.close()
    return ledger.lines


def read(path: Path) -> Optional[List[dict]]:
    """The lines of a ledger file, a line that is not a JSON object left out; None when the file is not there or cannot be read."""
    try:
        text = path.read_text(encoding="utf-8")
    except OSError:
        return None
    out = []
    for raw in text.splitlines():
        with contextlib.suppress(ValueError):
            line = json.loads(raw)
            if isinstance(line, dict) and isinstance(line.get("usage"), dict):
                out.append(line)
    return out


def lines_of(log: Path) -> Tuple[List[dict], str]:
    """A job's ledger lines and where they came from: the ledger beside the log when there is one, else the log's own events."""
    found = read(path_of(log))
    if found is not None:
        return found, "ledger"
    events = []
    with contextlib.suppress(OSError):
        for raw in log.read_text(encoding="utf-8", errors="replace").splitlines():
            with contextlib.suppress(ValueError):
                event = json.loads(raw)
                if isinstance(event, dict):
                    events.append(event)
    return from_events(events), "log"


def price_of(prices, model: str) -> Dict[str, float]:
    """The per-million-token prices of the first model class whose name the model's name contains (dispatch.prices), or none."""
    name = (model or "").lower()
    for label, table in prices:
        if label in name:
            return dict(table)
    return {}


def priced(line: dict, prices) -> Optional[float]:
    """The line's usage at the model's prices in US dollars; None when no price names the model."""
    table = price_of(prices, line.get("model", ""))
    usage = line.get("usage") or {}
    return sum(_num(usage.get(key)) * table.get(kind, 0.0) for kind, key in PRICED.items()) / 1_000_000 if table else None
