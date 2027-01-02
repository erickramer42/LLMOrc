"""The zero-writes switch: STOP_WRITES files in the records directory that every outward write checks first (ADR-0103)."""

import json
import logging
from pathlib import Path
from typing import Dict, List, Optional

from tasks.board import records_dir
from tasks.projects import projects_path

NAME = "STOP_WRITES"
LOG_NAME = "stop_writes.log"
log = logging.getLogger("tasks.stop_writes")
_said: Dict[str, str] = {}


class WritesStopped(OSError):
    """An outward write was refused because the switch is on; nothing was sent."""


def _flag(path: Path) -> Optional[str]:
    """The path's text when it exists, "" for a flag with no text, None when absent; an unreadable path raises OSError."""
    try:
        return path.read_text(encoding="utf-8", errors="replace").strip()
    except FileNotFoundError:
        return None


def _projects_of(repo: str) -> Optional[List[str]]:
    """The projects whose key is repo: the github repository, or the project's name for one that names none (a git host)."""
    try:
        entries = json.loads(projects_path().read_text(encoding="utf-8")).get("projects", {})
        return [n for n, e in entries.items() if isinstance(e, dict) and (e.get("github") or n).lower() == repo.lower()]
    except (OSError, ValueError, AttributeError):
        return None


def _switch_files(root: Path) -> List[Path]:
    """The exact-case STOP_WRITES.<name> files in root, never the case-insensitive match of stop_writes.log."""
    return sorted(p for p in root.iterdir() if p.name.startswith(f"{NAME}."))


def _project_flags(root: Path, project: Optional[str], repo: Optional[str]) -> List[Path]:
    if project:
        return [root / f"{NAME}.{project}"]
    if not repo:
        return []
    names = _projects_of(repo)
    return [root / f"{NAME}.{n}" for n in names] if names else _switch_files(root)


def reason(project: Optional[str] = None, repo: Optional[str] = None, records: Optional[Path] = None) -> Optional[str]:
    """Why writes are stopped for the project (or the repo's project), or None; an unreadable records directory counts as stopped."""
    root = Path(records) if records else records_dir()
    try:
        if not root.is_dir():
            return None
        found = [(p, _flag(p)) for p in [root / NAME] + _project_flags(root, project, repo)]
    except OSError as exc:
        return f"the records directory {root} is unreadable ({type(exc).__name__}): writes count as stopped"
    for path, text in found:
        if text is not None:
            return f"{path.name} is set" + (f": {text}" if text else "")
    return None


def check(site: str, project: Optional[str] = None, repo: Optional[str] = None,
          records: Optional[Path] = None, disarm: bool = False) -> None:
    """Raises WritesStopped when the switch is on for the project; logs a stopped write once per reason change. `disarm` is
    the one write the switch lets through, logged the same way: `stop-writes on --disarm` turning auto-merge off, which
    only takes a merge away."""
    why = reason(project, repo, records)
    if why is None:
        _said.pop(site, None)
        return
    if _said.get(site) != why:
        _said[site] = why
        log.warning("stop-writes: %s %s: %s", site, "let through" if disarm else "refused", why)
        _append(site + (" (let through)" if disarm else ""), why, records)
    if not disarm:
        raise WritesStopped(f"{site} refused: {why}")


def _append(site: str, why: str, records: Optional[Path]) -> None:
    try:
        with open((Path(records) if records else records_dir()) / LOG_NAME, "a", encoding="utf-8", newline="\n") as out:
            out.write(f"{site}: {why}\n")
    except OSError:
        return


def project_set(project: str, records: Optional[Path] = None) -> bool:
    """Whether the project's own STOP_WRITES.<project> file is there; an unreadable one counts as set."""
    try:
        return _flag((Path(records) if records else records_dir()) / f"{NAME}.{project}") is not None
    except OSError:
        return True


def set_switch(on: bool, project: Optional[str] = None, text: str = "", records: Optional[Path] = None) -> str:
    root = Path(records) if records else records_dir()
    path = root / (f"{NAME}.{project}" if project else NAME)
    if on:
        root.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")
        return f"writes stopped: {path}"
    path.unlink(missing_ok=True)
    return f"writes allowed: {path} removed"


def status(records: Optional[Path] = None) -> List[str]:
    """One line per switch file set, or a single line saying writes are on."""
    root = Path(records) if records else records_dir()
    try:
        files = [root / NAME] + _switch_files(root) if root.is_dir() else []
        lines = [f"{p.name}: set" + (f" ({_flag(p)})" if _flag(p) else "") for p in files if p.is_file()]
    except OSError as exc:
        return [f"the records directory {root} is unreadable ({type(exc).__name__}): writes count as stopped"]
    return lines or ["no switch is set: writes are allowed"]
