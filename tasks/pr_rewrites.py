"""Changed lines that only rewrite the path of a renamed file, found by matching each file's removed and added lines once every path of a rename in the diff reads as one token; no git, no network."""

import re
from typing import Dict, List, NamedTuple, Optional, Set, Tuple

PATH_TOKEN = re.compile(r"[\w.+\-/]+")
PLACEHOLDER = "\0R{}\0"
RELATIVE = re.compile(r"^(?:\.{1,2}/|/)+")
INCLUDE = re.compile(r'\s*#\s*include\s*"([^"]+)"')


class Found(NamedTuple):
    added: Set[Tuple[str, int]]
    removed: Set[Tuple[str, int]]
    per_file: Dict[str, int]


def _forms(path: str) -> List[str]:
    parts = path.split("/")
    return ["/".join(parts[i:]) for i in range(len(parts))]


def _table(pairs: List[Tuple[str, str]], side: int) -> Dict[str, Optional[int]]:
    """Each trailing form of a renamed path (the basename up to the whole path) to the rename it
    names; None when two renames share the form, so it names neither."""
    out: Dict[str, Optional[int]] = {}
    for i, pair in enumerate(pairs):
        for form in _forms(pair[side]):
            out[form] = i if out.get(form, i) == i else None
    return out


def _resolve(token: str, folder: str) -> str:
    parts = folder.split("/") if folder else []
    for part in token.split("/"):
        if part == "..":
            if parts:
                parts.pop()
        elif part not in ("", "."):
            parts.append(part)
    return "/".join(parts)


def _normal(text: str, table: Dict[str, Optional[int]], folder: str = "") -> str:
    """The text with each renamed path one token; a quoted include target and a ./ or ../ path
    that no rename names is its path resolved from the file's own folder, so a file that moves
    and keeps its target reads the same."""
    quoted = INCLUDE.match(text)

    def swap(m: "re.Match[str]") -> str:
        token = m.group(0)
        stem = token.rstrip(".")
        got = table.get(RELATIVE.sub("", stem))
        if got is not None:
            return PLACEHOLDER.format(got) + token[len(stem):]
        if (quoted and m.start() == quoted.start(1)) or token.startswith(("./", "../")):
            return "\0P" + _resolve(token, folder) + "\0"
        return token
    return PATH_TOKEN.sub(swap, text)


def find(parsed, covered_added: Set[Tuple[str, int]], covered_removed: Set[Tuple[str, int]]
         ) -> Found:
    """In each file, the added lines that equal a removed line of the same file once every old
    path of a rename is one token in the removed line and every new path one in the added line,
    each removed line used once, and that differ from it as written. Lines a moved block already
    covers are left to it. An added line that still names a renamed file by its old path stays
    unmatched, so a stale rewrite is read."""
    pairs = sorted({(p.old_path, p.path) for p in parsed if p.old_path != p.path})
    if not pairs:
        return Found(set(), set(), {})
    old_table, new_table = _table(pairs, 0), _table(pairs, 1)
    added: Set[Tuple[str, int]] = set()
    removed: Set[Tuple[str, int]] = set()
    per_file: Dict[str, int] = {}
    for p in parsed:
        gone: Dict[str, List[Tuple[str, int, str]]] = {}
        old_folder, new_folder = p.old_path.rpartition("/")[0], p.path.rpartition("/")[0]
        for run in p.removed:
            for n, text in run.lines():
                if (run.path, n) not in covered_removed:
                    gone.setdefault(_normal(text, old_table, old_folder), []).append(
                        (run.path, n, text))
        for run in p.added:
            for n, text in run.lines():
                if (run.path, n) in covered_added:
                    continue
                pool = gone.get(_normal(text, new_table, new_folder)) or []
                at = next((i for i, o in enumerate(pool) if o[2] != text), None)
                if at is not None:
                    old = pool.pop(at)
                    added.add((run.path, n))
                    removed.add((old[0], old[1]))
                    per_file[p.path] = per_file.get(p.path, 0) + 1
    return Found(added, removed, per_file)


def blocks(found: Found) -> List[dict]:
    """The rewrites as moved-block rows: per file, the lines rewritten for a rename."""
    return [{"from": path, "to": path, "lines": n, "blocks": 1, "rewrite": True}
            for path, n in sorted(found.per_file.items())]
