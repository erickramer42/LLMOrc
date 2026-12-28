"""A coordination board's row set or added and its one-time replace, trimmed to fit and refused past its limits."""

import contextlib
import os
import tempfile
import time
from dataclasses import dataclass, field
from pathlib import Path

from agent_tools import board_check, board_rows, stale_lock

FILLER = "-"
LOCK_WAIT_S = 10.0
LOCK_STALE_S = 60.0


class BoardEditError(ValueError):
    """The edit cannot be made inside the board's limits; the message names the fix."""


@dataclass
class Outcome:
    status: int
    lines: list = field(default_factory=list)
    written: bool = False


def _bounds(lines: list[str], heading: str) -> tuple[int, int] | None:
    start = next((i for i, line in enumerate(lines) if line.rstrip() == heading.rstrip()), None)
    if start is None:
        start = next((i for i, line in enumerate(lines) if board_check.same_heading(line, heading)), None)
    if start is None:
        return None
    end = next((i for i in range(start + 1, len(lines)) if lines[i].startswith("## ")), len(lines))
    return start, end


def set_row(text: str, r: board_check.Rules, key: str, task: str, given: dict | None = None) -> str:
    """The row keyed `key` with its last cell set to `task` and any named middle cells set; a missing row is added
    after the table's last row, its other cells `-`."""
    given = given or {}
    columns = r.columns or ("key", "task")
    unknown = sorted(set(given) - set(columns[1:-1]))
    if unknown:
        raise BoardEditError(f"no column {unknown[0]!r}; the middle columns are {', '.join(columns[1:-1]) or 'none'}")
    if any("|" in v or "\n" in v or "\r" in v for v in (key, task, *given.values())):
        raise BoardEditError("text must not contain '|' or a line break: write a | as /")
    lines = text.split("\n")
    bounds = _bounds(lines, r.section)
    if bounds is None:
        raise BoardEditError(f"no {r.section!r} section: add it, or set board.section")
    start, end = bounds
    last = start
    for i in range(start + 1, end):
        if not lines[i].startswith("|"):
            continue
        last = i
        cells = board_rows.cells(lines[i])
        if cells and cells[0] == key and len(cells) >= 2:
            middle = [given.get(c, cells[n]) if n < len(cells) - 1 else given.get(c, FILLER)
                      for n, c in enumerate(columns[1:-1], 1)]
            lines[i] = _row([key, *middle, task])
            return "\n".join(lines)
    lines.insert(last + 1, _row([key, *(given.get(c, FILLER) for c in columns[1:-1]), task]))
    return "\n".join(lines)


def add_line(text: str, section: str, line: str) -> str:
    """The text with `line` appended under the `## section` heading, after that section's last non-blank line."""
    if "\n" in line or "\r" in line or not line.strip():
        raise BoardEditError("the line is one non-empty line: join it")
    section = section.strip()
    heading = section if section.startswith("## ") else f"## {section}"
    lines = text.split("\n")
    bounds = _bounds(lines, heading)
    if bounds is None:
        raise BoardEditError(f"no {heading!r} section: name an existing one")
    start, end = bounds
    last = max((i for i in range(start + 1, end) if lines[i].strip()), default=start)
    lines.insert(last + 1, line)
    return "\n".join(lines)


def _row(cells: list[str]) -> str:
    return "| " + " | ".join(cells) + " |"


def replace_once(text: str, old: str, new: str) -> str:
    count = text.count(old)
    if count != 1:
        raise BoardEditError(f"<old> found {count} times, need exactly 1")
    return text.replace(old, new)


def trim_once(text: str, r: board_check.Rules) -> tuple[str, str] | None:
    """The text with the trim section's longest clause-holding line cut at its last '; ', and the cut clause;
    None when no line can be cut. A line holding a keep word is never cut."""
    if not r.trim:
        return None
    lines = text.split("\n")
    bounds = _bounds(lines, r.trim)
    if bounds is None:
        return None
    keep = tuple(w.lower() for w in r.trim_keep)
    found = [i for i in range(bounds[0] + 1, bounds[1])
             if board_check.CLAUSE in lines[i] and not any(w in lines[i].lower() for w in keep)]
    if not found:
        return None
    i = max(found, key=lambda k: len(lines[k]))
    old = lines[i].rstrip()
    stop = "." if old.endswith(".") else ""
    lines[i] = old[:old.rfind(board_check.CLAUSE)].rstrip() + stop
    return "\n".join(lines), old[old.rfind(board_check.CLAUSE):].strip()


