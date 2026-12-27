"""A blocker's anchor: the hunk of the raising read's diff that holds its quote, stored with the blocker."""

import re
from typing import Dict, List, NamedTuple, Optional, Set, Tuple

from llmorch.diff_reader import DEV_NULL

NEW, OLD = "new", "old"
SIDES = (NEW, OLD)
_HEADER = re.compile(r"^@@ -(\d+)(?:,(\d+))? \+(\d+)(?:,(\d+))? @@")
_FILE = re.compile(r"^(?:---|\+\+\+) (?:[ab]/)?([^\t]*[^\t\s])")


class Hunk(NamedTuple):
    """One hunk of a file: its header's starts and counts, and each side's (line, text) pairs."""
    old_start: int
    old_count: int
    new_start: int
    new_count: int
    old: List[Tuple[int, str]]
    new: List[Tuple[int, str]]


def _span(new_start: int, new_count: int) -> Tuple[int, int]:
    """A hunk's new-side first and last line; one that adds no line spans the lines on either side
    of where it removed, as pr_rules.touched reads a deletion."""
    return (new_start, new_start + new_count - 1) if new_count else (new_start, new_start + 1)


def hunks(diff: str) -> Dict[str, List[Hunk]]:
    """Each file's hunks, keyed by its path after the change (before it, for a deleted file). A
    hunk's lines are counted by its header, so a removed line that starts with '--' is no file
    header; a '\\ No newline' line is skipped."""
    out: Dict[str, List[Hunk]] = {}
    old_path = new_path = DEV_NULL
    cur: Optional[Hunk] = None
    old_left = new_left = old_at = new_at = 0
    for line in diff.split("\n"):
        if cur is not None and (old_left > 0 or new_left > 0):
            tag = line[:1]
            if tag == "\\":
                continue
            if tag in (" ", "", "-", "+"):
                if tag != "+":
                    cur.old.append((old_at, line[1:]))
                    old_at, old_left = old_at + 1, old_left - 1
                if tag != "-":
                    cur.new.append((new_at, line[1:]))
                    new_at, new_left = new_at + 1, new_left - 1
                continue
            old_left = new_left = 0
        head = _HEADER.match(line)
        if head:
            old_left = int(head[2]) if head[2] is not None else 1
            new_left = int(head[4]) if head[4] is not None else 1
            old_at, new_at = int(head[1]), int(head[3])
            cur = Hunk(old_at, old_left, new_at, new_left, [], [])
            out.setdefault(new_path if new_path != DEV_NULL else old_path, []).append(cur)
            continue
        name = _FILE.match(line)
        if name and line.startswith("---"):
            old_path, new_path, cur = name[1], DEV_NULL, None
        elif name:
            new_path, cur = name[1], None
    return out


def _squash(text: str) -> str:
    return " ".join(text.split())


def _starts(quote: str, rows: List[Tuple[int, str]]) -> List[int]:
    """Each index into rows where the quote starts, whitespace collapsed, as pr_release._starts
    reads a file."""
    want, size = _squash(quote), max(1, len(quote.strip().splitlines()))
    texts = [t for _, t in rows]
    return [k for k in range(len(rows)) if want and want in _squash("\n".join(texts[k:k + size]))]


def find(diff: str, path: str, quote: str, head: str) -> Optional[dict]:
    """The blocker's anchor in the read's diff at head: its file, the side (the new one, else the
    old one when the quote holds a removed line), the hunk's header numbers [old start, old count,
    new start, new count] and the quote's first and last line on that side. None when the quote is
    in no hunk of the file, or in more than one on the side it is found on."""
    file_hunks = hunks(diff).get(path, [])
    size = max(1, len(quote.strip().splitlines()))
    for side in SIDES:
        hits = [(h, rows, starts) for h in file_hunks
                for rows in [h.new if side == NEW else h.old] for starts in [_starts(quote, rows)] if starts]
        if len(hits) > 1:
            return None
        if hits:
            h, rows, starts = hits[0]
            last = rows[min(len(rows), starts[0] + size) - 1][0]
            return {"file": path, "side": side, "hunk": [h.old_start, h.old_count, h.new_start, h.new_count],
                    "lines": [rows[starts[0]][0], last], "head": head}
    return None


def _ints(value, count: int) -> bool:
    return (isinstance(value, list) and len(value) == count
            and all(isinstance(v, int) and not isinstance(v, bool) and v >= 0 for v in value))


def readable(mark) -> bool:
    """Whether a stored anchor has find's shape; a record from before the anchor has none, and
    every reader fails closed on it."""
    return (isinstance(mark, dict) and isinstance(mark.get("file"), str) and mark.get("side") in SIDES
            and _ints(mark.get("hunk"), 4) and _ints(mark.get("lines"), 2)
            and isinstance(mark.get("head"), str) and bool(mark["head"].strip()))


def region(mark: dict) -> Tuple[int, int]:
    """The anchored hunk's new-side span at the anchor's head."""
    return _span(mark["hunk"][2], mark["hunk"][3])


def hunk_span(diff: str, path: str, line: int) -> Optional[Tuple[int, int]]:
    """The new-side span of the path's hunk in the diff whose new side holds the line, else None."""
    for h in hunks(diff).get(path, []):
        if h.new_count and h.new_start <= line <= h.new_start + h.new_count - 1:
            return h.new_start, h.new_start + h.new_count - 1
    return None


def carry(diff: str, path: str, span: Tuple[int, int]) -> Optional[Set[int]]:
    """The lines a span of the file at a diff's base holds after the diff, None when no hunk of the
    path changes or touches it: a hunk that removes or replaces a line of the span, or adds lines
    inside it or next to it. Its lines after the diff run from where its first line went to where
    its last went, each touching hunk's added lines included; a span the diff removes whole holds none."""
    a, b = span
    file_hunks = hunks(diff).get(path, [])

    def end(h: Hunk) -> int:
        return h.old_start + h.old_count - 1 if h.old_count else h.old_start

    hit = [h for h in file_hunks
           if (h.old_start <= b and a <= end(h) if h.old_count else a - 1 <= h.old_start <= b)]
    if not hit:
        return None

    def inside(n: int) -> Optional[Hunk]:
        return next((h for h in file_hunks if h.old_count and h.old_start <= n <= end(h)), None)

    def shift(n: int) -> int:
        return n + sum(h.new_count - h.old_count for h in file_hunks if end(h) < n)

    first, last = inside(a), inside(b)
    lo = (first.new_start + (0 if first.new_count else 1)) if first else shift(a)
    hi = (last.new_start + last.new_count - 1 if last.new_count else last.new_start) if last else shift(b)
    for h in hit:
        if h.new_count:
            lo, hi = min(lo, h.new_start), max(hi, h.new_start + h.new_count - 1)
    return set(range(lo, hi + 1))
