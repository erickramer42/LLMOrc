"""Whether a git range only moves lines: its removed and added lines as multisets, read from git."""

from typing import Dict, List, NamedTuple, Optional, Tuple

from agent_tools import affected, where

NO_BLOB = "0" * 40
DIFF = ["-c", "core.quotePath=false", "diff", "-U0", "--no-renames", "--no-color",
        "--no-ext-diff", "--no-textconv"]


class MovesError(Exception):
    """A repository, commit, range or diff that cannot be read; the message says why."""


class Line(NamedTuple):
    """A removed line at its base line, an added line at its head line; a binary file's blob
    has line None and its id as text."""
    path: str
    line: Optional[int]
    text: str


class Side(NamedTuple):
    """One file section of the diff: its path, and its old and new blob ids (None when absent)."""
    path: str
    old: Optional[str]
    new: Optional[str]


class Answer(NamedTuple):
    base: str
    head: str
    files: int
    removed: int
    missing: List[Line]
    new: List[Line]
    modes: List[Tuple[str, str, str]]
    ignore_whitespace: bool


def _blob(mode: str, sha: str) -> Optional[str]:
    return None if mode == "000000" or sha == NO_BLOB else sha


def raw_sides(raw: bytes) -> Tuple[List[Side], List[Tuple[str, str, str]]]:
    """The diff sections `git diff --raw -z` implies, in order (a type change is two), and each
    mode change as (path, old mode, new mode)."""
    fields = [f.decode("utf-8", "replace") for f in raw.split(b"\0") if f]
    sides, modes = [], []
    for meta, path in zip(fields[::2], fields[1::2]):
        old_mode, new_mode, old, new, status = meta.lstrip(":").split()
        if status.startswith("T"):
            sides += [Side(path, old, None), Side(path, None, new)]
            continue
        sides.append(Side(path, _blob(old_mode, old), _blob(new_mode, new)))
        if status.startswith("M") and old_mode != new_mode:
            modes.append((path, old_mode, new_mode))
    return sides, modes


def sections(patch: bytes) -> List[List[bytes]]:
    """The patch split at each `diff --git` line."""
    out: List[List[bytes]] = []
    for line in patch.split(b"\n"):
        if line.startswith(b"diff --git "):
            out.append([])
        elif out:
            out[-1].append(line)
    return out


def _starts(hunk: bytes) -> Tuple[int, int]:
    old, new = hunk.split(b"@@")[1].split()
    return int(old[1:].split(b",")[0]), int(new[1:].split(b",")[0])


def hunk_lines(section: List[bytes]) -> Tuple[List[Tuple[int, bytes]], List[Tuple[int, bytes]], bool]:
    """A -U0 section's removed and added lines with their base and head line numbers, and
    whether git calls the file binary."""
    removed, added = [], []
    old = new = 0
    in_hunks = False
    for line in section:
        if line.startswith(b"@@"):
            old, new = _starts(line)
            in_hunks = True
        elif not in_hunks:
            if line.startswith(b"Binary files "):
                return [], [], True
        elif line.startswith(b"-"):
            removed.append((old, line[1:]))
            old += 1
        elif line.startswith(b"+"):
            added.append((new, line[1:]))
            new += 1
    return removed, added, False


def key(text: bytes, ignore_whitespace: bool) -> Optional[bytes]:
    """What a line is matched by; None for a blank-only line, which is not counted."""
    if not text.strip():
        return None
    return b" ".join(text.split()) if ignore_whitespace else text


def _show(text: bytes) -> str:
    return text.decode("utf-8", "replace").rstrip("\r")


def collect(sides: List[Side], parts: List[List[bytes]], ignore_whitespace: bool
            ) -> Tuple[Dict[bytes, List[Line]], Dict[bytes, List[Line]]]:
    """The range's removed and added lines (and binary blobs), grouped by key, in diff order."""
    if len(sides) != len(parts):
        raise MovesError(f"the diff has {len(parts)} file sections for {len(sides)} changed files")
    removed: Dict[bytes, List[Line]] = {}
    added: Dict[bytes, List[Line]] = {}
    for side, part in zip(sides, parts):
        gone, came, binary = hunk_lines(part)
        if binary:
            for sha, into in ((side.old, removed), (side.new, added)):
                if sha:
                    into.setdefault(b"\0" + sha.encode(), []).append(Line(side.path, None, sha))
            continue
        for lines, into in ((gone, removed), (came, added)):
            for number, text in lines:
                k = key(text, ignore_whitespace)
                if k is not None:
                    into.setdefault(k, []).append(Line(side.path, number, _show(text)))
    return removed, added


