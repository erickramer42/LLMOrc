"""Several searches, file ranges and symbol lookups in one `where` call, printed under one output cap that names what it cut (ADR-0219)."""

import re
from collections import Counter
from pathlib import Path
from typing import List, NamedTuple, Optional, Tuple

from agent_tools import where, where_clangd

DEFAULT_CAP = 150
HEAD = 1
MIN_SECTION = 3
SNIPPET = 160
READ_WIDTH = 240
RANGE = re.compile(r"(.*\S):(\d+)(?:-(\d*))?")
HIT = re.compile(r"(.*?):(\d+):(.*)")
FILES_NAMED = 5


class Section(NamedTuple):
    """One answer: its head line, its rows (a row's key is its file, for the cut note) and what a cut of its tail says."""
    title: str
    rows: List[str]
    keys: List[str]
    kind: str
    found: bool


class Shown(NamedTuple):
    lines: List[str]
    cut: int
    status: int


def parse_range(spec: str) -> Tuple[str, int, Optional[int]]:
    """(path, first line, last line or None for the file's end) of `path`, `path:A`, `path:A-B` or `path:A-`."""
    found = RANGE.fullmatch(spec.strip())
    if found is None:
        return spec.strip(), 1, None
    path, first = found.group(1), int(found.group(2))
    last = first if found.group(3) is None else (int(found.group(3)) if found.group(3) else None)
    if first < 1 or (last is not None and last < first):
        raise where.WhereError(f"not a line range: {spec!r} (path:A, path:A-B or path:A-, lines counted from 1)")
    return path, first, last


def search(repo: str, sha: Optional[str], pattern: str, paths: List[str]) -> Section:
    """`git grep -E` for the pattern in the working tree's tracked files, or in the commit's when one is named."""
    args = ["grep", "-n", "-I", "-E", "--no-color", "-e", pattern] + ([sha] if sha else []) + (["--", *paths] if paths else [])
    out = where._git(repo, args)
    if out.returncode not in (0, 1):
        raise where.WhereError(f"git grep {pattern!r} failed: {out.stderr.decode('utf-8', 'replace').strip()}")
    prefix = f"{sha}:" if sha else ""
    rows, keys = [], []
    for raw in out.stdout.decode("utf-8", "replace").splitlines():
        found = HIT.fullmatch(raw[len(prefix):] if raw.startswith(prefix) else raw)
        if found:
            rows.append(f"{found.group(1)}:{found.group(2)}: {found.group(3).strip()[:SNIPPET]}")
            keys.append(found.group(1))
    files = len(set(keys))
    return Section(f"grep {pattern}: {len(rows)} matches in {files} files", rows, keys, "grep", bool(rows))


def _text_of(repo: str, sha: Optional[str], path: str) -> str:
    if sha:
        out = where._git(repo, ["cat-file", "blob", f"{sha}:{path.replace(chr(92), '/')}"])
        if out.returncode != 0:
            raise where.WhereError(f"no file {path} at {sha[:12]}")
        data = out.stdout
    else:
        root = Path(repo).resolve()
        target = (root / path).resolve()
        if root != target and root not in target.parents:
            raise where.WhereError(f"{path} is outside {repo}")
        try:
            data = target.read_bytes()
        except OSError as exc:
            raise where.WhereError(f"cannot read {path}: {exc.strerror or exc}") from None
    if b"\0" in data[:8000]:
        raise where.WhereError(f"{path} is a binary file")
    return data.decode("utf-8", "replace")


def read(repo: str, sha: Optional[str], spec: str) -> Section:
    """The lines of `path:A-B` (the whole file for a bare path) from the working tree, or from the commit's blob."""
    path, first, last = parse_range(spec)
    lines = _text_of(repo, sha, path).splitlines()
    end = len(lines) if last is None else min(last, len(lines))
    if first > len(lines):
        return Section(f"read {path}:{first}: the file has {len(lines)} lines", [], [], "read", False)
    rows = [f"{n:>5}  {lines[n - 1][:READ_WIDTH]}" for n in range(first, end + 1)]
    return Section(f"read {path}:{first}-{end} (of {len(lines)} lines)", rows, [path] * len(rows), "read", True)


