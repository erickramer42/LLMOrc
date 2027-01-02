"""Where a session's messaging pipe is saved and read back (ADR-0013); standard library and tasks.projects only, so a hook run with python -I can import it."""

import json
import os
import re
from datetime import datetime, timezone
from pathlib import Path
from typing import Dict, Optional, Tuple

from tasks import profile_pin
from tasks.projects import ProjectError

SOCKET_VAR, TOKEN_VAR = "CLAUDE_CODE_MESSAGING_SOCKET", "CLAUDE_CODE_MESSAGING_TOKEN"
STAMP = "%Y-%m-%dT%H:%M:%SZ"
LANE_FILE = "agent_tools-lane"


def project_block(projects_file: Path, project: str, key: str):
    """The project's `key` block in the projects file, read with no check; None when it or the file cannot be read."""
    try:
        return json.loads(profile_pin.read_path(Path(projects_file)).read_text(encoding="utf-8"))["projects"][project].get(key)
    except (OSError, ValueError, KeyError, TypeError, AttributeError):
        return None


def notify_entry(projects_file: Path, project: str) -> Optional[dict]:
    return project_block(projects_file, project, "notify")


def report_inbox(projects_file: Path, project: str, coordinator: str, home: Path) -> Optional[Path]:
    """The coordinator's named inbox, where tasks.dispatch_notify sends the dispatcher's lines, when the project's
    dispatch.report_to names the coordinator (unset names it too, as tasks.dispatch_config reads it); else None."""
    entry = project_block(projects_file, project, "dispatch")
    if not coordinator or not isinstance(entry, dict) or (entry.get("report_to") or coordinator) != coordinator:
        return None
    return session_inbox(project, coordinator, home)


def inbox_path(projects_file: Path, project: str) -> Optional[Path]:
    """The project's notify.inbox_file, or None when it has no notify entry;
    raises ProjectError when the entry is malformed."""
    entry = notify_entry(projects_file, project)
    where = entry.get("inbox_file") if isinstance(entry, dict) else None
    if entry is not None and not (isinstance(where, str) and where.strip()):
        raise ProjectError(f"project {project!r}: notify takes {{\"inbox_file\": <path>}}")
    return Path(where).expanduser() if entry is not None else None


def inbox_dir(project: str, home: Path) -> Path:
    return home / ".claude" / f"{project}-inbox"


def inbox_name(name: str) -> str:
    return re.sub(r"[^\w.-]", "_", name) + ".json"


def session_inbox(project: str, session: str, home: Path) -> Path:
    return inbox_dir(project, home) / inbox_name(session)


def lane_inbox(project: str, lane: str, home: Path) -> Path:
    """The file a lane's live session saves its pipe to, under the lane's name."""
    return inbox_dir(project, home) / inbox_name(lane)


def git_dir(path: Path) -> Optional[Path]:
    """The git directory of the checkout holding path, read from its .git folder or file without running git."""
    for folder in (path, *path.parents):
        where = folder / ".git"
        if where.is_dir():
            return where
        try:
            text = where.read_text(encoding="utf-8").strip()
        except OSError:
            continue
        if text.startswith("gitdir:"):
            found = Path(text.removeprefix("gitdir:").strip())
            return found if found.is_absolute() else folder / found
        return None
    return None


def lane_name(path: Path) -> str:
    """The lane the worktree holding path is marked with (its git directory's agent_tools-lane file), or ""."""
    where = git_dir(path)
    try:
        text = (where / LANE_FILE).read_text(encoding="utf-8") if where else ""
    except OSError:
        return ""
    return text.splitlines()[0].strip() if text.strip() else ""


def is_coordinator_checkout(path: Path) -> bool:
    """Whether path is in a project's main checkout (its .git is a folder) with no lane mark: the coordinator's place (ADR-0138)."""
    where = git_dir(path)
    return where is not None and where.name == ".git" and where.is_dir() and not lane_name(path)


def pipe_alive(address: str) -> bool:
    """Whether the saved pipe or socket still exists; a session that ended leaves none."""
    try:
        return os.path.exists(address)
    except (OSError, ValueError):
        return False


def write_inbox(where: Path, env: Dict[str, str], now: datetime) -> None:
    """Saves the session's socket and token where pr-watch reads them; the file
    is the owner's alone on POSIX, and inherits its folder's access on Windows."""
    if not env.get(SOCKET_VAR) or not env.get(TOKEN_VAR):
        raise ProjectError(f"{SOCKET_VAR} and {TOKEN_VAR} must both be set: run this from "
                           "an agent session's hook")
    where.parent.mkdir(parents=True, exist_ok=True)
    part = where.with_name(where.name + ".part")
    try:
        handle = os.open(part, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(handle, "w", encoding="utf-8") as out:
            json.dump({"socket": env[SOCKET_VAR], "token": env[TOKEN_VAR],
                       "written_utc": now.astimezone(timezone.utc).strftime(STAMP)}, out)
        os.replace(part, where)
    except OSError:
        part.unlink(missing_ok=True)
        raise


def read_inbox(where: Path) -> Tuple[Optional[dict], str]:
    try:
        inbox = json.loads(where.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return None, f"no inbox file at {where}"
    except (OSError, ValueError) as exc:
        return None, f"inbox file {where} unreadable ({type(exc).__name__})"
    if not (isinstance(inbox, dict) and isinstance(inbox.get("socket"), str)
            and isinstance(inbox.get("token"), str)):
        return None, f"inbox file {where} lacks socket or token"
    return inbox, ""


SEND_TIMEOUT_S = 5.0


def _frames(token: str, contents: list) -> bytes:
    lines = [{"type": "auth", "token": token}] + [{"type": "user", "message": {"role": "user", "content": c}} for c in contents]
    return b"".join(json.dumps(x, separators=(",", ":")).encode("utf-8") + b"\n" for x in lines)


def _write(address: str, data: bytes) -> None:
    from tasks import stop_writes

    stop_writes.check("pipe send")
    if os.name == "nt":
        with open(address, "r+b") as pipe:
            pipe.write(data)
        return
    import socket

    with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as sock:
        sock.settimeout(SEND_TIMEOUT_S)
        sock.connect(address)
        sock.sendall(data)


def held(where: Path, contents: list) -> bool:
    """Whether a coordinator's restart holds the lines for the inbox `where` (ADR-0206): each sender calls this first
    and sends nothing when it is true."""
    from tasks import coord_hold

    return coord_hold.gate(where, contents)


def send_texts(where: Path, contents: list) -> str:
    """Sends the texts to the session whose inbox file is `where` with the standard library only, or holds them while
    a coordinator's restart holds that inbox; returns why not, or ""."""
    return "" if held(where, contents) else send_raw(where, contents)


def send_raw(where: Path, contents: list) -> str:
    """send_texts with no restart hold: the release of the held lines."""
    inbox, why = read_inbox(where)
    if inbox is None:
        return why
    result: list = []

    def run() -> None:
        try:
            _write(inbox["socket"], _frames(inbox["token"], contents))
        except OSError as exc:
            result.append(f"pipe {inbox['socket']} closed ({type(exc).__name__})")

    import threading

    worker = threading.Thread(target=run, daemon=True)
    worker.start()
    worker.join(SEND_TIMEOUT_S)
    return f"pipe {inbox['socket']} took no write in {SEND_TIMEOUT_S:g} s" if worker.is_alive() else "".join(result)
