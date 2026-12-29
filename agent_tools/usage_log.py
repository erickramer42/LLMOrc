"""The local usage log: one JSON line per call with its caller, sizes, exit status, time and a misuse's first error line."""

import json
import os
import statistics
from collections import Counter
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path

ENV = "AGENT_TOOLS_USAGE_LOG"
CALLER_ENV = "AGENT_TOOLS_CALLER"
UNKNOWN = "unknown"
MISUSE = 2
KEEP_ERR_CHARS = 4096
DEFAULT_PATH = Path(__file__).resolve().parent.parent / "logs" / "agent_tools_usage.jsonl"


def log_path() -> Path | None:
    """The log's path: $AGENT_TOOLS_USAGE_LOG if set, None when it is "off", else logs/ here."""
    value = os.environ.get(ENV, "").strip()
    if value.lower() == "off":
        return None
    return Path(value) if value else DEFAULT_PATH


def repo_name(start: Path) -> str | None:
    """The name of the git repository holding `start`: a worktree reads as its main checkout's name."""
    try:
        for folder in (start, *start.parents):
            dot = folder / ".git"
            if dot.is_dir():
                return folder.name
            if dot.is_file():
                return _linked_name(folder, dot.read_text(encoding="utf-8", errors="replace"))
    except OSError:
        return None
    return None


def _linked_name(folder: Path, text: str) -> str:
    line = text.strip()
    if not line.startswith("gitdir:"):
        return folder.name
    gitdir = Path(line[len("gitdir:"):].strip())
    gitdir = gitdir if gitdir.is_absolute() else folder / gitdir
    if gitdir.parent.name != "worktrees":
        return folder.name
    common = gitdir.parent.parent
    return common.parent.name if common.name == ".git" else common.name.removesuffix(".git")


def caller(flag: str | None = None, cwd: Path | None = None) -> str:
    """--caller, else $AGENT_TOOLS_CALLER, else the cwd's git repository's name, else "unknown"."""
    for value in (flag, os.environ.get(CALLER_ENV)):
        if value and value.strip():
            return value.strip()
    return repo_name(Path.cwd() if cwd is None else cwd) or UNKNOWN


def misuse_line(err: str) -> str:
    """The first line of a misuse's stderr, past argparse's usage block."""
    in_usage = False
    for line in err.splitlines():
        if line.startswith("usage:"):
            in_usage = True
        elif not (in_usage and line[:1].isspace()) and line.strip():
            return line.strip()[:300]
    return ""


class Counted:
    """A text stream that passes everything through and counts the UTF-8 bytes written or read."""

    def __init__(self, stream, keep: int = 0):
        self._stream = stream
        self.bytes = 0
        self._keep = keep
        self.head = ""

    def _count(self, text):
        if isinstance(text, str):
            self.bytes += len(text.encode("utf-8", "replace"))
            if len(self.head) < self._keep:
                self.head += text[:self._keep - len(self.head)]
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
          secs: float, version: str, raised: str | None = None, who: str = UNKNOWN,
          err: str = "") -> dict:
    row = {"utc": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
           "caller": who, "command": command,
           "in_bytes": in_bytes, "out_bytes": out_bytes, "err_bytes": err_bytes, "exit": status,
           "secs": round(secs, 3), "version": version}
    if raised:
        row["raised"] = raised
    line = misuse_line(err) if status == MISUSE else ""
    if line:
        row["error"] = line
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


def read(path: Path, since: str = "", only: str = "") -> tuple[dict[str, dict[str, Tally]], int]:
    """Each caller's tally per command of the lines on or after `since` (a UTC date prefix), and the unreadable lines."""
    tallies: dict[str, dict[str, Tally]] = {}
    bad = 0
    with open(path, encoding="utf-8", errors="replace") as log:
        for line in log:
            try:
                row = json.loads(line)
                who = row.get("caller") or UNKNOWN
                if row["utc"] < since or (only and who != only):
                    continue
                tally = tallies.setdefault(who, {}).setdefault(row["command"] or UNKNOWN, Tally())
                tally.calls += 1
                tally.exits[int(row["exit"])] += 1
                tally.out_bytes.append(int(row["out_bytes"]))
                tally.in_bytes += int(row["in_bytes"])
                tally.secs.append(float(row["secs"]))
            except (ValueError, KeyError, TypeError):
                bad += 1
    return tallies, bad


def _calls(commands: dict[str, Tally]) -> int:
    return sum(t.calls for t in commands.values())


def misuse(tallies: dict[str, dict[str, Tally]]) -> list[tuple[str, int, int]]:
    """Each command's exit-2 calls and calls over every caller, most exit-2 calls first; commands with none left out."""
    calls: Counter = Counter()
    bad: Counter = Counter()
    for commands in tallies.values():
        for name, t in commands.items():
            calls[name] += t.calls
            bad[name] += t.exits.get(MISUSE, 0)
    return sorted(((n, bad[n], calls[n]) for n in calls if bad[n]), key=lambda r: (-r[1], r[0]))


def _share(part: int, whole: int) -> str:
    return f"{100 * part / whole:.1f}%" if whole else "0.0%"


def describe(tallies: dict[str, dict[str, Tally]], bad: int, path: Path, since: str) -> list[str]:
    calls = sum(_calls(commands) for commands in tallies.values())
    head = f"usage {path}: {calls} calls" + (f" since {since}" if since else "")
    out = [head + (f", {bad} unreadable lines" if bad else "")]
    rows = misuse(tallies)
    wrong = sum(r[1] for r in rows)
    out.append(f"exit 2 (a refused call): {wrong} of {calls} calls ({_share(wrong, calls)})"
               + (", by command:" if rows else ""))
    out += [f"  {name}: {n} of {total} ({_share(n, total)})" for name, n, total in rows]
    for who, commands in sorted(tallies.items(), key=lambda kv: (-_calls(kv[1]), kv[0])):
        out.append(f"caller {who}: {_calls(commands)} calls")
        for name, t in sorted(commands.items(), key=lambda kv: (-kv[1].calls, kv[0])):
            exits = ", ".join(f"{code}: {n}" for code, n in sorted(t.exits.items()))
            out.append(f"  {name}: {t.calls} calls (exit {exits}), output median "
                       f"{statistics.median(t.out_bytes) / 1024:.1f} KB, max "
                       f"{max(t.out_bytes) / 1024:.1f} KB, input {t.in_bytes / 1024:.0f} KB, "
                       f"median {statistics.median(t.secs):.2f} s")
    return out


def misuse_json(tallies: dict[str, dict[str, Tally]]) -> dict:
    calls = sum(_calls(commands) for commands in tallies.values())
    rows = misuse(tallies)
    wrong = sum(r[1] for r in rows)
    return {"calls": calls, "exit_2": wrong, "share": round(wrong / calls, 4) if calls else 0.0,
            "commands": {name: {"calls": total, "exit_2": n, "share": round(n / total, 4)}
                         for name, n, total in rows}}


def as_json(tallies: dict[str, dict[str, Tally]]) -> dict:
    return {who: {name: {"calls": t.calls,
                         "exits": {str(k): v for k, v in sorted(t.exits.items())},
                         "out_bytes_median": statistics.median(t.out_bytes),
                         "out_bytes_max": max(t.out_bytes), "in_bytes": t.in_bytes,
                         "secs_median": statistics.median(t.secs)}
                  for name, t in commands.items()}
            for who, commands in tallies.items()}
