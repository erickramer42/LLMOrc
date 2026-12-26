"""The deny file of the last projects.json that loaded, kept beside it, so the deny hook still has rules when an edit breaks the file."""

import argparse
import hashlib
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
from tasks import profile_pin  # noqa: E402

HASH_CHARS = 16
PREFIX_CHARS = 40


class Kept(NamedTuple):
    deny_file: Optional[Path]


def path_for(ns: argparse.Namespace) -> Path:
    """The record beside projects.json: one file per project, so two hooks never write the same one. The name is a
    readable prefix of the project's name and a fixed-width hash of its exact name, so two names a disk that folds case
    or drops trailing dots would merge still give two files."""
    base = common.projects_file(ns)
    name = str(ns.project)
    digest = hashlib.sha256(name.encode("utf-8", "surrogatepass")).hexdigest()[:HASH_CHARS]
    prefix = re.sub(r"[^a-z0-9_-]", "_", name.lower())[:PREFIX_CHARS]
    return base.with_name(f"{base.name}.last-good.{prefix}-{digest}")


def _legacy_path(ns: argparse.Namespace) -> Path:
    base = common.projects_file(ns)
    safe = re.sub(r"[^\w.-]", lambda m: f"%{ord(m.group()):02x}", str(ns.project))
    return base.with_name(f"{base.name}.last-good.{safe}")


def _drop_legacy(ns: argparse.Namespace) -> None:
    """Removes the record under the older name once the current one is written, when its project is this one exactly, so
    a name a disk folds into another project's is left alone."""
    old = _legacy_path(ns)
    try:
        data = json.loads(old.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return
    if isinstance(data, dict) and data.get("project") == ns.project:
        old.unlink(missing_ok=True)


def remember(ns: argparse.Namespace, deny_file: Optional[Path]) -> None:
    """Records the deny file a config that loaded names (None: it names none), rewriting the record only when it changed
    and then removing one under the older name; a record that cannot be written is skipped and its scratch file removed, since the hook's own answer never depends on
    it. A runtime snapshot never writes it: the record is shared with the main checkout's hooks, and a snapshot's config is
    its pinned copy read beside the live file, not the live file alone (tasks/profile_pin.py). Never raises."""
    if profile_pin.in_snapshot():
        return
    scratch = None
    try:
        where = path_for(ns)
        body = (json.dumps({"project": ns.project, "deny_file": str(deny_file) if deny_file is not None else None}, indent=1)
                + "\n").encode("utf-8")
        if not (where.is_file() and where.read_bytes() == body):
            scratch = where.with_name(f"{where.name}.{os.getpid()}.tmp")
            scratch.write_bytes(body)
            os.replace(scratch, where)
        _drop_legacy(ns)
    except Exception:  # trap: a record or project name the disk rejects raises more than OSError, and a crashed hook lets the call through
        if scratch is not None:
            try:
                scratch.unlink(missing_ok=True)
            except OSError:
                pass


def recall(ns: argparse.Namespace) -> Optional[Kept]:
    """The deny file the last config that loaded named, or None when there is no record or it cannot be read (any error
    reading it): the hook then refuses as before, since without it the rules are unknown. A record under the older
    name, read only while the current one is missing, counts only when its project is this one exactly. Never raises."""
    try:
        where = path_for(ns)
        data = json.loads((where if where.exists() else _legacy_path(ns)).read_text(encoding="utf-8"))
    except Exception:
        return None
    if not isinstance(data, dict) or data.get("project") != ns.project or "deny_file" not in data:
        return None
    named = data["deny_file"]
    if named is None:
        return Kept(None)
    return Kept(Path(named)) if isinstance(named, str) and named else None
