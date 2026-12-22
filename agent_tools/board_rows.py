"""One row of a project's coordination table replaced in place, found by its first cell; no model."""

import difflib
import subprocess
from dataclasses import dataclass
from pathlib import Path

from agent_tools import lane_config


@dataclass
class Edit:
    path: Path
    key: str
    line_no: int
    old: str
    new: str
    before: str
    after: str
    tracked: bool
    written: bool = False
    dropped: str = ""


def cells(line: str) -> list[str]:
    return [c.strip() for c in line.strip().strip("|").split("|")]


def _is_rule(line: str) -> bool:
    return all(c and set(c) <= set("-: ") for c in cells(line))


def table_rows(lines: list[str], section: str) -> dict:
    """Each data row's first cell and its 1-based line numbers, from the section's table."""
    heading = next((i for i, line in enumerate(lines) if line.strip() == section), None)
    if heading is None:
        raise lane_config.LaneConfigError(f"no {section} heading in the file: add it, or set board.section")
    rows: dict = {}
    seen = 0
    for i in range(heading + 1, len(lines)):
        line = lines[i]
        if line.startswith("#"):
            break
        if not line.startswith("|"):
            if seen:
                break
            continue
        seen += 1
        if seen == 1 or _is_rule(line):
            continue
        rows.setdefault(cells(line)[0], []).append(i + 1)
    return rows


def new_row(old: str, key: str, text: str, limit: int, field: str | None = None,
            header: list | None = None) -> tuple[str, str]:
    """The replacement row: a whole row whose first cell is the key, else the old row with its last cell (or `field`'s) set, the text cut at a clause to fit `limit`; the row and the tail cut off."""
    if "\n" in text or "\r" in text:
        raise lane_config.LaneConfigError("the text is one line: join it, or write it as a cell")
    if text.startswith("|"):
        if cells(text)[0] != key:
            raise lane_config.LaneConfigError(
                f"the row's first cell is {cells(text)[0]!r}, not {key!r}: start it with | {key} |")
        if len(text) > limit:
            raise lane_config.LaneConfigError(f"the row is {len(text)} characters, the limit is {limit}: "
                                              f"shorten the row")
        return text, ""
    if "|" in text:
        raise lane_config.LaneConfigError("a | in the text splits the cell: write it as /, or pass "
                                          "the whole row starting with |")
    parts = cells(old)
    names = [h.lower() for h in header or []]
    at = len(parts) - 1
    if field:
        if field.lower() not in names[1:] or names.index(field.lower()) >= len(parts):
            raise lane_config.LaneConfigError(f"no field {field!r}: the fields are {', '.join((header or [])[1:])}")
        at = names.index(field.lower())
    parts[at] = ""
    room = limit - len(_row(parts))
    if room < 4:
        raise lane_config.LaneConfigError(f"the other cells leave {max(room, 0)} of {limit} characters: "
                                          f"shorten the row's other cells")
    parts[at], dropped = _shorten(text, room)
    return _row(parts), dropped


def _row(parts: list[str]) -> str:
    return "| " + " | ".join(parts) + " |"


def _shorten(text: str, room: int) -> tuple[str, str]:
    """The text cut at its last clause or word inside `room` characters and ended with `...`, and the tail cut off."""
    if len(text) <= room:
        return text, ""
    kept = text[:room - 3]
    for stop in ("; ", " "):
        at = kept.rfind(stop)
        if at > len(kept) // 2:
            kept = kept[:at]
            break
    kept = kept.rstrip(" ;,")
    return kept + "...", text[len(kept):].strip(" ;,")


def header_of(lines: list[str], section: str) -> list[str]:
    """The section's table header cells."""
    heading = next((i for i, x in enumerate(lines) if x.strip() == section), 0)
    return cells(next((x for x in lines[heading + 1:] if x.startswith("|")), ""))


def is_tracked(path: Path) -> bool:
    done = subprocess.run(["git", "-C", str(path.parent), "ls-files", "--error-unmatch", "--", path.name],
                          capture_output=True, check=False)
    return done.returncode == 0


def plan(root: Path, config: dict, key: str, text: str, field: str | None = None) -> Edit:
    """The edit to the board file, or a LaneConfigError naming the fix."""
    rel = config["file"]
    path = root / rel
    try:
        before = path.read_bytes().decode("utf-8")
    except OSError:
        raise lane_config.LaneConfigError(f"no such file: {rel}: set board.file in lanes.json") from None
    lines = before.splitlines(keepends=True)
    if len(lines) > config["max_lines"]:
        raise lane_config.LaneConfigError(
            f"{rel} has {len(lines)} lines, the limit is {config['max_lines']}: trim it before editing a row")
    rows = table_rows([x.rstrip("\r\n") for x in lines], config["section"])
    if key not in rows:
        raise lane_config.LaneConfigError(f"no row {key!r} under {config['section']}: the keys are "
                                          f"{', '.join(rows) or 'none'}")
    if len(rows[key]) > 1:
        numbers = ", ".join(str(n) for n in rows[key])
        raise lane_config.LaneConfigError(f"the key {key!r} is on lines {numbers}: delete the duplicate")
    index = rows[key][0] - 1
    old = lines[index].rstrip("\r\n")
    ending = lines[index][len(old):]
    new, dropped = new_row(old, key, text, config["max_line_chars"], field, header_of(lines, config["section"]))
    after = "".join(lines[:index]) + new + ending + "".join(lines[index + 1:])
    return Edit(path, key, rows[key][0], old, new, before, after, is_tracked(path), dropped=dropped)


def diff(edit: Edit) -> list[str]:
    name = edit.path.name
    return list(difflib.unified_diff(edit.before.splitlines(), edit.after.splitlines(),
                                     f"a/{name}", f"b/{name}", lineterm="", n=0))


def write(edit: Edit) -> None:
    edit.path.write_bytes(edit.after.encode("utf-8"))
    edit.written = True