def fit(text: str, r: board_check.Rules) -> tuple[str | None, list[str]]:
    """The text trimmed clause by clause until it fits max_bytes, and the clauses cut; None when it cannot fit."""
    cut = []
    while r.max_bytes and len(text.encode("utf-8")) > r.max_bytes:
        step = trim_once(text, r)
        if step is None:
            return None, cut
        text, dropped = step
        cut.append(dropped)
    return text, cut


def _limits(text: str, r: board_check.Rules) -> set:
    lines = text.splitlines()
    found = {f"lines over {r.max_lines}"} if len(lines) > r.max_lines else set()
    if r.max_bytes and len(text.encode("utf-8")) > r.max_bytes:
        found.add(f"bytes over {r.max_bytes}")
    return found | {f"line over {r.max_line_chars} chars: {line[:40]}" for line in lines if len(line) > r.max_line_chars}


def read(path: Path) -> tuple[str, str]:
    raw = path.read_bytes().decode("utf-8")
    eol = "\r\n" if "\r\n" in raw else "\n"
    return raw.replace("\r\n", "\n"), eol


def write(path: Path, text: str, eol: str) -> None:
    fd, name = tempfile.mkstemp(dir=path.parent, prefix=path.name + ".", suffix=".tmp")
    try:
        with os.fdopen(fd, "wb") as handle:
            handle.write(text.replace("\n", eol).encode("utf-8"))
        os.replace(name, path)
    except BaseException:
        with contextlib.suppress(OSError):
            os.unlink(name)
        raise


@contextlib.contextmanager
def locked(path: Path, wait: float = LOCK_WAIT_S, stale: float = LOCK_STALE_S):
    """Hold the board's lock file (created exclusively beside it) for the read-edit-write; a lock older than
    `stale` seconds is a crashed edit's and is broken; BlockingIOError when it stays held past `wait`."""
    lock = path.with_name(path.name + ".lock")
    end = time.monotonic() + wait
    while True:
        try:
            os.close(os.open(lock, os.O_CREAT | os.O_EXCL | os.O_WRONLY))
            break
        except FileNotFoundError:
            yield
            return
        except (FileExistsError, PermissionError):
            if stale_lock.break_stale(lock, stale):
                continue
            if time.monotonic() >= end:
                raise BlockingIOError(f"{lock.name} is held by another edit") from None
            time.sleep(0.05)
    try:
        yield
    finally:
        with contextlib.suppress(OSError):
            lock.unlink()


def apply(path: Path, r: board_check.Rules, edit, form: bool = False, root=None) -> Outcome:
    """The edit written when it adds no broken limit after trimming, and with `form` no shape problem the old board
    did not have, nor, given `root`, a branch it names that git lacks or the trunk holds; the file is untouched
    otherwise."""
    try:
        with locked(path):
            return _apply(path, r, edit, form, root)
    except BlockingIOError as exc:
        return Outcome(1, [f"refused: {exc}: retry"])


def _apply(path: Path, r: board_check.Rules, edit, form: bool, root=None) -> Outcome:
    try:
        text, eol = read(path)
    except OSError:
        return Outcome(2, [f"refused: no such file: {r.file}: set board.file in lanes.json"])
    before = _limits(text, r)
    try:
        new = edit(text)
    except BoardEditError as exc:
        return Outcome(1, [f"refused: {exc}"])
    new, cut = fit(new, r)
    lines = [f"trimmed from {r.trim}: {c}" for c in cut]
    if new is None:
        return Outcome(1, lines + [f"refused: still over {r.max_bytes} bytes, file unchanged"])
    added = sorted(_limits(new, r) - before) + (board_check.new_form_problems(text, new, r) if form else [])
    if form and root is not None:
        added += board_check.new_branch_problems(text, new, r, root)
    if added:
        return Outcome(1, lines + ["refused, file unchanged: " + "; ".join(added)])
    if new == text:
        return Outcome(0, lines + ["no change"])
    write(path, new, eol)
    return Outcome(0, lines + [f"ok: {len(new.encode('utf-8'))} bytes, {len(new.splitlines())} lines"], True)
