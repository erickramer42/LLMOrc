"""A lane's running model and effort, read from its session transcripts (ADR-0159)."""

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


def family(text: str) -> Optional[str]:
    low = text.lower()
    return next((f for f in FAMILIES if f in low), None)


def transcript_files(folders: List[str]) -> List[Path]:
    found = []
    for raw in folders:
        pattern = os.path.expandvars(os.path.expanduser(raw))
        pattern = os.path.join(pattern, "*.jsonl") if os.path.isdir(pattern) else pattern
        found += [Path(p) for p in glob.glob(pattern)]
    return sorted(set(found), key=lambda p: p.stat().st_mtime, reverse=True)[:FILES_READ]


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


def named(path: Path, lane: str) -> bool:
    for n, (_, row) in enumerate(rows(path)):
        found = row.get("agentName") or row.get("customTitle")
        if row.get("type") in ("agent-name", "custom-title") and isinstance(found, str):
            return found.replace("-", "") == lane
        if n > HEAD_ROWS:
            break
    return False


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
    """The lane's model family from its newest session, else an older one's (a clear keeps it); its effort from the newest session alone (a clear drops it)."""
    model = effort = None
    first = True
    for path in transcript_files(folders):
        if not first and model:
            break
        if named(path, lane):
            m, e = settings_in(path)
            model = model or m
            if first:
                effort, first = e, False
    return model, effort
