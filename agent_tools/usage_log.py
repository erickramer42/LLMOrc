"""The local usage log: one JSON line per call with sizes, exit status and time, never arguments or text."""

import json
import os
import statistics
from collections import Counter
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path

ENV = "AGENT_TOOLS_USAGE_LOG"
DEFAULT_PATH = Path(__file__).resolve().parent.parent / "logs" / "agent_tools_usage.jsonl"
COMMANDS = ("ctest", "build", "tests", "stale", "findings", "mutants", "where", "ci", "run")


def log_path() -> Path | None:
    """The log's path: $AGENT_TOOLS_USAGE_LOG if set, None when it is "off", else logs/ here."""
    value = os.environ.get(ENV, "").strip()
    if value.lower() == "off":
        return None
    return Path(value) if value else DEFAULT_PATH


class Counted:
    """A text stream that passes everything through and counts the UTF-8 bytes written or read."""

    def __init__(self, stream):
        self._stream = stream
        self.bytes = 0

    def _count(self, text):
        if isinstance(text, str):
            self.bytes += len(text.encode("utf-8", "replace"))
        return text

    def write(self, text):
        self._count(text)
        return self._stream.write(text)

    def read(self, *args):
        return self._count(self._stream.read(*args))

    def readline(self, *args):
        return self._count(self._stream.readline(*args))

    def __iter__(self):
        return (self._count(line) for line in self._stream)

    def __getattr__(self, name):
        return getattr(self._stream, name)


def entry(command, in_bytes: int, out_bytes: int, err_bytes: int, status: int,
          secs: float, version: str, raised: str | None = None) -> dict:
    row = {"utc": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
           "command": command if command in COMMANDS else None, "in_bytes": in_bytes,
           "out_bytes": out_bytes, "err_bytes": err_bytes, "exit": status,
           "secs": round(secs, 3), "version": version}
    if raised:
        row["raised"] = raised
    return row


def append(row: dict, path: Path | None) -> bool:
    """Appends one line; False, and nothing raised, when it cannot be written."""
    if path is None:
        return False
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        with open(path, "a", encoding="utf-8") as log:
            log.write(json.dumps(row, separators=(",", ":")) + "\n")
        return True
    except Exception:  # noqa: BLE001
        return False


@dataclass
class Tally:
    calls: int = 0
    exits: Counter = field(default_factory=Counter)
    out_bytes: list = field(default_factory=list)
    in_bytes: int = 0
    secs: list = field(default_factory=list)


def read(path: Path, since: str = "") -> tuple[dict[str, Tally], int]:
    """Each command's tally of the lines on or after `since` (a UTC date prefix), and the unreadable lines."""
    tallies: dict[str, Tally] = {}
    bad = 0
    with open(path, encoding="utf-8", errors="replace") as log:
        for line in log:
            try:
                row = json.loads(line)
                if row["utc"] < since:
                    continue
                tally = tallies.setdefault(row["command"] or "unknown", Tally())
                tally.calls += 1
                tally.exits[int(row["exit"])] += 1
                tally.out_bytes.append(int(row["out_bytes"]))
                tally.in_bytes += int(row["in_bytes"])
                tally.secs.append(float(row["secs"]))
            except (ValueError, KeyError, TypeError):
                bad += 1
    return tallies, bad


def describe(tallies: dict[str, Tally], bad: int, path: Path, since: str) -> list[str]:
    calls = sum(t.calls for t in tallies.values())
    head = f"usage {path}: {calls} calls" + (f" since {since}" if since else "")
    out = [head + (f", {bad} unreadable lines" if bad else "")]
    for name, t in sorted(tallies.items(), key=lambda kv: (-kv[1].calls, kv[0])):
        exits = ", ".join(f"{code}: {n}" for code, n in sorted(t.exits.items()))
        out.append(f"{name}: {t.calls} calls (exit {exits}), output median "
                   f"{statistics.median(t.out_bytes) / 1024:.1f} KB, max "
                   f"{max(t.out_bytes) / 1024:.1f} KB, input {t.in_bytes / 1024:.0f} KB, "
                   f"median {statistics.median(t.secs):.2f} s")
    return out


def as_json(tallies: dict[str, Tally]) -> dict:
    return {name: {"calls": t.calls, "exits": {str(k): v for k, v in sorted(t.exits.items())},
                   "out_bytes_median": statistics.median(t.out_bytes),
                   "out_bytes_max": max(t.out_bytes), "in_bytes": t.in_bytes,
                   "secs_median": statistics.median(t.secs)}
            for name, t in tallies.items()}
