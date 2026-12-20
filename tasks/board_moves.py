"""A pull request read's diff cut to its unmatched lines: moved lines dropped, the rest as sub-hunks with context, more around where moved code landed; git through the project, no network."""

import re
from typing import Callable, Dict, List, NamedTuple, Optional, Set, Tuple

from tasks import board_context
from tasks.projects import ProjectError

KEPT_CONTEXT = 3
_RANGES = re.compile(r"-(\d+),(\d+) \+(\d+),(\d+)")


class Row(NamedTuple):
    """One line of a file's change in order: its sign, the old-side and new-side numbers it
    stands at (the next line's, for a line the other side lacks), and its text with its end."""
    sign: str
    old: int
    new: int
    text: str


def ranges(key: str) -> Tuple[int, int, int, int]:
    """A hunk key's (old start, old count, new start, new count)."""
    m = _RANGES.fullmatch(key)
    if not m:
        raise ProjectError(f"not a hunk range: {key!r}")
    return int(m.group(1)), int(m.group(2)), int(m.group(3)), int(m.group(4))


def _text_lines(text: str) -> Tuple[List[str], bool]:
    lines = text.split("\n")
    if lines[-1] == "":
        return lines[:-1], True
    return lines, False


def _changes(hunks: List[Tuple[str, List[str]]]) -> Tuple[Dict[int, List[Tuple[int, str]]], Set[int]]:
    """The removed lines of the hunks by the head line each sat before, and the added head lines."""
    removed: Dict[int, List[Tuple[int, str]]] = {}
    added: Set[int] = set()
    for key, body in hunks:
        o, _, n, _ = ranges(key)
        for line in body[1:]:
            tag = line[:1]
            if tag == "-":
                removed.setdefault(max(n, 1), []).append((o, line[1:]))
                o += 1
            elif tag == "+":
                added.add(n)
                n += 1
            elif tag != "\\":
                n += 1
                o += 1
    return removed, added


def rows(hunks: List[Tuple[str, List[str]]], head: str) -> List[Row]:
    """The file's whole change as rows: each head line, the removed lines before the head line
    they sat before, and old-side numbers that follow the removed lines."""
    removed, added = _changes(hunks)
    lines, ended = _text_lines(head) if head else ([], True)
    out: List[Row] = []
    o = 1
    for k in range(1, len(lines) + 2):
        for number, text in removed.get(k, []):
            out.append(Row("-", number, k, text))
            o = number + 1
        if k > len(lines):
            break
        text = lines[k - 1] + "\n"
        if k == len(lines) and not ended:
            text += "\\ No newline at end of file\n"
        out.append(Row("+" if k in added else " ", o, k, text))
        o += k not in added
    return out


def _numbers(spans: List[List[int]]) -> Set[int]:
    return {n for start, end in spans for n in range(start, end + 1)}


def _dropped(row: Row, gone: Set[Tuple[str, int]]) -> bool:
    return (row.sign, row.old if row.sign == "-" else row.new) in gone


def shown(table: List[Row], gone: Set[Tuple[str, int]], context: int,
          quiet: Optional[Set[int]] = None) -> List[int]:
    """The rows a read shows: each change not dropped with KEPT_CONTEXT unchanged rows around it,
    and `context` unchanged rows around each stretch of dropped added rows, except the added
    rows numbered in `quiet` (a rewritten path), which get none."""
    keep: Set[int] = set()
    quiet = quiet or set()

    def around(i: int, count: int, step: int) -> None:
        j = i + step
        while 0 <= j < len(table) and table[j].sign == " " and count > 0:
            keep.add(j)
            j += step
            count -= 1

    def loud(i: int) -> bool:
        row = table[i]
        return row.sign == "+" and _dropped(row, gone) and row.new not in quiet
    for i, row in enumerate(table):
        if row.sign == " ":
            continue
        if not _dropped(row, gone):
            keep.add(i)
            around(i, KEPT_CONTEXT, -1)
            around(i, KEPT_CONTEXT, 1)
        elif loud(i):
            if i == 0 or not loud(i - 1):
                around(i, context, -1)
            if i + 1 == len(table) or not loud(i + 1):
                around(i, context, 1)
    return sorted(keep)


def hunks(table: List[Row], keep: List[int]) -> List[List[str]]:
    """The shown rows as hunks, one per stretch of rows that follow each other."""
    out: List[List[str]] = []
    runs: List[List[Row]] = []
    last: Optional[int] = None
    for i in keep:
        if last is None or i != last + 1:
            runs.append([])
        runs[-1].append(table[i])
        last = i
    for run in runs:
        old = [r for r in run if r.sign != "+"]
        new = [r for r in run if r.sign != "-"]
        old_at = old[0].old if old else run[0].old - 1
        new_at = new[0].new if new else run[0].new - 1
        out.append([f"@@ -{old_at},{len(old)} +{new_at},{len(new)} @@\n"]
                   + [r.sign + r.text for r in run])
    return out


def reduce(text: str, moves: dict, show: Callable[[str], str]) -> str:
    """The diff cut as the plan says: per file the header when the plan keeps it or any row
    shows, and the shown rows as hunks numbered on both sides; ProjectError when the plan names a
    file the diff does not have."""
    files = moves["files"]
    out: List[str] = []
    seen: Set[str] = set()
    for f in board_context.file_diffs(text):
        spec = files.get(f.path)
        if spec is None:
            continue
        seen.add(f.path)
        gone = {("-", n) for n in _numbers(spec["old"])} | {("+", n) for n in _numbers(spec["new"])}
        table = rows(f.hunks, "" if f.deleted else show(f.path))
        cut = hunks(table, shown(table, gone, moves["context"], _numbers(spec.get("quiet", []))))
        if cut or spec["header"]:
            out += f.header
            for body in cut:
                out += body
    missing = sorted(set(files) - seen)
    if missing:
        raise ProjectError("moves names files the diff does not have: " + ", ".join(missing))
    return "".join(out)
