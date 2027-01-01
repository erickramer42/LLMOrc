"""Sessions waiting on a permission prompt, read from each transcript's last unanswered tool_use that has no call-started row; no model."""

import glob
import json
import os
import re
from datetime import datetime
from pathlib import Path

from agent_tools.logtext import shorten

TAIL_BYTES = 262144
MIN_WAIT_SECS = 60
RECENT_SECS = 6 * 3600
COMMAND_CHARS = 70
HEAD_ROWS = 40


def _rows(path: Path, tail: bool) -> list[dict]:
    with open(path, "rb") as f:
        if tail:
            f.seek(0, os.SEEK_END)
            f.seek(max(0, f.tell() - TAIL_BYTES))
        data = f.read(TAIL_BYTES)
    lines = data.decode("utf-8", errors="replace").splitlines()
    out = []
    for line in lines[1:] if tail and len(data) >= TAIL_BYTES else lines:
        try:
            row = json.loads(line)
        except ValueError:
            continue
        if isinstance(row, dict) and not row.get("isSidechain"):
            out.append(row)
    return out


def _blocks(row: dict) -> list[dict]:
    content = (row.get("message") or {}).get("content")
    return [b for b in content if isinstance(b, dict)] if isinstance(content, list) else []


def _command(block: dict) -> str:
    given = block.get("input") if isinstance(block.get("input"), dict) else {}
    text = given.get("command") or given.get("file_path") or given.get("path") or given.get("pattern") or ""
    return shorten(" ".join(f"{block.get('name', '?')} {text}".split()), COMMAND_CHARS)


def pending(rows: list[dict]) -> tuple[dict, str] | None:
    """(the last unanswered tool_use block, its timestamp) when nothing but tool results follows it, else None. A call
    with a call-started row has begun running, so a permission was given: it is a running command, not a prompt."""
    open_calls: dict = {}
    for row in rows:
        kind = row.get("type")
        if kind == "call-started":
            open_calls.pop(row.get("toolUseId"), None)
        elif kind == "assistant":
            open_calls.update({b["id"]: (b, row.get("timestamp", "")) for b in _blocks(row)
                               if b.get("type") == "tool_use" and "id" in b})
        elif kind == "user":
            results = {b.get("tool_use_id") for b in _blocks(row) if b.get("type") == "tool_result"}
            if not results:
                open_calls = {}
            for key in results:
                open_calls.pop(key, None)
    return list(open_calls.values())[-1] if open_calls else None


def _since(stamp: str, now: datetime) -> int | None:
    try:
        return int((now - datetime.fromisoformat(stamp.replace("Z", "+00:00"))).total_seconds())
    except ValueError:
        return None


def _label(path: Path, opener: re.Pattern | None) -> str:
    for row in _rows(path, tail=False)[:HEAD_ROWS]:
        if row.get("type") in ("agent-name", "custom-title") and (row.get("agentName") or row.get("customTitle")):
            return str(row.get("agentName") or row.get("customTitle"))
        if opener and row.get("type") == "user":
            for block in _blocks(row):
                found = opener.match(str(block.get("text", "")).lstrip()) if block.get("type") == "text" else None
                if found:
                    return found.group(1)
    return path.stem[:8]


def waiting(folders: list[str], opener: str, now: datetime) -> list[str]:
    """One line per recent session left on an unanswered tool_use for over a minute, longest wait first."""
    pattern = re.compile(opener) if opener else None
    found = []
    for raw in folders:
        where = os.path.expandvars(os.path.expanduser(raw))
        where = os.path.join(where, "*.jsonl") if os.path.isdir(where) else where
        found += [Path(p) for p in glob.glob(where)]
    lines = []
    for path in sorted(set(found)):
        if now.timestamp() - path.stat().st_mtime > RECENT_SECS:
            continue
        call = pending(_rows(path, tail=True))
        secs = _since(call[1], now) if call else None
        if call and secs is not None and secs >= MIN_WAIT_SECS:
            lines.append((secs, f"{_label(path, pattern)} waits {secs // 60}m: {_command(call[0])}"))
    return [text for _, text in sorted(lines, reverse=True)]
