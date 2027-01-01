"""A coordinator's notifier lines held from the ask for a save until the fresh session runs (ADR-0206); hook-safe."""

import json
import os
import re
from pathlib import Path
from typing import Callable, List, Optional

from tasks import notice_hold, notice_level, pipe_inbox

KIND = "restart"


def records() -> Path:
    """trap: the folder tasks.board.records_dir names, read here without importing the board, which a hook cannot."""
    return Path(os.environ.get("LLMORCH_RECORDS_DIR") or Path(__file__).resolve().parent.parent / "mcp_records")


def _slug(name: str) -> str:
    return re.sub(r"[^\w.-]", "_", name)


def path_of(project: str, coordinator: str, kind: str) -> Path:
    """<records>/coord/<project>-<coordinator>-<kind>: window.json (the lines are held), held.json and held.lock."""
    return records() / "coord" / f"{_slug(project)}-{_slug(coordinator)}-{kind}"


def _same(a, b) -> bool:
    return os.path.normcase(os.path.abspath(str(a))) == os.path.normcase(os.path.abspath(str(b)))


def _read(path: Path) -> dict:
    try:
        found = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return found if isinstance(found, dict) else {}


def window(project: str, coordinator: str) -> dict:
    return _read(path_of(project, coordinator, "window.json"))


def open_window(project: str, coordinator: str, inbox: Path, session_id: str, now_kinds=(), now_min: int = 10) -> None:
    """From the ask on, every line for the inbox is held; the socket the old session saved and the time are kept, so
    the release to the fresh session waits for an inbox written after them. A line of now_kinds (the project's
    notify.batch_now) waits at most now_min minutes (release_due). A window already open is kept with its time."""
    where = path_of(project, coordinator, "window.json")
    with notice_hold.locked(path_of(project, coordinator, "held.lock")):
        if _read(where).get("to"):
            return
        box, _ = pipe_inbox.read_inbox(Path(inbox))
        where.parent.mkdir(parents=True, exist_ok=True)
        part = where.with_name(where.name + ".part")
        part.write_text(json.dumps({"to": str(inbox), "socket": (box or {}).get("socket"), "session_id": session_id,
                                    "since": notice_hold.stamp(notice_hold.now()), "now": list(now_kinds),
                                    "now_min": now_min}), encoding="utf-8")
        os.replace(part, where)


def _now_kind(text: str, where: Path, shut: dict) -> bool:
    kinds = shut.get("now")
    return isinstance(kinds, list) and bool(kinds) and notice_level.decide(text, [], str(where), None, False, False)[0] in kinds


def _send_due(held: Path, shut: dict, deliver: Optional[Callable]) -> str:
    """Under the window's lock: sends the held lines of a now kind that waited the window's now_min to its inbox, in
    one write, oldest first, and keeps the rest; why they stay held, or ""."""
    limit = shut.get("now_min")
    if isinstance(limit, bool) or not isinstance(limit, int) or not shut.get("to"):
        return ""
    entries, at = notice_hold.read(held), notice_hold.now()
    due = [e for e in entries if e.get("now") and notice_hold.age_s(e, at) >= limit * 60]
    if not due:
        return ""
    why = (deliver or pipe_inbox.send_raw)(Path(shut["to"]), [e["text"] for e in due])
    if not why:
        notice_hold.write(held, [e for e in entries if not any(e is d for d in due)])
    return why


def release_due(project: str, coordinator: str, deliver: Optional[Callable] = None) -> str:
    """The held lines of a now kind past the window's now_min to the inbox it names, the window kept open for the
    rest; "" when sent or none is due, else why they stay held."""
    with notice_hold.locked(path_of(project, coordinator, "held.lock")):
        return _send_due(path_of(project, coordinator, "held.json"), window(project, coordinator), deliver)


def _windows() -> List[Path]:
    try:
        return sorted((records() / "coord").glob("*-window.json"))
    except OSError:
        return []


def gate(where: Path, lines: List[str]) -> bool:
    """True when a coordinator's window names the inbox `where`: the lines went into its held file, after those held
    before, and the caller sends nothing; the held lines of a now kind past the window's now_min go out then
    (_send_due). False when no window names it, or its lock stays taken (the lines are sent then, so none is lost)."""
    for found in _windows():
        shut = _read(found)
        if not _same(shut.get("to") or "", where):
            continue
        stem = found.name[:-len("window.json")]
        try:
            with notice_hold.locked(found.with_name(stem + "held.lock")):
                if not found.is_file():
                    return False
                held = found.with_name(stem + "held.json")
                at = notice_hold.stamp(notice_hold.now())
                entries = notice_hold.read(held)
                notice_hold.write(held, [*entries, *({"key": f"{at}-{len(entries) + n}", "to": str(where), "kind": KIND,
                                                      "text": t, "at": at, "now": _now_kind(t, where, shut)}
                                                     for n, t in enumerate(lines))])
                _send_due(held, shut, None)
                return True
        except TimeoutError:
            return False
    return False


def _written_since(box: dict, shut: dict) -> bool:
    """Whether the inbox was written for a session after the window's: it names a socket other than the old session's
    (a fresh process), or the same one written later than the window opened (a /clear, which keeps the process and its
    socket). An inbox neither is the old session's still, whose process a restart has stopped."""
    since, at = shut.get("since"), box.get("written_utc")
    return box.get("socket") != shut.get("socket") or (
        isinstance(since, str) and isinstance(at, str) and bool(since) and at > since)


def release(project: str, coordinator: str, deliver: Optional[Callable] = None, fresh: bool = False) -> str:
    """Sends the held lines, oldest first in one write, to the inbox the window names and closes the window; with
    fresh, only once that inbox was written for the fresh session (_written_since). "" when sent or no window is open,
    else why they stay held (the next release tries again). A releaser that dies after the send and before the write
    sends them again: a line can come twice, never not at all."""
    where = path_of(project, coordinator, "window.json")
    with notice_hold.locked(path_of(project, coordinator, "held.lock")):
        shut = _read(where)
        if not shut.get("to"):
            return ""
        to = Path(shut["to"])
        if fresh:
            box, why = pipe_inbox.read_inbox(to)
            if box is None or not _written_since(box, shut):
                return why or f"the fresh session has not written {to} yet"
        held = path_of(project, coordinator, "held.json")
        lines = [e["text"] for e in notice_hold.read(held)]
        why = (deliver or pipe_inbox.send_raw)(to, lines) if lines else ""
        if why:
            return why
        notice_hold.write(held, [])
        where.unlink(missing_ok=True)
        return ""
