"""The deny file of the last projects.json that loaded, kept beside it, so the deny hook still has rules when an edit breaks the file."""

import argparse
import json
import os
import re
import sys
from pathlib import Path
from typing import NamedTuple, Optional

_HERE = Path(__file__).resolve().parent
sys.path[:] = [p for p in sys.path if p and Path(p).resolve() != _HERE]
sys.path.insert(0, str(_HERE.parents[1]))

from plugin.hooks import common  # noqa: E402


class Kept(NamedTuple):
    deny_file: Optional[Path]


def path_for(ns: argparse.Namespace) -> Path:
    """The record beside projects.json: one file per project, so two hooks never write the same one; a character a file
    name cannot hold is written as %xx, so every project name gives a file in that folder."""
    base = common.projects_file(ns)
    safe = re.sub(r"[^\w.-]", lambda m: f"%{ord(m.group()):02x}", str(ns.project))
    return base.with_name(f"{base.name}.last-good.{safe}")


def remember(ns: argparse.Namespace, deny_file: Optional[Path]) -> None:
    """Records the deny file a config that loaded names (None: it names none), rewriting the record only when it changed;
    a record that cannot be written is skipped and its scratch file removed, since the hook's own answer never depends on
    it. Never raises."""
    scratch = None
    try:
        where = path_for(ns)
        body = (json.dumps({"project": ns.project, "deny_file": str(deny_file) if deny_file is not None else None}, indent=1)
                + "\n").encode("utf-8")
        if where.is_file() and where.read_bytes() == body:
            return
        scratch = where.with_name(f"{where.name}.{os.getpid()}.tmp")
        scratch.write_bytes(body)
        os.replace(scratch, where)
    except Exception:  # trap: a record or project name the disk rejects raises more than OSError, and a crashed hook lets the call through
        if scratch is not None:
            try:
                scratch.unlink(missing_ok=True)
            except OSError:
                pass


def recall(ns: argparse.Namespace) -> Optional[Kept]:
    """The deny file the last config that loaded named, or None when there is no record or it cannot be read (any error
    reading it): the hook then refuses as before, since without it the rules are unknown. Never raises."""
    try:
        data = json.loads(path_for(ns).read_text(encoding="utf-8"))
    except Exception:
        return None
    if not isinstance(data, dict) or data.get("project") != ns.project or "deny_file" not in data:
        return None
    named = data["deny_file"]
    if named is None:
        return Kept(None)
    return Kept(Path(named)) if isinstance(named, str) and named else None
