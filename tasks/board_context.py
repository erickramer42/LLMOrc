"""A pull request read's index context and its split by connection (the Fortieth Measurement's F1 and F4), behind a project's index_reads switch; git through the project and the symbol index, no network."""

import re
from collections import Counter
from typing import Callable, Dict, List, NamedTuple, Optional, Set, Tuple

from agent_tools import where
from llmorch import index_symbols
from tasks.projects import Project, ProjectError

PART_LINES = 400
MAX_DEFINITION_FILES = 4
MAX_CALLER_FILES = 4
MAX_CONTEXT_FILES = 24
MAX_SITES = 12
_HUNK = re.compile(r"@@ -(\d+)(?:,(\d+))? \+(\d+)(?:,(\d+))? @@")
_CALL = re.compile(r"\b([A-Za-z_]\w*)\s*\(")
_WORD = re.compile(r"[A-Za-z_]\w*")
_GIT_PATHS = re.compile(r"diff --git a/(.*) b/(.*)")
KEYWORDS = frozenset({
    "if", "for", "while", "switch", "catch", "return", "sizeof", "alignof", "alignas",
    "decltype", "noexcept", "static_assert", "static_cast", "dynamic_cast", "const_cast",
    "reinterpret_cast", "defined", "else", "do", "case", "new", "delete", "throw", "and",
    "or", "not", "in", "is", "lambda", "with", "assert", "elif", "def", "class", "print",
    "operator", "typeid", "function"})


class Hunk(NamedTuple):
    """One hunk of the diff: its file, its key (the header's ranges), its
    changed lines, the names its changed lines call, and the names it
    defines (a function its changed lines sit in, or one declared on an
    added line)."""
    path: str
    key: str
    lines: int
    calls: frozenset
    defines: frozenset


class FileDiff(NamedTuple):
    path: str
    deleted: bool
    header: List[str]
    hunks: List[Tuple[str, List[str]]]


def file_diffs(diff_text: str) -> List[FileDiff]:
    """Each file of a git diff: its path (the old one when deleted), its
    header lines, and its hunks as (key, lines), each line with its end."""
    out: List[FileDiff] = []
    lines = diff_text.splitlines(keepends=True)
    i = 0
    while i < len(lines):
        line = lines[i]
        if line.startswith("diff --git ") or not out:
            m = _GIT_PATHS.match(line.rstrip("\r\n"))
            out.append(FileDiff(m.group(2) if m else "", False, [], []))
        f = out[-1]
        m = _HUNK.match(line)
        if m:
            old, new = int(m.group(2) or 1), int(m.group(4) or 1)
            body, i = [line], i + 1
            while i < len(lines) and (old > 0 or new > 0 or lines[i].startswith("\\")):
                tag = lines[i][:1]
                old -= tag in (" ", "-", "\n", "\r")
                new -= tag in (" ", "+", "\n", "\r")
                body.append(lines[i])
                i += 1
            f.hunks.append((f"-{m.group(1)},{m.group(2) or 1} +{m.group(3)},{m.group(4) or 1}",
                            body))
            continue
        f.header.append(line)
        text = line.rstrip("\r\n")
        if text.startswith(("--- ", "+++ ")):
            path = text[4:].split("\t")[0]
            if text.startswith("+++ ") and path == "/dev/null":
                out[-1] = f._replace(deleted=True)
            elif path != "/dev/null":
                out[-1] = out[-1]._replace(path=re.sub(r"^[ab]/", "", path))
        i += 1
    return [f for f in out if f.path]


def order_first(diff_text: str, first: List[str]) -> str:
    """The diff with the files first names ahead of the rest, each group in diff order."""
    files = file_diffs(diff_text)
    named = set(first)
    out = []
    for f in [f for f in files if f.path in named] + [f for f in files if f.path not in named]:
        out += f.header
        for _, body in f.hunks:
            out += body
    return "".join(out)


def keep_hunks(diff_text: str, keep: Dict[str, List[str]]) -> str:
    """The diff with only the kept hunks of each file keep names, every
    other file whole; ProjectError when a kept hunk is not in the diff."""
    out = []
    for f in file_diffs(diff_text):
        wanted = keep.get(f.path)
        missing = [k for k in wanted or [] if k not in {key for key, _ in f.hunks}]
        if missing:
            raise ProjectError(f"hunks names hunks {f.path} does not have: "
                               + ", ".join(missing))
        out += f.header
        for key, body in f.hunks:
            if wanted is None or key in wanted:
                out += body
    named = set(keep) - {f.path for f in file_diffs(diff_text)}
    if named:
        raise ProjectError("hunks names files the diff does not have: " + ", ".join(sorted(named)))
    return "".join(out)


