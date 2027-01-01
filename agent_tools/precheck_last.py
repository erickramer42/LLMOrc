"""The whole verdict of each finished precheck, kept beside the passes and keyed as one, for `precheck --last`; never a pass."""

import json
import os
import re
import tempfile
import time
from datetime import datetime
from pathlib import Path
from typing import List, NamedTuple, Optional, Tuple

from . import precheck, precheck_hook, precheck_pass

FOLDER = "precheck-last"
STEP = re.compile(r"^(\S[^:]*): (fail|error)$")
HINT = "`agent_tools precheck --last` prints this verdict again and runs no check"


class Key(NamedTuple):
    path: Path
    head: str
    base: str


def of_range(repo: str, spec: str, checker: Optional[dict], run: precheck.Runner = precheck.run_process) -> Optional[Key]:
    """The verdict key of a standalone precheck of `spec`: its pass key's name in FOLDER; None unless the range's head
    is this checkout's HEAD and the tree matches it."""
    found = precheck_pass.keyed(repo, spec, run, checker)
    return Key(found[0].parent.parent / FOLDER / found[0].name, found[1], found[2]) if found else None


def of_push(repo: str, lines: List[str], checker: Optional[dict], run: precheck.Runner = precheck.run_process) -> Optional[Key]:
    """The verdict key of a pre-push run of the pushed ref `lines`: the push's pass key; None unless every pushed ref
    is this clean checkout's HEAD."""
    if precheck_pass.where(repo, lines, run, checker) is None:
        return None
    return of_range(repo, f"{precheck_hook.DEFAULT_BASE}..HEAD", checker, run)


def failed_steps(lines: List[str]) -> List[Tuple[str, List[str]]]:
    """(name, its lines) of each step precheck.describe's `lines` say failed or errored."""
    found: List[Tuple[str, List[str]]] = []
    current: Optional[List[str]] = None
    for line in lines:
        match = STEP.match(line)
        if match:
            current = [line]
            found.append((match.group(1), current))
        elif current is not None and line.startswith("  "):
            current.append(line)
        else:
            current = None
    return found


def logs(repo: str, lines: List[str], key: Optional[Key], run: precheck.Runner = precheck.run_process,
         clock=time.time) -> List[Tuple[str, str]]:
    """(name, log path, empty when it cannot be written) of each failed step in `lines`, its lines written under the
    git directory's FOLDER, named by the verdict's key, else by the time and process."""
    steps = failed_steps(lines)
    if not steps:
        return []
    folder = key.path.parent if key else _folder(repo, run)
    stem = key.path.name if key else f"run-{int(clock())}-{os.getpid()}"
    out = []
    for i, (name, text) in enumerate(steps):
        path = folder / f"{stem}.{i}.{re.sub(r'[^A-Za-z0-9_.-]', '_', name)}.log" if folder else None
        out.append((name, path.as_posix() if path and _write(path, "\n".join(text) + "\n") else ""))
    if folder:
        _prune(folder, clock())
    return out


def tail(found: List[Tuple[str, str]]) -> List[str]:
    """The lines that end a failed verdict, so a cut tail still shows them: --last, then each failed step and its log."""
    if not found:
        return []
    return [f"failed steps and their logs ({HINT}):"] + [
        f"  {name}: {path or 'no log (the git directory cannot be written)'}" for name, path in found]


def keep(before: Optional[Key], after: Optional[Key], kind: str, status: int, lines: List[str],
         checks: Optional[dict] = None, clock=time.time) -> None:
    """Stores the verdict at `after` when its key read the same before and after the run (the same clean HEAD and
    base); a run whose tree or HEAD moved keeps nothing, and one that cannot be written removes the older verdict."""
    if before is None or before != after:
        return
    now = clock()
    record = {"at": now, "kind": kind, "status": status, "head": after.head, "base": after.base, "lines": list(lines),
              **({"checks": checks} if checks is not None else {})}
    if not _write(after.path, json.dumps(record, sort_keys=True) + "\n"):
        try:
            after.path.unlink(missing_ok=True)
        except OSError:
            pass
    _prune(after.path.parent, now)


def last(keys: List[Optional[Key]], clock=time.time) -> Optional[dict]:
    """The newest kept verdict of the keys still kept (a day), each read only at its own HEAD and base."""
    now, found = clock(), []
    for key in keys:
        record = _read(key.path) if key else None
        if (record and (record.get("head"), record.get("base")) == (key.head, key.base)
                and isinstance(record.get("at"), (int, float)) and 0 <= now - record["at"] <= precheck_pass.KEEP):
            found.append(record)
    return max(found, key=lambda kept: kept["at"]) if found else None


def heading(record: dict, clock=time.time) -> str:
    """The line before a kept verdict: which run, how long ago, at which HEAD and base, its exit."""
    age = max(0, int(clock() - record["at"]))
    ago = f"{age // 60} min" if age >= 60 else f"{age} s"
    when = datetime.fromtimestamp(record["at"]).strftime("%Y-%m-%d %H:%M")
    return (f"precheck --last: the {record.get('kind', 'range')} precheck that finished {ago} ago ({when}) at HEAD "
            f"{record['head'][:12]} over base {record['base'][:12]}, exit {record.get('status', 1)}; no check ran now")


NONE = ("precheck --last: none is kept for this HEAD and base (no finished precheck of this clean HEAD at this base "
        "and check set in the last day; an uncommitted change or another HEAD has none): run precheck")


def _read(path: Path) -> Optional[dict]:
    try:
        value = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    return value if isinstance(value, dict) and isinstance(value.get("lines"), list) else None


def _folder(repo: str, run: precheck.Runner) -> Optional[Path]:
    code, out = run(["git", "--no-optional-locks", "-C", repo, "rev-parse", "--path-format=absolute", "--git-common-dir"],
                    repo, None)
    return Path(out.strip()) / FOLDER if code == 0 and out.strip() else None


def _write(path: Path, text: str) -> bool:
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        handle, temp = tempfile.mkstemp(dir=path.parent, prefix=".tmp.")
        with os.fdopen(handle, "w", encoding="utf-8") as out:
            out.write(text)
        os.replace(temp, path)
    except OSError:
        return False
    return True


def _prune(folder: Path, now: float) -> None:
    """Drops every file of the folder last written over a day ago; a write time a moment ahead of the clock, as the
    file system may stamp one just written, is kept."""
    try:
        names = list(folder.iterdir())
    except OSError:
        return
    for path in names:
        try:
            if now - path.stat().st_mtime > precheck_pass.KEEP:
                path.unlink(missing_ok=True)
        except OSError:
            continue
