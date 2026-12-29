"""The log of what a person ended or restarted by hand (`gpu-stop --apply`, `service-restart --apply`): one JSON line before the act, with who, when and why, and one after it with what came of it."""

import getpass
import json
import os
from datetime import datetime
from pathlib import Path
from typing import Optional

from agent_tools import usage_log
from tasks.board import records_dir

NAME = "recovery_log.jsonl"


def path(records: Optional[Path] = None) -> Path:
    return Path(records or records_dir()) / NAME


def who(user: Optional[str] = None, caller: Optional[str] = None) -> str:
    """The login and the session or repository that called, as `<login> (<caller>)`."""
    return f"{user or getpass.getuser()} ({caller or usage_log.caller()})"


def append(command: str, phase: str, why: str, detail: dict, records: Optional[Path] = None,
           now: Optional[datetime] = None, who_: Optional[str] = None) -> Path:
    """One line added: the time, who, the command, `begin` or `end`, the reason and the detail. OSError when it cannot be
    written, so an act that must be logged is never done unlogged."""
    where = path(records)
    where.parent.mkdir(parents=True, exist_ok=True)
    row = {"time": (now or datetime.now()).astimezone().isoformat(timespec="seconds"), "who": who_ or who(),
           "command": command, "phase": phase, "why": why, **detail}
    with open(where, "a", encoding="utf-8") as handle:
        handle.write(json.dumps(row, ensure_ascii=False) + "\n")
        handle.flush()
        os.fsync(handle.fileno())
    return where