def _calls(text: str) -> Set[str]:
    blanked = index_symbols.blank(text)
    return {n for n in _CALL.findall(blanked) if n not in KEYWORDS and len(n) > 2}


def hunks(diff_text: str, show: Callable[[str], Optional[str]]) -> List[Hunk]:
    """Each hunk of the diff's kept files, in diff order; show reads a file
    at the head, None when it cannot."""
    out = []
    for f in file_diffs(diff_text):
        if f.deleted:
            continue
        text = show(f.path) if index_symbols.language_of(f.path) else None
        spans = index_symbols.function_spans(text, f.path) if text else []
        for key, body in f.hunks:
            out.append(_hunk(f.path, key, body, text, spans))
    return out


def _hunk(path: str, key: str, body: List[str], text: Optional[str],
          spans: List[Tuple[str, int, int]]) -> Hunk:
    line = int(key.split("+")[1].split(",")[0])
    added: Dict[int, str] = {}
    touched: Set[int] = set()
    changed: List[str] = []
    for row in body[1:]:
        tag, code = row[:1], row[1:].rstrip("\r\n")
        if tag == "+":
            added[line] = code
            touched.add(line)
        elif tag == "-":
            touched.add(line)
        if tag in ("+", "-"):
            changed.append(code)
        if tag in (" ", "+", "\n", "\r"):
            line += 1
    calls = _calls("\n".join(changed)) if index_symbols.language_of(path) else set()
    defines = {name for name, first, last in spans if any(first <= n <= last for n in touched)}
    for name in _calls("\n".join(added.values())) if text else ():
        found = index_symbols.sites(text, path, name) or []
        if any(s.kind not in ("use", "forward") and s.line in added for s in found):
            defines.add(name)
    return Hunk(path, key, len(changed), frozenset(calls - defines), frozenset(defines))


def connected_parts(found: List[Hunk], part_lines: int) -> List[List[Hunk]]:
    """The hunks in parts of at most part_lines changed lines, hunks that call
    each other (one calls a name the other defines) in one part where that
    fits: connected groups in diff order, a group over part_lines cut in
    diff order, each group in the first part it fits; a hunk over
    part_lines is a part alone."""
    root = list(range(len(found)))

    def top(i: int) -> int:
        while root[i] != i:
            root[i] = root[root[i]]
            i = root[i]
        return i
    definers: Dict[str, List[int]] = {}
    for i, h in enumerate(found):
        for name in h.defines:
            definers.setdefault(name, []).append(i)
    for i, h in enumerate(found):
        for name in h.calls:
            for j in definers.get(name, []):
                root[top(i)] = top(j)
    groups: Dict[int, List[int]] = {}
    for i in range(len(found)):
        groups.setdefault(top(i), []).append(i)
    pieces: List[List[int]] = []
    for group in sorted(groups.values()):
        pieces.append([])
        for i in group:
            if pieces[-1] and _lines(found, pieces[-1]) + found[i].lines > part_lines:
                pieces.append([])
            pieces[-1].append(i)
    parts: List[List[int]] = []
    for piece in pieces:
        n = _lines(found, piece)
        at = next((p for p in parts if _lines(found, p) + n <= part_lines), None)
        if at is None:
            parts.append(list(piece))
        else:
            at += piece
    return [[found[i] for i in sorted(p)] for p in parts]


def _lines(found: List[Hunk], picked: List[int]) -> int:
    return sum(found[i].lines for i in picked)


def part_payloads(task: dict, diff_text: str, show) -> List[dict]:
    """Each part's payload for a split by connection: the read's base, files
    and question, its files read whole, and the hunks it takes of a file
    whose hunks are in more than one part; part 1 also takes the files
    the change deletes."""
    found = hunks(diff_text, show)
    parts = connected_parts(found, PART_LINES)
    count: Dict[str, int] = {}
    for part in parts:
        for path in dict.fromkeys(h.path for h in part):
            count[path] = count.get(path, 0) + 1
    gone = [f.path for f in file_diffs(diff_text) if f.deleted]
    out = []
    for k, part in enumerate(parts, start=1):
        whole = list(dict.fromkeys(h.path for h in part))
        payload = {"base": task["diff"]["base"], "files": task["payload"].get("files") or [],
                   "question": task["payload"].get("question"), "whole": whole}
        split = {p: [h.key for h in part if h.path == p] for p in whole if count[p] > 1}
        if split:
            payload["hunks"] = split
        if k == 1 and gone:
            payload["deleted"] = gone
        out.append(payload)
    return out


