"""Counts an agent project's model calls, context and tool traffic from its main-session transcripts; reads files only."""

import argparse
import json
import re
import sys
from collections import Counter
from datetime import datetime
from pathlib import Path
from typing import Iterator, List, Optional

READ_BASH = re.compile(r"(?:^|[\s;&|(])(?:sed\s+-n|grep|cat)\b")
WHERE = re.compile(r"agent_tools\S*\s+where\b")
TOOL_RESULT, PEER, NOTICE, OTHER = "tool result", "peer message", "task notification", "user or other"


def parse_time(text: str) -> datetime:
    """An ISO date or time; one without an offset is local time."""
    stamp = datetime.fromisoformat(text.replace("Z", "+00:00"))
    return stamp if stamp.tzinfo else stamp.astimezone()


def _entries(path: Path) -> Iterator[dict]:
    with path.open(encoding="utf-8", errors="replace") as handle:
        for line in handle:
            try:
                entry = json.loads(line)
            except json.JSONDecodeError:
                continue
            if isinstance(entry, dict) and not entry.get("isSidechain"):
                yield entry


def _text_len(content) -> int:
    if isinstance(content, str):
        return len(content)
    if isinstance(content, list):
        return sum(len(b.get("text", "")) if isinstance(b, dict) and b.get("type") == "text"
                   else len(json.dumps(b)) for b in content)
    return len(json.dumps(content))


def _trigger(content) -> str:
    text = content if isinstance(content, str) else json.dumps(content)
    if "cross-session-message" in text:
        return PEER
    if "task-notification" in text:
        return NOTICE
    return OTHER


def _tool_kind(block: dict) -> str:
    name, given = block.get("name"), block.get("input") or {}
    if name == "Read":
        return "Read"
    if name == "Bash":
        command = given.get("command", "")
        if WHERE.search(command):
            return "where"
        if READ_BASH.search(command):
            return "Bash read"
    return "other"


def _blocks(content, kind: str) -> List[dict]:
    return [b for b in content if isinstance(b, dict) and b.get("type") == kind] \
        if isinstance(content, list) else []


class Tally:
    def __init__(self, since: datetime, until: Optional[datetime]):
        self.since, self.until = since, until
        self.calls, self.tools, self.result_chars = {}, {}, Counter()
        self.sessions = set()

    def inside(self, entry: dict) -> bool:
        try:
            stamp = parse_time(entry.get("timestamp") or "")
        except ValueError:
            return False
        return stamp >= self.since and (self.until is None or stamp < self.until)

    def session(self, path: Path) -> None:
        trigger = OTHER
        for n, entry in enumerate(_entries(path)):
            message = entry.get("message") or {}
            content = message.get("content")
            inside = self.inside(entry)
            if entry.get("type") == "user":
                results = _blocks(content, "tool_result")
                trigger = TOOL_RESULT if results else _trigger(content)
                for block in results if inside else []:
                    kind = self.tools.get(block.get("tool_use_id"), "other")
                    self.result_chars[kind] += _text_len(block.get("content"))
            elif entry.get("type") == "assistant" and message.get("usage") and inside:
                usage = message["usage"]
                context = sum(usage.get(k) or 0 for k in (
                    "input_tokens", "cache_read_input_tokens", "cache_creation_input_tokens"))
                key = message.get("id") or f"{path.name}:{n}"
                self.calls[key] = (context, self.calls.get(key, (0, trigger))[1])
                self.sessions.add(path.stem)
                for block in _blocks(content, "tool_use"):
                    self.tools[block.get("id")] = _tool_kind(block)


def _at(ordered: List[int], q: float) -> int:
    return ordered[min(len(ordered) - 1, int(len(ordered) * q))] if ordered else 0


def _pct(part: float, whole: float) -> str:
    return f"{100 * part / whole:.1f}%" if whole else "0.0%"


def report(tally: Tally) -> List[str]:
    contexts = sorted(c for c, _ in tally.calls.values())
    total = sum(contexts)
    by_trigger, tokens = Counter(), Counter()
    for context, trigger in tally.calls.values():
        by_trigger[trigger] += 1
        tokens[trigger] += context
    kinds = Counter(tally.tools.values())
    reads = kinds["Read"] + kinds["Bash read"]
    chars = sum(tally.result_chars.values())
    read_chars = tally.result_chars["Read"] + tally.result_chars["Bash read"]
    until = tally.until.isoformat() if tally.until else "now"
    return [f"window {tally.since.isoformat()} to {until}; {len(tally.sessions)} main sessions",
            f"calls {len(contexts)}; context per call median {_at(contexts, 0.5)}, "
            f"p90 {_at(contexts, 0.9)}; total input {total}",
            "calls by trigger: " + "; ".join(
                f"{t} {n} ({_pct(tokens[t], total)} of input)" for t, n in by_trigger.most_common()),
            f"tool calls {sum(kinds.values())}; file reading {reads} ({_pct(reads, sum(kinds.values()))}"
            f": Read {kinds['Read']}, Bash sed -n/grep/cat {kinds['Bash read']}); "
            f"agent_tools where {kinds['where']}",
            f"tool result text {chars} chars; file reading {_pct(read_chars, chars)}"]


def main(argv: Optional[List[str]] = None) -> int:
    parser = argparse.ArgumentParser(
        description="Count main-session model calls and tool traffic in an agent "
                    "project's transcripts between two times (ISO; no offset means local).")
    parser.add_argument("transcripts", type=Path, help="the folder of one project's session transcripts")
    parser.add_argument("since")
    parser.add_argument("until", nargs="?")
    args = parser.parse_args(argv)
    try:
        tally = Tally(parse_time(args.since), parse_time(args.until) if args.until else None)
    except ValueError as exc:
        parser.error(str(exc))
    if not args.transcripts.is_dir():
        parser.error(f"{args.transcripts} is not a folder")
    for path in sorted(args.transcripts.glob("*.jsonl")):
        if datetime.fromtimestamp(path.stat().st_mtime).astimezone() >= tally.since:
            tally.session(path)
    print("\n".join(report(tally)))
    return 0


if __name__ == "__main__":
    sys.exit(main())
