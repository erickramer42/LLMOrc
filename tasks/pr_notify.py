"""Tells an agent session each pull request newly waiting on its author or ready to merge, over that session's local messaging pipe (ADR-0013); local IPC, no network."""

import json
import os
import socket
from datetime import datetime, timezone
from pathlib import Path
from typing import Callable, Dict, List, Optional, Tuple

from tasks import pr_actions, pr_hand_check, stop_writes
from tasks.board import STAMP, Board
from tasks.projects import ProjectError, projects_path

SOCKET_VAR, TOKEN_VAR = "CLAUDE_CODE_MESSAGING_SOCKET", "CLAUDE_CODE_MESSAGING_TOKEN"
CONNECT_TIMEOUT_S = 5.0


def _entry(board: Board, project: str) -> Optional[dict]:
    path = Path(board.projects_file or projects_path())
    try:
        return json.loads(path.read_text(encoding="utf-8"))["projects"][project].get("notify")
    except (OSError, ValueError, KeyError, TypeError, AttributeError):
        return None


def inbox_file(board: Board, project: str) -> Optional[Path]:
    """The project's notify.inbox_file, or None when it has no notify entry;
    raises ProjectError when the entry is malformed."""
    entry = _entry(board, project)
    where = entry.get("inbox_file") if isinstance(entry, dict) else None
    if entry is not None and not (isinstance(where, str) and where.strip()):
        raise ProjectError(f"project {project!r}: notify takes {{\"inbox_file\": <path>}}")
    return Path(where).expanduser() if entry is not None else None


def ci_line_on(board: Board, project: str) -> bool:
    """Whether the project's notify entry asks for one inbox line per finished workflow run (ADR-0134)."""
    entry = _entry(board, project)
    return isinstance(entry, dict) and entry.get("ci_line") is True


def hand_check_inbox(board: Board, project: str) -> Optional[Path]:
    """Where a blocker waiting on a hand check is told: the project's
    notify.hand_check_inbox, else its inbox_file (ADR-0106)."""
    where = inbox_file(board, project)
    own = (_entry(board, project) or {}).get("hand_check_inbox")
    if own is None:
        return where
    if not (isinstance(own, str) and own.strip()):
        raise ProjectError(f"project {project!r}: notify.hand_check_inbox takes a path")
    return Path(own).expanduser()