class RepoIndex:
    """Every code file at a commit, read once, with the files each word is
    in and each file parsed once for the sites of many names."""

    def __init__(self, proj: Project, commit: str):
        listed = proj.git("ls-tree", "-r", "-z", "--name-only", commit).split("\0")
        paths = [p for p in listed if p and index_symbols.language_of(p)]
        self.commit = commit
        self.texts = where._blobs(str(proj.root), commit, paths) if paths else {}
        self.words: Dict[str, List[str]] = {}
        for path, text in self.texts.items():
            for word in set(_WORD.findall(text)):
                self.words.setdefault(word, []).append(path)
        self.parsed: Dict[str, index_symbols.Parsed] = {}

    def find(self, name: str) -> where.Answer:
        """where.find's answer for a bare name, from the files read once."""
        answer = where.Answer(self.commit, name, name, None, [], [], [], Counter(), [])
        for path in self.words.get(name, []):
            if path not in self.parsed:
                self.parsed[path] = index_symbols.Parsed(self.texts[path], path)
            found = self.parsed[path].sites(name)
            if found is None:
                answer.unparsed.append(path)
                continue
            lines = self.texts[path].splitlines()
            for site in found:
                text = lines[site.line - 1].strip() if site.line <= len(lines) else ""
                where._sort_hit(answer, where.Hit(path, site.line, site.kind, site.scope,
                                                  text[:where.SNIPPET]))
        return answer


def context(proj: Project, commit: str, diff_text: str, given: List[str],
            show) -> Tuple[List[str], Dict[str, dict]]:
    """(the files the read gets from the index, and for each name a changed
    hunk calls or defines whose definitions are in 1 to MAX_DEFINITION_FILES
    files, its definition sites and its callers' sites outside tests), at
    most MAX_CONTEXT_FILES files not already given: names in diff order,
    each name's definition files and first caller file, then one more
    caller file per name in turn, MAX_CALLER_FILES at most for a name."""
    index = _index(proj, commit)
    entries: Dict[str, Tuple[List[str], List]] = {}
    for name in _names(diff_text, show):
        found = index.find(name)
        defined = list(dict.fromkeys(h.path for h in found.definitions))
        if 1 <= len(defined) <= MAX_DEFINITION_FILES:
            entries[name] = (defined, found)
    files: List[str] = []
    seen = set(given)

    def take(path: str) -> bool:
        try:
            path = proj.check_path(path)
        except ProjectError:
            return False
        if path in seen or len(files) >= MAX_CONTEXT_FILES:
            return False
        files.append(path)
        seen.add(path)
        return True
    callers = {name: [p for p in dict.fromkeys(h.path for h in found.callers) if p not in seen]
               for name, (_, found) in entries.items()}
    kept: Dict[str, List[str]] = {name: [] for name in entries}
    for turn in range(MAX_CALLER_FILES):
        for name, (defined, _) in entries.items():
            for path in defined if turn == 0 else []:
                take(path)
            paths = callers[name]
            while paths and len(kept[name]) <= turn:
                path = paths.pop(0)
                if take(path):
                    kept[name].append(path)
    names = {name: {"defined": [f"{h.path}:{h.line}" for h in found.definitions][:MAX_SITES],
                    "called_from": [f"{h.path}:{h.line}" for h in found.callers
                                    if h.path in kept[name]][:MAX_SITES]}
             for name, (_, found) in entries.items()}
    return files, names


_INDEXES: Dict[Tuple[str, str], RepoIndex] = {}


def _index(proj: Project, commit: str) -> RepoIndex:
    """The commit's index, kept for the process: a split posts its parts at
    one commit."""
    key = (str(proj.root), commit)
    if key not in _INDEXES:
        _INDEXES.clear()
        _INDEXES[key] = RepoIndex(proj, commit)
    return _INDEXES[key]


def _names(diff_text: str, show) -> List[str]:
    """Each name a changed hunk defines or calls, in diff order; a deleted
    file's hunks by the names their removed lines call."""
    names: List[str] = []
    for f in file_diffs(diff_text):
        if index_symbols.language_of(f.path) is None:
            continue
        if f.deleted:
            for _, body in f.hunks:
                names += sorted(_calls("".join(r[1:] for r in body[1:] if r[:1] == "-")))
            continue
        for h in hunks(_one(f), show):
            names += sorted(h.defines) + sorted(h.calls)
    return list(dict.fromkeys(names))


def _one(f: FileDiff) -> str:
    return "".join(f.header + [line for _, body in f.hunks for line in body])
