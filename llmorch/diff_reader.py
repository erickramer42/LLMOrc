"""Unified-diff reading, shared by layer identification (debate.py),
retrieval and its index-base check (retrieval.py) and the evidence
check (adjudication.py). Pure: no I/O."""

import re
from typing import Dict, Iterator, List, NamedTuple, Optional, Tuple

DEV_NULL = "/dev/null"

_HUNK = re.compile(r"^@@ -(\d+)(?:,(\d+))? \+\d+(?:,(\d+))? @@(.*)")
# The path ends at a tab: git adds one after a path with spaces, diff -u
# a timestamp.
_FILE_HEADER = re.compile(r"^(?:---|\+\+\+) (?:[ab]/)?([^\t]*[^\t\s])")
# git's 'index <pre-image>..<post-image> [mode]' line
_BLOB_LINE = re.compile(r"^index ([0-9a-f]{7,64})\.\.[0-9a-f]{7,64}\b")
_CONTEXT_SIDES = {"-": re.compile(r"^\*\*\* \d+(?:,\d+)? \*\*\*\*\s*$"),
                  "+": re.compile(r"^--- \d+(?:,\d+)? ----\s*$")}


# An identifier token, and whether a name reads as code. Shared by the
# judge (claim-quote linkage, j8) and retrieval, which re-exports both.
IDENT = re.compile(r"\b[A-Za-z_]\w*\b")


def code_like(name: str) -> bool:
    """A name that reads as code, not an English word: snake_case,
    camelCase or PascalCase, or containing a digit."""
    return ("_" in name or any(c.isdigit() for c in name)
            or any(c.isupper() for c in name[1:]))


def read_diff(code_diff: str) -> Iterator[Tuple[str, str]]:
    """Each line of a unified diff as (tag, text):
    - '---' or '+++': a file header; text is the path without its a/ or
      b/ prefix, or '/dev/null' for an added or deleted file's other side;
    - '@@': a hunk header; text is what follows it (git's enclosing line);
    - ' ', '-' or '+': a context, removed or added line, without its marker.
    Other lines (diff --git, index, mode lines, '\\ No newline at end of
    file') are skipped.

    Inside a hunk, lines are counted by the header's lengths, so a removed
    line that starts with '--' is not taken for a file header. Outside one
    (a hand-written diff without hunk headers, or past a miscounted hunk),
    a line is read by its first character. In a context diff (diff -c), a
    '!' line is a changed line: removed under a '*** N,M ****' side header,
    added under a '--- N,M ----' one, which is no file header."""
    return ((tag, text) for tag, text, _ in _read(code_diff))


def _read(code_diff: str) -> Iterator[Tuple[str, str, int]]:
    """read_diff's lines, each with the first before-side line of the hunk
    a '@@' header opens (the line after the one a header with no
    before-side lines names), 0 on every other line."""
    old_left = new_left = 0
    side = ""
    for line in code_diff.split("\n"):
        tag = line[:1]
        if old_left > 0 or new_left > 0:
            if tag == "\\":
                continue
            if tag in (" ", "", "-", "+"):  # "" is a context line stripped of its space
                if tag != "+":
                    old_left -= 1
                if tag != "-":
                    new_left -= 1
                yield tag or " ", line[1:], 0
                continue
            old_left = new_left = 0  # malformed hunk: read the line as a header
        hunk = _HUNK.match(line)
        opened = next((s for s, p in _CONTEXT_SIDES.items() if p.match(line)), None)
        if opened:
            side = opened
            continue
        if hunk:
            side = ""
            old_left = int(hunk.group(2) or 1)
            new_left = int(hunk.group(3) or 1)
            yield "@@", hunk.group(4), int(hunk.group(1)) + (0 if old_left else 1)
            continue
        header = _FILE_HEADER.match(line)
        if header:
            side = ""
            yield line[:3], header.group(1), 0
        elif tag in (" ", "-", "+"):
            yield tag, line[1:], 0
        elif tag == "!" and side:
            yield side, line[1:], 0


