"""A pull request read's moves plan: which hunks of a mostly-moved change the read keeps, where moved code landed, and each moved block to record; git through the project and agent_tools.moves, no network."""

import re
from typing import Dict, Iterable, List, NamedTuple, Optional, Set, Tuple

from agent_tools import moves
from tasks import board_context, board_moves, board_split, kinds
from tasks.projects import MovesRule, Project, ProjectError

SUBSTANTIAL = 8
MAX_ENTRIES = 200_000
SHOWN_BLOCKS = 30


class Run(NamedTuple):
    """Consecutive changed lines of one sign in one file, blank lines left out."""
    path: str
    lines: List[Tuple[int, str]]


class Hunk(NamedTuple):
    path: str
    old_path: str
    key: str
    removed: List[Run]
    added: List[Run]


class Fragment(NamedTuple):
    """A stretch of an added run that equals a stretch of a removed one, line for line."""
    source: str
    source_lines: List[int]
    target: str
    target_lines: List[int]


def _old_path(f: board_context.FileDiff) -> Optional[str]:
    for line in f.header:
        text = line.rstrip("\r\n")
        if text.startswith("rename from "):
            return text[len("rename from "):]
        if text.startswith("--- "):
            path = text[4:].split("\t")[0]
            return f.path if path == "/dev/null" else re.sub(r"^a/", "", path)
    return f.path


def _hunk(f: board_context.FileDiff, old_path: str, key: str, body: List[str]) -> Hunk:
    o, _, n, _ = board_moves.ranges(key)
    runs: Dict[str, List[Run]] = {"-": [], "+": []}
    sign = None
    for line in body[1:]:
        tag = line[:1]
        text = line[1:].rstrip("\r\n")
        if tag in ("-", "+"):
            if sign != tag:
                runs[tag].append(Run(old_path if tag == "-" else f.path, []))
                sign = tag
            if text.strip():
                runs[tag][-1].lines.append((o if tag == "-" else n, text))
            o, n = (o + 1, n) if tag == "-" else (o, n + 1)
        elif tag != "\\":
            sign = None
            o, n = o + 1, n + 1
    return Hunk(f.path, old_path, key, [r for r in runs["-"] if r.lines],
                [r for r in runs["+"] if r.lines])


def match_runs(removed: List[Run], added: List[Run], min_block: int
               ) -> Tuple[List[Fragment], Set[Tuple[str, int]], Set[Tuple[str, int]]]:
    """The fragments of the added runs that equal a stretch of a removed run, each with
    at least min_block substantial lines, each removed line used once; the lines they
    cover, on the added side and on the removed side."""
    index: Dict[str, List[Tuple[int, int]]] = {}
    for r, run in enumerate(removed):
        for i, (_, text) in enumerate(run.lines):
            index.setdefault(text, []).append((r, i))
    used: Set[Tuple[int, int]] = set()
    fragments: List[Fragment] = []
    covered_added: Set[Tuple[str, int]] = set()
    covered_removed: Set[Tuple[str, int]] = set()
    for run in sorted(added, key=lambda r: -len(r.lines)):
        at = 0
        while at < len(run.lines):
            best, found = 0, None
            for r, i in index.get(run.lines[at][1], []):
                if (r, i) in used:
                    continue
                size, there = 0, removed[r].lines
                while (i + size < len(there) and at + size < len(run.lines)
                       and there[i + size][1] == run.lines[at + size][1]
                       and (r, i + size) not in used):
                    size += 1
                if size > best:
                    best, found = size, (r, i)
            span = run.lines[at:at + best]
            if found and sum(len(t.strip()) >= SUBSTANTIAL for _, t in span) >= min_block:
                r, i = found
                taken = removed[r].lines[i:i + best]
                used.update((r, i + k) for k in range(best))
                fragments.append(Fragment(removed[r].path, [n for n, _ in taken], run.path,
                                          [n for n, _ in span]))
                covered_added.update((run.path, n) for n, _ in span)
                covered_removed.update((removed[r].path, n) for n, _ in taken)
                at += best
            else:
                at += 1
    return fragments, covered_added, covered_removed


def _unmatched(answer: moves.Answer, proj: Project) -> Tuple[Set[Tuple[str, int]],
                                                            Set[Tuple[str, int]], Set[str], int]:
    never = tuple(n.rstrip("/") for n in proj.never)

    def kept(path: str) -> bool:
        return not any(path == n or path.startswith(n + "/") for n in never)
    gone = {(m.path, m.line) for m in answer.missing if m.line is not None and kept(m.path)}
    came = {(n.path, n.line) for n in answer.new if n.line is not None and kept(n.path)}
    blobs = {i.path for i in answer.missing + answer.new if i.line is None and kept(i.path)}
    return gone, came, blobs, len(gone) + len(came) + len(blobs)


def _range(numbers: Iterable[int]) -> str:
    low, high = min(numbers), max(numbers)
    return f"{low}-{high}" if low != high else str(low)


def _blocks(fragments: List[Fragment], added: Set[Tuple[str, int]],
            removed: Set[Tuple[str, int]]) -> List[dict]:
    """Each fragment either end of which a dropped hunk held, in order of where it landed."""
    rows = []
    for fr in fragments:
        if (any((fr.target, n) in added for n in fr.target_lines)
                or any((fr.source, n) in removed for n in fr.source_lines)):
            rows.append((fr.target, fr.target_lines[0],
                         {"from": f"{fr.source}:{_range(fr.source_lines)}",
                          "to": f"{fr.target}:{_range(fr.target_lines)}",
                          "lines": len(fr.target_lines)}))
    return [row[2] for row in sorted(rows, key=lambda r: r[:2])]


