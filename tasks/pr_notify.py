"""Tells an agent session each pull request newly waiting on its author or ready to merge, over that session's local messaging pipe (ADR-0013); local IPC, no network."""

import json
import os
import socket
import threading
from pathlib import Path
from typing import Callable, Dict, List, Optional, Tuple

from tasks import notice_level, pipe_inbox, pr_actions, pr_hand_check, stop_writes
from tasks.board import Board
from tasks.pipe_inbox import SOCKET_VAR, TOKEN_VAR, read_inbox, write_inbox  # noqa: F401
from tasks.projects import ProjectError, projects_path

CONNECT_TIMEOUT_S = 5.0


def _entry(board: Board, project: str) -> Optional[dict]:
    return pipe_inbox.notify_entry(Path(board.projects_file or projects_path()), project)


def inbox_file(board: Board, project: str) -> Optional[Path]:
    """The project's notify.inbox_file, or None when it has no notify entry;
    raises ProjectError when the entry is malformed."""
    return pipe_inbox.inbox_path(Path(board.projects_file or projects_path()), project)


def ci_line_on(board: Board, project: str) -> bool:
    """Whether the project's notify entry asks for one inbox line per finished workflow run (ADR-0134)."""
    entry = _entry(board, project)
    return isinstance(entry, dict) and entry.get("ci_line") is True


def _own_inbox(board: Board, project: str, key: str) -> Optional[Path]:
    where = inbox_file(board, project)
    own = (_entry(board, project) or {}).get(key)
    if own is None:
        return where
    if not (isinstance(own, str) and own.strip()):
        raise ProjectError(f"project {project!r}: notify.{key} takes a path")
    return Path(own).expanduser()


def hand_check_inbox(board: Board, project: str) -> Optional[Path]:
    """Where a blocker waiting on a hand check is told: the project's
    notify.hand_check_inbox, else its inbox_file (ADR-0106)."""
    return _own_inbox(board, project, "hand_check_inbox")


def owner_inbox(board: Board, project: str) -> Optional[Path]:
    """Where a pull request left with no one to move it is told for the owner's
    push notification: the project's notify.owner_inbox, else its inbox_file."""
    return _own_inbox(board, project, "owner_inbox")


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


def _write(address: str, data: bytes, failed: List[BaseException]) -> None:
    try:
        stop_writes.check("notify send")
        with open(address, "r+b") as pipe:
            pipe.write(data)
    except BaseException as exc:
        failed.append(exc)


def _write_pipe(address: str, data: bytes) -> None:
    failed: List[BaseException] = []
    worker = threading.Thread(target=_write, args=(address, data, failed), daemon=True)
    worker.start()
    worker.join(CONNECT_TIMEOUT_S)
    if worker.is_alive():
        raise TimeoutError(f"{address} took no write in {CONNECT_TIMEOUT_S:g} s: its session is not reading; "
                           "start the session again so its ci_inbox hook saves a fresh inbox file")
    if failed:
        raise failed[0]


def send(address: str, data: bytes) -> None:
    """Writes the bytes over one connection and closes it; raises OSError (WritesStopped while the switch is on)."""
    stop_writes.check("notify send")
    if os.name == "nt":
        _write_pipe(address, data)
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
    reason when the send failed (tried again next pass). At the project's low
    notify level a line it drops is kept as told and in the kept log, and the
    pass's line starts with KEPT (ADR-0191)."""
    try:
        where = to(board, project)
    except ProjectError as exc:
        return f"notify: {exc}"
    store = noted_path(board, project)
    if where is None or key_text in _sent(store):
        return ""
    marks: List[str] = []
    if notice_level.level(_entry(board, project)) == notice_level.LOW:
        kind, verdict, marks = notice_level.judge(text, _sent(store), str(where))
        if verdict == notice_level.KEPT:
            return _kept(board, project, store, [key_text, *also], kind, text)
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
    _keep(store, _sent(store) + [key_text, *also, *marks])
    return f"noted: {text}"


KEPT = "kept:"


def kept_log(board: Board, project: str) -> Path:
    """Where a line the project's notify level drops is kept (ADR-0191)."""
    return sent_path(board, project).with_name(f"{project}.kept.log")


def _kept(board: Board, project: str, store: Path, keys: List[str], kind: str, text: str) -> str:
    """A line the low level drops: its keys kept as told, so it is not tried again, and the line kept in the kept log."""
    store.parent.mkdir(parents=True, exist_ok=True)
    _keep(store, _sent(store) + keys)
    notice_level.keep(kept_log(board, project), kind, keys[0], text)
    return f"{KEPT} {text} (notice level low: {kind})"