def match(gone: List[Line], came: List[Line]) -> Tuple[List[Line], List[Line]]:
    """The removed lines no added line matches, and the added lines no removed line matches;
    a removed line is matched in its own file first."""
    by_path: Dict[str, Tuple[List[Line], List[Line]]] = {}
    for items, side in ((gone, 0), (came, 1)):
        for item in items:
            by_path.setdefault(item.path, ([], []))[side].append(item)
    left_gone: List[Line] = []
    left_came: List[Line] = []
    for mine, theirs in by_path.values():
        paired = min(len(mine), len(theirs))
        left_gone += mine[paired:]
        left_came += theirs[paired:]
    paired = min(len(left_gone), len(left_came))
    return left_gone[paired:], left_came[paired:]


def _git(repo: str, args: List[str]) -> bytes:
    out = where._git(repo, args)
    if out.returncode != 0:
        detail = out.stderr.decode("utf-8", "replace").strip()
        raise MovesError("git diff failed" + (f": {detail}" if detail else ""))
    return out.stdout


def _order(item: Line) -> Tuple[str, int]:
    return item.path, item.line or 0


def find(repo: str, spec: str, ignore_whitespace: bool = False) -> Answer:
    """Each removed line that no added line matches, and each added line that is new."""
    try:
        base, head = affected.resolve_range(repo, spec)
    except affected.AffectedError as exc:
        raise MovesError(str(exc)) from None
    sides, modes = raw_sides(_git(repo, ["diff", "--raw", "-z", "--no-renames", "--no-abbrev",
                                         base, head]))
    parts = sections(_git(repo, DIFF + [base, head])) if sides else []
    removed, added = collect(sides, parts, ignore_whitespace)
    missing: List[Line] = []
    new: List[Line] = []
    for k in dict.fromkeys(list(removed) + list(added)):
        gone, came = match(removed.get(k, []), added.get(k, []))
        missing += gone
        new += came
    return Answer(base, head, len({s.path for s in sides}),
                  sum(len(v) for v in removed.values()), sorted(missing, key=_order),
                  sorted(new, key=_order), modes, ignore_whitespace)


def failed(answer: Answer, max_new: Optional[int]) -> bool:
    return bool(answer.missing) or (max_new is not None and len(answer.new) > max_new)


def _where(item: Line, path: str = "") -> str:
    if item.line is None:
        return f"{path}{': ' if path else ''}binary blob {item.text[:12]}"
    return f"{path}{':' if path else ''}{item.line}: {item.text}"


def describe(answer: Answer, max_new: Optional[int]) -> Tuple[List[str], List[str]]:
    """(head lines always printed, lines printed while they fit)."""
    span = f"{answer.base[:12]}..{answer.head[:12]}"
    if not answer.files:
        return [f"moves {span}: no files changed"], []
    gone = (f"{answer.removed} removed lines all reappear" if not answer.missing else
            f"{len(answer.missing)} of {answer.removed} removed lines do not reappear")
    line = f"moves {span}: {answer.files} files, {gone}, {len(answer.new)} added lines new"
    if answer.ignore_whitespace:
        line += ", whitespace ignored"
    if max_new is not None and len(answer.new) > max_new:
        line += f", more than --max-new {max_new}"
    body = []
    if answer.missing:
        body.append("removed, not added back:")
        body += [f"  {_where(m, m.path)}" for m in answer.missing]
    body += [f"mode {path}: {old} -> {new}" for path, old, new in answer.modes]
    for path in dict.fromkeys(n.path for n in answer.new):
        mine = [n for n in answer.new if n.path == path]
        body.append(f"{path} ({len(mine)} new)")
        body += [f"  {_where(n)}" for n in mine]
    return [line], body


def as_json(answer: Answer, max_new: Optional[int]) -> dict:
    def items(lines: List[Line]) -> List[dict]:
        return [{"file": i.path, "line": i.line, "text": i.text} if i.line is not None
                else {"file": i.path, "line": None, "blob": i.text} for i in lines]
    return {"removed": answer.removed, "reappeared": answer.removed - len(answer.missing),
            "missing": len(answer.missing), "new": len(answer.new),
            "base": answer.base, "head": answer.head, "files": answer.files,
            "ignore_whitespace": answer.ignore_whitespace, "max_new": max_new,
            "missing_lines": items(answer.missing), "new_lines": items(answer.new),
            "modes": [{"file": p, "old": o, "new": n} for p, o, n in answer.modes]}