def plan(proj: Project, base: str, head: str) -> Optional[dict]:
    """What a read of base..head keeps when moves leave it under the cap, or None to read
    it as before: {payload, record}. None when the project turns moves off, a range, diff
    or path is unreadable or ambiguous, no hunk is wholly a move, or what remains is over
    the cap. A hunk is a move only when no line of it is unmatched (agent_tools.moves) and
    each of its lines is in a run of at least min_block substantial lines equal, line for
    line, to a run removed elsewhere."""
    rule = proj.moves
    if rule is None:
        return None
    try:
        answer = moves.find(str(proj.root), f"{base}..{head}")
        text = proj.diff(base, head)[0]
        payload = _payload(proj, rule, answer, text)
        return _checked(proj, text, payload, head) if payload else None
    except (moves.MovesError, ProjectError, OSError, ValueError):
        return None


def _hunks(diffs: List[board_context.FileDiff]) -> Optional[List[Hunk]]:
    out: List[Hunk] = []
    for f in diffs:
        old = _old_path(f)
        if old is None or any('"' in line for line in f.header[:1]):
            return None
        out += [_hunk(f, old, k, body) for k, body in f.hunks]
    return out


def _payload(proj: Project, rule: MovesRule, answer: moves.Answer, text: str
             ) -> Optional[dict]:
    gone, came, blobs, unmatched = _unmatched(answer, proj)
    diffs = board_context.file_diffs(text)
    hunks = _hunks(diffs)
    if (hunks is None or unmatched > kinds.MAX_DIFF_LINES
            or sum(len(r.lines) for h in hunks for r in h.removed + h.added) > MAX_ENTRIES):
        return None
    fragments, got_added, got_removed = match_runs(
        [r for h in hunks for r in h.removed], [r for h in hunks for r in h.added],
        rule.min_block)

    def is_move(h: Hunk) -> bool:
        removed = [(r.path, n) for r in h.removed for n, _ in r.lines]
        added = [(r.path, n) for r in h.added for n, _ in r.lines]
        return (bool(removed or added) and not any(x in gone for x in removed)
                and not any(x in came for x in added)
                and all(x in got_removed for x in removed) and all(x in got_added for x in added))
    files: Dict[str, dict] = {}
    dropped_added: Set[Tuple[str, int]] = set()
    dropped_removed: Set[Tuple[str, int]] = set()
    renamed: List[dict] = []
    for f in diffs:
        mine = [h for h in hunks if h.path == f.path]
        build = rule.is_build(f.path)
        moved = [] if build else [h for h in mine if is_move(h)]
        if not f.hunks and any(line.startswith("similarity index 100%") for line in f.header):
            renamed.append({"from": _old_path(f), "to": f.path, "lines": 0, "renamed": True})
            continue
        spec = {"keep": [h.key for h in mine if h not in moved], "landed": [],
                "header": build or not f.hunks or f.path in blobs or any(
                    line.startswith(("old mode", "new mode", "Binary files", "GIT binary"))
                    for line in f.header)}
        for h in moved:
            dropped_removed.update((r.path, n) for r in h.removed for n, _ in r.lines)
            dropped_added.update((r.path, n) for r in h.added for n, _ in r.lines)
            spec["landed"] += [[r.lines[0][0], r.lines[-1][0]] for r in h.added]
        if moved or spec["keep"] or spec["header"]:
            files[f.path] = spec
    if not (dropped_added or dropped_removed or renamed):
        return None
    return {"context": rule.context, "unmatched": unmatched, "files": files,
            "blocks": _blocks(fragments, dropped_added, dropped_removed) + renamed}


def _checked(proj: Project, text: str, payload: dict, head: str) -> Optional[dict]:
    shown = board_moves.reduce(text, payload, lambda p: proj.show(head, p))
    rows = board_split.file_lines(shown)
    lines = sum(n for _, n, _ in rows)
    if not shown.strip() or not lines or lines > kinds.MAX_DIFF_LINES or (
            len(rows) > kinds.MAX_DIFF_FILES):
        return None
    record = {"unmatched": payload["unmatched"], "context": payload["context"],
              "read_lines": lines, "read_files": len(rows), "blocks": payload["blocks"]}
    return {"payload": payload, "record": record}


def lines(record: dict) -> List[str]:
    """The review's lines for a read cut by moves: what was read and each moved block
    checked unchanged, the first SHOWN_BLOCKS of them."""
    got = record.get("moves")
    if not got:
        return []
    blocks = got["blocks"]
    total = sum(b["lines"] for b in blocks)
    out = ["", f"Moves: {got['unmatched']} lines matched no move; this read took {got['read_lines']} "
               f"changed lines in {got['read_files']} files, not the whole change. "
               f"Checked: moved unchanged, {len(blocks)} blocks, {total} lines:", ""]
    for b in blocks[:SHOWN_BLOCKS]:
        what = "renamed, no edits" if b.get("renamed") else f"{b['lines']} lines"
        out.append(f"- `{b['from']}` to `{b['to']}` ({what})")
    if len(blocks) > SHOWN_BLOCKS:
        out.append(f"- and {len(blocks) - SHOWN_BLOCKS} more, in the read's result")
    return out