def hand_check(board: Board, project: str, number: int, head: str, findings: List[int],
               notes: Optional[Dict[int, str]] = None) -> str:
    """Tells hand_check_inbox's session once per blocker and head that the
    findings wait on a hand check there, the ones told before left out
    (ADR-0106), each split-read reason (ADR-0137) after its finding; the
    pass's line from note, or ""."""
    keys = {f: f"hand-check #{number} {head} finding {f}" for f in findings}
    new = [f for f in findings if not told(board, project, keys[f])]
    if not new:
        return ""
    text = (f"pr-watch {project}: #{number} {head[:8]} waits on a hand check of findings "
            f"{', '.join(map(str, new))} (pr-hand-check-waiting)"
            + "".join(f"; finding {f} (split read): {(notes or {})[f]}"
                      for f in new if f in (notes or {})))
    return note(board, project, keys[new[0]], text, tuple(keys[f] for f in new[1:]),
                hand_check_inbox)


def hand_waiting(board: Board, project: str, number: int, head: str, waits: List[dict]) -> str:
    """The pass's line for blockers held for a hand check at head, with
    hand_check's line when it has one."""
    told = hand_check(board, project, number, head, [b["finding"] for b in waits],
                      {b["finding"]: b[pr_hand_check.NOTE] for b in waits
                       if b.get(pr_hand_check.NOTE)})
    return pr_hand_check.waiting_line(waits, head) + (f"; {told}" if told else "")


def told(board: Board, project: str, key_text: str) -> bool:
    """Whether the line for key_text was sent to the project's session before."""
    return key_text in _sent(noted_path(board, project))


def tell(board: Board, project: str, key_text: str) -> None:
    """Keeps key_text as sent, so told answers true."""
    store = noted_path(board, project)
    store.parent.mkdir(parents=True, exist_ok=True)
    _keep(store, _sent(store) + [key_text])


def merged_key(number: int, sha: str) -> str:
    """The key of the project's inbox line for a pull request merged at sha, shared by pr-watch's pass and the
    webhook so a merge told by one is not told again by the other; the lane's copy is this plus LANE_COPY."""
    return f"#{number} {sha} merged"


LANE_COPY = " lane"


def unsent(line: str) -> bool:
    """Whether a pass line from note says its send failed and will be tried again."""
    return line.startswith("notify:") and " is unsent," in line


def key(item: dict) -> str:
    return f"#{item['pr']} {item['head']} {item['need']}"


def kept_key(item: dict, kind: str) -> str:
    """The sent-store mark of an action item the low notify level dropped as kind; it lasts while the item is judged so."""
    return f"{key(item)} {KEPT} {kind}"


def _sent(where: Path) -> List[str]:
    try:
        return list(json.loads(where.read_text(encoding="utf-8"))["sent"])
    except (OSError, ValueError, KeyError, TypeError):
        return []


def _keep(where: Path, keys: List[str]) -> None:
    part = where.with_name(where.name + ".part")
    part.write_text(json.dumps({"sent": sorted(keys)}, indent=2), encoding="utf-8")
    os.replace(part, where)


def notify(board: Board, project: str,
           actions: Optional[dict]) -> Tuple[List[str], Optional[str]]:
    """Sends each pull request on the action list at the author's or the
    owner's move (merge-ready) not sent before, once. Returns the lines to log and why items stay unsent (None when none
    wait); a key leaves the sent list when its item leaves the action list. An item the project's low notify level drops
    is written to the kept log once, its line in the lines to log, and kept under kept_key, not its own key: the item is
    judged again each pass, so one whose state changes at the same head (its job ended) is sent then (ADR-0191)."""
    where = inbox_file(board, project)
    if where is None or actions is None:
        return [], None
    waiting = [i for i in actions.get("items", [])
               if i["what"] == "pull" and i["move"] in SENT_MOVES]
    store = sent_path(board, project)
    live = {key(i) for i in waiting}
    sent = _sent(store)
    before = [k for k in sent if k in live]
    new = [i for i in waiting if key(i) not in before]
    dropped: List[str] = []
    if new and notice_level.level(_entry(board, project)) == notice_level.LOW:
        held = []
        for i in new:
            kind, verdict, _ = notice_level.judge(message(i), [], str(where), i)
            if verdict == notice_level.KEPT:
                mark = kept_key(i, kind)
                if mark not in sent:
                    notice_level.keep(kept_log(board, project), kind, key(i), message(i))
                    dropped.append(f"{KEPT} {message(i)} (notice level low: {kind})")
                before.append(mark)
                held.append(id(i))
        new = [i for i in new if id(i) not in held]
    if not new:
        _keep(store, before)
        return dropped, None
    inbox, why = read_inbox(where)
    if inbox is not None:
        try:
            send(inbox["socket"], frames(inbox["token"], new))
        except OSError as exc:
            why = f"pipe {inbox['socket']} closed ({type(exc).__name__})"
    if inbox is None or why:
        _keep(store, before)
        return dropped, f"notify: {len(new)} unsent, {why}"
    _keep(store, before + [key(i) for i in new])
    return [f"notified: {message(i)}" for i in new] + dropped, None
