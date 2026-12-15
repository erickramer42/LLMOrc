"""A pull request read's diff cut to the hunks a moves plan keeps, plus context windows around where moved code landed; git through the project, no network."""

import re
from typing import Callable, Dict, List, Set, Tuple

from tasks import board_context
from tasks.projects import ProjectError

_RANGES = re.compile(r"-(\d+),(\d+) \+(\d+),(\d+)")


def ranges(key: str) -> Tuple[int, int, int, int]:
    """A hunk key's (old start, old count, new start, new count)."""
    m = _RANGES.fullmatch(key)
    if not m:
        raise ProjectError(f"not a hunk range: {key!r}")
    return int(m.group(1)), int(m.group(2)), int(m.group(3)), int(m.group(4))


def _end(start: int, count: int) -> int:
    return start + count if count else start + 1


def _numbers(hunks: List[Tuple[str, List[str]]]) -> Tuple[Set[int], Dict[int, int]]:
    """The new-side lines the hunks add, and each context line's old-side line."""
    added: Set[int] = set()
    old_of: Dict[int, int] = {}
    for key, body in hunks:
        o, _, n, _ = ranges(key)
        for line in body[1:]:
            tag = line[:1]
            if tag == "+":
                added.add(n)
                n += 1
            elif tag == "-":
                o += 1
            elif tag in (" ", "\n", "\r"):
                old_of[n] = o
                n += 1
                o += 1
    return added, old_of


def _text_lines(text: str) -> Tuple[List[str], bool]:
    lines = text.split("\n")
    if lines[-1] == "":
        return lines[:-1], True
    return lines, False


def _windows(hunks: List[Tuple[str, List[str]]], keep: List[str], landed: List[List[int]],
             context: int, show_lines: Tuple[List[str], bool]) -> List[Tuple[float, List[str]]]:
    """Context-only hunks: the unchanged lines within `context` of each landed range, not
    inside a kept hunk, split where the old side's numbering jumps."""
    lines, ended = show_lines
    added, old_of = _numbers(hunks)
    shown: Set[int] = set()
    for key, _ in hunks:
        if key in keep:
            _, _, ns, nc = ranges(key)
            shown.update(range(ns, ns + nc))
    want: Set[int] = set()
    for start, end in landed:
        want.update(range(start - context, start))
        want.update(range(end + 1, end + 1 + context))
    ends = [(_end(r[2], r[3]), r[3] - r[1]) for r in (ranges(k) for k, _ in hunks)]

    def old(n: int) -> int:
        return old_of[n] if n in old_of else n - sum(d for end, d in ends if end <= n)

    eligible = sorted(n for n in want if 1 <= n <= len(lines) and n not in added
                      and n not in shown)
    runs: List[List[int]] = []
    for n in eligible:
        if runs and runs[-1][-1] + 1 == n and old(runs[-1][-1]) + 1 == old(n):
            runs[-1].append(n)
        else:
            runs.append([n])
    out = []
    for run in runs:
        body = [f"@@ -{old(run[0])},{len(run)} +{run[0]},{len(run)} @@\n"]
        for n in run:
            body.append(" " + lines[n - 1] + "\n")
            if n == len(lines) and not ended:
                body.append("\\ No newline at end of file\n")
        out.append((float(run[0]), body))
    return out


def reduce(text: str, moves: dict, show: Callable[[str], str]) -> str:
    """The diff cut to what the plan names: per file, its kept hunks and the windows around
    its landed ranges, and the header alone when the plan says to keep it; ProjectError when
    the plan names a file or hunk the diff does not have."""
    files = moves["files"]
    out: List[str] = []
    seen: Set[str] = set()
    for f in board_context.file_diffs(text):
        spec = files.get(f.path)
        if spec is None:
            continue
        seen.add(f.path)
        have = {k for k, _ in f.hunks}
        absent = [k for k in spec["keep"] if k not in have]
        if absent:
            raise ProjectError(f"moves names hunks {f.path} does not have: " + ", ".join(absent))
        parts: List[Tuple[float, List[str]]] = [
            (float(ranges(k)[2]) + (0.5 if not ranges(k)[3] else 0.0), body)
            for k, body in f.hunks if k in spec["keep"]]
        if spec["landed"]:
            parts += _windows(f.hunks, spec["keep"], spec["landed"], moves["context"],
                              _text_lines(show(f.path)))
        if parts or spec["header"]:
            out += f.header
            for _, body in sorted(parts, key=lambda p: p[0]):
                out += body
    missing = sorted(set(files) - seen)
    if missing:
        raise ProjectError("moves names files the diff does not have: " + ", ".join(missing))
    return "".join(out)