def symbol(repo: str, sha: str, name: str, clangd: Optional[str] = None) -> Section:
    """The symbol's digest; with `clangd` (a database path, or "" for the checkout's own) its C and C++ callers and
    tests are clangd's references, and its notes end the digest."""
    answer = where.find(repo, name, sha)
    if not (answer.definitions or answer.callers or answer.tests or answer.left_out):
        return Section(f"where {name}: nothing in the code files at {answer.commit[:12]}", [], [], "lines", False)
    notes: List[str] = []
    if clangd is not None:
        answer, notes = where_clangd.refine(repo, answer, clangd)
    digest = where.describe(answer) + [f"  {n}" for n in notes]
    return Section(digest[0], digest[1:], [""] * (len(digest) - 1), "lines", bool(answer.definitions))


def _note(section: Section, hidden: int) -> str:
    """What the cut took off the end of a section, named by file for a search, by line numbers for a read."""
    left = section.rows[len(section.rows) - hidden:]
    keys = section.keys[len(section.keys) - hidden:]
    if section.kind == "grep":
        named = ", ".join(f"{p} ({n})" for p, n in Counter(keys).most_common(FILES_NAMED))
        more = len(set(keys)) - FILES_NAMED
        return f"... {hidden} more matches cut, in {named}" + (f" and {more} more files" if more > 0 else "")
    if section.kind == "read":
        return f"... lines {int(left[0].split()[0])}-{int(left[-1].split()[0])} of {keys[0]} cut ({hidden} lines)"
    return f"... {hidden} more lines cut"


def shares(sizes: List[int], room: int) -> List[int]:
    """Each section's rows kept: every section that fits its fair share whole, the rest split what those leave."""
    kept, left = [0] * len(sizes), room
    order = sorted(range(len(sizes)), key=lambda i: sizes[i])
    for done, i in enumerate(order):
        each = left // (len(sizes) - done)
        kept[i] = sizes[i] if sizes[i] <= each else max(each - 1, 1)
        left -= kept[i] + (0 if kept[i] == sizes[i] else 1)
    return kept


def fit(sections: List[Section], cap: int, where_from: str) -> Shown:
    """The sections as lines, a head line first, in at most `cap` lines; each cut section ends in a line naming its cut."""
    if cap < HEAD + MIN_SECTION * len(sections):
        raise where.WhereError(f"--cap {cap} is too small for {len(sections)} answers (at least {HEAD + MIN_SECTION * len(sections)})")
    room = cap - HEAD - len(sections)
    kept = shares([len(s.rows) for s in sections], room)
    body, cut = [], 0
    for section, n in zip(sections, kept):
        body.append(section.title)
        body += [f"  {r}" for r in section.rows[:n]]
        if n < len(section.rows):
            hidden = len(section.rows) - n
            cut += hidden
            body.append(f"  {_note(section, hidden)}")
    empty = sum(1 for s in sections if not s.found)
    head = (f"where {where_from}: {len(sections)} answers, {len(body) + HEAD} lines, cap {cap}"
            + (f", {cut} rows cut (--cap raises it)" if cut else "") + (f", {empty} found nothing" if empty else ""))
    return Shown([head] + body, cut, 1 if empty else 0)


def run(repo: str, commit: Optional[str], symbols: List[str], greps: List[str], reads: List[str], paths: List[str],
        cap: int = DEFAULT_CAP, clangd: Optional[str] = None) -> Tuple[Shown, List[Section]]:
    """Every symbol, search and read answered, in that order, as one capped listing; raises where.WhereError."""
    sha = where.resolve(repo, commit) if commit else None
    sections = ([symbol(repo, sha or where.resolve(repo, "HEAD"), s, clangd) for s in symbols] + [search(repo, sha, g, paths) for g in greps]
                + [read(repo, sha, r) for r in reads])
    return fit(sections, cap, source(sha, bool(symbols), bool(greps or reads))), sections


def source(sha: Optional[str], symbols: bool, files: bool) -> str:
    """Where the answers were read, for the head line: the commit, or HEAD for symbols and the working tree for the rest."""
    if sha:
        return sha[:12]
    if not symbols:
        return "in the working tree"
    return "in the working tree, symbols at HEAD" if files else "at HEAD"


def as_json(shown: Shown, sections: List[Section], cap: int) -> dict:
    return {"cap": cap, "cut": shown.cut, "digest": shown.lines,
            "sections": [{"title": s.title, "rows": len(s.rows), "found": s.found} for s in sections]}