def diff_paths(code_diff: str) -> List[str]:
    """The paths of the diff's '+++' headers, in order: each changed file
    as it reads after the change. A deleted file has none."""
    return [text for tag, text in read_diff(code_diff)
            if tag == "+++" and text != DEV_NULL]


class Hunk(NamedTuple):
    """One hunk: its file's paths, its (tag, text) lines and old_start,
    the line of the file before the change its before-side lines start at
    (where its added lines go when it has none), None without a header."""
    path: str
    old_path: str
    lines: List[Tuple[str, str]]
    old_start: Optional[int] = None


def _place(bare: List[str], pos: int, old: List[str], start: Optional[int]) -> Optional[int]:
    """Where in bare, from pos on, a hunk's before-side lines old sit: at
    the header's line when they are there, else at their only match. None
    when they are missing or, off the header's line, match more than once,
    and for a hunk with no before-side lines when its header names no line
    of what is left (but a base read to its end takes it there). The empty
    text after a final newline is no line."""
    size = len(bare) - (1 if bare and bare[-1] == "" else 0)
    at = None if start is None else start - 1
    if at is not None and pos <= at <= size - len(old) and bare[at:at + len(old)] == old:
        return at
    if not old:
        return pos if pos == len(bare) else None
    found = [j for j in range(pos, size - len(old) + 1) if bare[j:j + len(old)] == old]
    return found[0] if len(found) == 1 else None


def post_image(base: str, file_hunks: List[Hunk]) -> Optional[str]:
    """The file's text after the change: each hunk's before-side lines
    replaced by its after-side lines at the line its header names, or,
    when they are not there, at their only match after the hunk before;
    None when a hunk's place cannot be read (_place). An empty base is an
    added file."""
    lines = base.split("\n") if base else []
    bare = [x.rstrip("\r") for x in lines]
    out: List[str] = []
    pos = 0
    for hunk in file_hunks:
        old = [t.rstrip("\r") for tag, t in hunk.lines if tag != "+"]
        new = [t for tag, t in hunk.lines if tag != "-"]
        at = _place(bare, pos, old, hunk.old_start)
        if at is None:
            return None
        out += lines[pos:at] + new
        pos = at + len(old)
    return "\n".join(out + lines[pos:])


def hunks(code_diff: str) -> List[Hunk]:
    """The diff's hunks in order, each with its file's paths and its
    (tag, text) lines as read_diff yields them."""
    out: List[Hunk] = []
    old = new = DEV_NULL
    cur = None
    for tag, text, start in _read(code_diff):
        if tag == "---":
            old = text
        elif tag == "+++":
            new = text
            cur = None
        else:
            if tag == "@@" or cur is None:
                cur = Hunk(new if new != DEV_NULL else old, old, [], start if tag == "@@" else None)
                out.append(cur)
            if tag != "@@":
                cur.lines.append((tag, text))
    return out


def base_blobs(code_diff: str) -> Dict[str, str]:
    """Each changed file's git blob id before the change, keyed by its
    path before the change, as the diff abbreviates it (git's
    'index <before>..<after>' line). Only git diffs have one, and a file
    the diff adds has none. The line belongs to the '---' header that
    follows it within the same 'diff --git' block, so a binary file's
    line, which has no header, is dropped."""
    blobs: Dict[str, str] = {}
    pending = None
    for line in code_diff.split("\n"):
        if line.startswith("diff --git "):
            pending = None
            continue
        blob = _BLOB_LINE.match(line)
        if blob:
            pending = blob.group(1)
            continue
        header = _FILE_HEADER.match(line) if pending else None
        if header and line.startswith("---"):
            if header.group(1) != DEV_NULL:  # an added file has no base
                blobs[header.group(1)] = pending
            pending = None
    return blobs