def write_inbox(where: Path, env: Dict[str, str], now: datetime) -> None:
    """Saves the session's socket and token where pr-watch reads them; the file
    is the owner's alone on POSIX, and inherits its folder's access on Windows."""
    if not env.get(SOCKET_VAR) or not env.get(TOKEN_VAR):
        raise ProjectError(f"{SOCKET_VAR} and {TOKEN_VAR} must both be set: run this from "
                           "an agent session's hook")
    where.parent.mkdir(parents=True, exist_ok=True)
    part = where.with_name(where.name + ".part")
    handle = os.open(part, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(handle, "w", encoding="utf-8") as out:
        json.dump({"socket": env[SOCKET_VAR], "token": env[TOKEN_VAR],
                   "written_utc": now.astimezone(timezone.utc).strftime(STAMP)}, out)
    os.replace(part, where)


MERGE_READY = "merge-ready: approved and green"
SENT_MOVES = (pr_actions.AUTHOR, pr_actions.OWNER)


def message(item: dict) -> str:
    merge = item.get("move") == pr_actions.OWNER and item["need"] == pr_actions.MERGE_IT
    need = MERGE_READY if merge else item["need"]
    return f"#{item['pr']} {item['head'][:8]} | {need} | {item['state']}"


def frames(token: str, items: List[dict]) -> bytes:
    """The NDJSON the pipe takes: the auth line, then one user message per item."""
    return texts(token, [message(i) for i in items])


def texts(token: str, contents: List[str]) -> bytes:
    """The auth line, then one user message per text."""
    lines = [{"type": "auth", "token": token}] + [
        {"type": "user", "message": {"role": "user", "content": c}} for c in contents]
    return b"".join(json.dumps(line, separators=(",", ":")).encode("utf-8") + b"\n"
                    for line in lines)


def send(address: str, data: bytes) -> None:
    """Writes the bytes over one connection and closes it; raises OSError (WritesStopped while the switch is on)."""
    stop_writes.check("notify send")
    if os.name == "nt":
        with open(address, "r+b") as pipe:
            pipe.write(data)
        return
    with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as sock:
        sock.settimeout(CONNECT_TIMEOUT_S)
        sock.connect(address)
        sock.sendall(data)


def sent_path(board: Board, project: str) -> Path:
    return pr_actions.path(board, project).with_name(f"{project}.notified.json")


def noted_path(board: Board, project: str) -> Path:
    return sent_path(board, project).with_name(f"{project}.noted.json")


def note(board: Board, project: str, key_text: str, text: str, also: Tuple[str, ...] = (),
         to: Callable[[Board, str], Optional[Path]] = inbox_file) -> str:
    """Sends one line to the session at to's inbox once per key_text, kept
    with the keys in also in its own store; returns the pass's line, "" when
    none was due, no inbox is configured or the line was sent before, and the
    reason when the send failed (tried again next pass)."""
    try:
        where = to(board, project)
    except ProjectError as exc:
        return f"notify: {exc}"
    store = noted_path(board, project)
    if where is None or key_text in _sent(store):
        return ""
    inbox, why = read_inbox(where)
    if inbox is not None:
        try:
            send(inbox["socket"], texts(inbox["token"], [text]))
        except stop_writes.WritesStopped as exc:
            why = str(exc)
        except OSError as exc:
            why = f"pipe {inbox['socket']} closed ({type(exc).__name__})"
    if inbox is None or why:
        return f"notify: the line for {key_text} is unsent, {why}"
    store.parent.mkdir(parents=True, exist_ok=True)
    _keep(store, _sent(store) + [key_text, *also])
    return f"noted: {text}"


def hand_check(board: Board, project: str, number: int, head: str, findings: List[int]) -> str:
    """Tells hand_check_inbox's session once per blocker and head that the
    findings wait on a hand check there, the ones told before left out
    (ADR-0106); the pass's line from note, or ""."""
    keys = {f: f"hand-check #{number} {head} finding {f}" for f in findings}
    new = [f for f in findings if not told(board, project, keys[f])]
    if not new:
        return ""
    text = (f"pr-watch {project}: #{number} {head[:8]} waits on a hand check of findings "
            f"{', '.join(map(str, new))} (pr-hand-check-waiting)")
    return note(board, project, keys[new[0]], text, tuple(keys[f] for f in new[1:]),
                hand_check_inbox)


def hand_waiting(board: Board, project: str, number: int, head: str, waits: List[dict]) -> str:
    """The pass's line for blockers held for a hand check at head, with
    hand_check's line when it has one."""
    told = hand_check(board, project, number, head, [b["finding"] for b in waits])
    return pr_hand_check.waiting_line(waits, head) + (f"; {told}" if told else "")


def told(board: Board, project: str, key_text: str) -> bool:
    """Whether the line for key_text was sent to the project's session before."""
    return key_text in _sent(noted_path(board, project))


def tell(board: Board, project: str, key_text: str) -> None:
    """Keeps key_text as sent, so told answers true."""
    store = noted_path(board, project)
    store.parent.mkdir(parents=True, exist_ok=True)
    _keep(store, _sent(store) + [key_text])


def key(item: dict) -> str:
    return f"#{item['pr']} {item['head']} {item['need']}"


def _sent(where: Path) -> List[str]:
    try:
        return list(json.loads(where.read_text(encoding="utf-8"))["sent"])
    except (OSError, ValueError, KeyError, TypeError):
        return []


def _keep(where: Path, keys: List[str]) -> None:
    part = where.with_name(where.name + ".part")
    part.write_text(json.dumps({"sent": sorted(keys)}, indent=2), encoding="utf-8")
    os.replace(part, where)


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


def notify(board: Board, project: str,
           actions: Optional[dict]) -> Tuple[List[str], Optional[str]]:
    """Sends each pull request on the action list at the author's or the
    owner's move (merge-ready) not sent before, once. Returns the lines to log and why items stay unsent (None when none
    wait); a key leaves the sent list when its item leaves the action list."""
    where = inbox_file(board, project)
    if where is None or actions is None:
        return [], None
    waiting = [i for i in actions.get("items", [])
               if i["what"] == "pull" and i["move"] in SENT_MOVES]
    store = sent_path(board, project)
    live = {key(i) for i in waiting}
    before = [k for k in _sent(store) if k in live]
    new = [i for i in waiting if key(i) not in before]
    if not new:
        _keep(store, before)
        return [], None
    inbox, why = read_inbox(where)
    if inbox is not None:
        try:
            send(inbox["socket"], frames(inbox["token"], new))
        except OSError as exc:
            why = f"pipe {inbox['socket']} closed ({type(exc).__name__})"
    if inbox is None or why:
        _keep(store, before)
        return [], f"notify: {len(new)} unsent, {why}"
    _keep(store, before + [key(i) for i in new])
    return [f"notified: {message(i)}" for i in new], None
