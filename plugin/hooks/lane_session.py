"""A lane's running model and effort (ADR-0159) and a session's name and open tool call (ADR-0138), read from session transcripts."""

import glob
import json
import os
import re
from pathlib import Path
from typing import List, Optional, Tuple

FAMILIES = ("fable", "opus", "sonnet", "haiku")
EFFORTS = ("low", "medium", "high", "xhigh", "max")
SET_MODEL = re.compile(r"Set model to `?([A-Za-z0-9 .\-]+)")
SET_EFFORT = re.compile(r"Set effort level to (\w+)")
FILES_READ = 60
HEAD_ROWS = 30
TAIL_BYTES = 262144


def family(text: str) -> Optional[str]:
    low = text.lower()
    return next((f for f in FAMILIES if f in low), None)


def _mtime(path: Path) -> Optional[float]:
    try:
        return path.stat().st_mtime
    except OSError:
        return None


def transcript_files(folders: List[str], limit: Optional[int] = FILES_READ) -> List[Path]:
    """The transcripts in the folders, newest first, the newest limit of them (None for all); one gone or locked since the glob is left out."""
    found = []
    for raw in folders:
        pattern = os.path.expandvars(os.path.expanduser(raw))
        pattern = os.path.join(pattern, "*.jsonl") if os.path.isdir(pattern) else pattern
        found += [Path(p) for p in glob.glob(pattern)]
    dated = [(t, p) for p, t in ((p, _mtime(p)) for p in set(found)) if t is not None]
    return [p for _, p in sorted(dated, key=lambda d: d[0], reverse=True)][:limit]


def rows(path: Path):
    try:
        with open(path, encoding="utf-8", errors="replace") as f:
            for line in f:
                try:
                    row = json.loads(line)
                except ValueError:
                    continue
                if isinstance(row, dict) and not row.get("isSidechain"):
                    yield line, row
    except OSError:
        return


def _name(row: dict) -> str:
    found = row.get("agentName") or row.get("customTitle")
    return found if row.get("type") in ("agent-name", "custom-title") and isinstance(found, str) else ""


def head_name(path: Path) -> str:
    for n, (_, row) in enumerate(rows(path)):
        if _name(row):
            return _name(row)
        if n > HEAD_ROWS:
            break
    return ""


def named(path: Path, lane: str) -> bool:
    found = head_name(path)
    return bool(found) and found.replace("-", "") == lane


def tail_rows(path: Path) -> List[dict]:
    """The main thread's rows in the transcript's last TAIL_BYTES; a row the window cuts is dropped."""
    try:
        with open(path, "rb") as f:
            f.seek(0, os.SEEK_END)
            start = max(0, f.tell() - TAIL_BYTES)
            f.seek(start)
            lines = f.read().decode("utf-8", errors="replace").splitlines()
    except OSError:
        return []
    found = []
    for line in lines[1:] if start else lines:
        try:
            row = json.loads(line)
        except ValueError:
            continue
        if isinstance(row, dict) and not row.get("isSidechain"):
            found.append(row)
    return found


def session_name(path: Path) -> str:
    """The session's name: its last agent-name or custom-title row near the transcript's end, else the first near its head, else ""."""
    late = [_name(row) for row in tail_rows(path) if _name(row)]
    return " ".join((late[-1] if late else head_name(path)).split())


def _blocks(row: dict) -> List[dict]:
    message = row.get("message")
    content = message.get("content") if isinstance(message, dict) else None
    return [b for b in content if isinstance(b, dict)] if isinstance(content, list) else []


def open_call(path: Path) -> Optional[Tuple[str, dict]]:
    """(tool, input) of the first tool call near the transcript's end with no result yet, the one a permission prompt holds; None when a later message closes it or none is open."""
    waiting: dict = {}
    for row in tail_rows(path):
        if row.get("type") == "assistant":
            waiting.update({b["id"]: b for b in _blocks(row) if b.get("type") == "tool_use" and "id" in b})
        elif row.get("type") == "user":
            done = [b.get("tool_use_id") for b in _blocks(row) if b.get("type") == "tool_result"]
            if not done:
                waiting = {}
            for key in done:
                waiting.pop(key, None)
    for block in waiting.values():
        given = block.get("input")
        return str(block.get("name") or ""), given if isinstance(given, dict) else {}
    return None


def _content(row: dict) -> str:
    content = row.get("content") if row.get("type") == "system" else (row.get("message") or {}).get("content")
    return content if isinstance(content, str) else ""


def settings_in(path: Path) -> Tuple[Optional[str], Optional[str]]:
    """The last model family and effort level the session set or ran; None for one it never showed."""
    model = effort = None
    for line, row in rows(path):
        if row.get("type") in ("user", "system") and "Set " in line:
            m, e = SET_MODEL.search(_content(row)), SET_EFFORT.search(_content(row))
            model = family(m.group(1)) or model if m else model
            effort = (e.group(1).lower() if e and e.group(1).lower() in EFFORTS else effort) if e else effort
        elif row.get("type") == "assistant" and isinstance(row.get("message"), dict):
            model = family(str(row["message"].get("model") or "")) or model
            level = str(row.get("effort") or "").lower()
            effort = level if level in EFFORTS else effort
    return model, effort


def current(folders: List[str], lane: str) -> Tuple[Optional[str], Optional[str]]:
    """The model family and effort the lane's newest session has shown; None for one it has not (a switch is written when the session takes its first prompt), never an older session's."""
    for path in transcript_files(folders):
        if named(path, lane):
            return settings_in(path)
    return None, None
