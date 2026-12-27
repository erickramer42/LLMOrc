"""A pull request read's moves plan: which changed lines of a mostly-moved change the read drops as moved, and each moved block to record; git through the project and agent_tools.moves, no network."""

import re
from typing import Dict, Iterable, List, NamedTuple, Optional, Set, Tuple

from agent_tools import moves
from tasks import board_context, board_moves, board_split, kinds, pr_rewrites
from tasks.projects import MovesRule, Project, ProjectError

SUBSTANTIAL = 8
MAX_ENTRIES = 400_000
SHOWN_BLOCKS = 30


class Run(NamedTuple):
    """Consecutive changed lines of one sign in one file: every line's number and text."""
    path: str
    rows: List[Tuple[int, str]]

    def lines(self) -> List[Tuple[int, str]]:
        return [(n, t) for n, t in self.rows if t.strip()]


class Fragment(NamedTuple):
    """A stretch of an added run that equals a stretch of a removed one, line for line."""
    source: str
    source_lines: List[int]
    target: str
    target_lines: List[int]


class Parsed(NamedTuple):
    path: str
    old_path: str
    removed: List[Run]
    added: List[Run]


def old_path(f: board_context.FileDiff) -> Optional[str]:
    for line in f.header:
        text = line.rstrip("\r\n")
        if text.startswith("rename from "):
            return text[len("rename from "):]
        if text.startswith("--- "):
            path = text[4:].split("\t")[0]
            return f.path if path == "/dev/null" else re.sub(r"^a/", "", path)
    return f.path


def _parse(f: board_context.FileDiff, old_path: str) -> Parsed:
    removed: List[Run] = []
    added: List[Run] = []
    for key, body in f.hunks:
        o, _, n, _ = board_moves.ranges(key)
        sign = None
        for line in body[1:]:
            tag = line[:1]
            text = line[1:].rstrip("\r\n")
            if tag in ("-", "+"):
                if sign != tag:
                    (removed if tag == "-" else added).append(
                        Run(old_path if tag == "-" else f.path, []))
                    sign = tag
                (removed if tag == "-" else added)[-1].rows.append((o if tag == "-" else n, text))
                o, n = (o + 1, n) if tag == "-" else (o, n + 1)
            elif tag != "\\":
                sign = None
                o, n = o + 1, n + 1
    return Parsed(f.path, old_path, removed, added)


def match_runs(removed: List[Run], added: List[Run], min_block: int
               ) -> Tuple[List[Fragment], Set[Tuple[str, int]], Set[Tuple[str, int]]]:
    """The fragments of the added runs that equal a stretch of a removed run, each with
    at least min_block substantial lines, each removed line used once; the lines they
    cover, on the added side and on the removed side."""
    there = [run.lines() for run in removed]
    index: Dict[str, List[Tuple[int, int]]] = {}
    for r, lines in enumerate(there):
        for i, (_, text) in enumerate(lines):
            index.setdefault(text, []).append((r, i))
    used: Set[Tuple[int, int]] = set()
    fragments: List[Fragment] = []
    covered_added: Set[Tuple[str, int]] = set()
    covered_removed: Set[Tuple[str, int]] = set()
    for run in sorted(added, key=lambda r: -len(r.rows)):
        mine = run.lines()
        at = 0
        while at < len(mine):
            best, found = 0, None
            for r, i in index.get(mine[at][1], []):
                if (r, i) in used:
                    continue
                size = 0
                while (i + size < len(there[r]) and at + size < len(mine)
                       and there[r][i + size][1] == mine[at + size][1]
                       and (r, i + size) not in used):
                    size += 1
                if size > best:
                    best, found = size, (r, i)
            span = mine[at:at + best]
            if found and sum(len(t.strip()) >= SUBSTANTIAL for _, t in span) >= min_block:
                r, i = found
                taken = there[r][i:i + best]
                used.update((r, i + k) for k in range(best))
                fragments.append(Fragment(removed[r].path, [n for n, _ in taken], run.path,
                                          [n for n, _ in span]))
                covered_added.update((run.path, n) for n, _ in span)
                covered_removed.update((removed[r].path, n) for n, _ in taken)
                at += best
            else:
                at += 1
    return fragments, covered_added, covered_removed


def _unmatched(answer: moves.Answer, proj: Project, only: Optional[List[str]] = None,
               rewritten: Set[Tuple[str, int]] = frozenset()) -> Tuple[Set[str], int]:
    """The files with an unmatched binary blob, and the count of unmatched lines and blobs,
    in the files `only` names when given, without the lines a rename rewrote."""
    never = tuple(n.rstrip("/") for n in proj.never)
    mine = [i for i in answer.missing + answer.new
            if not any(i.path == n or i.path.startswith(n + "/") for n in never)
            and (only is None or i.path in only) and (i.path, i.line) not in rewritten]
    return {i.path for i in mine if i.line is None}, len(mine)


def _dropped(run: Run, covered: Set[Tuple[str, int]]) -> List[int]:
    """The run's numbers dropped as moved: each covered line, and each blank line between two
    dropped lines of the run (or beside one, at the run's edge)."""
    status = [t.strip() == "" or (run.path, n) in covered for n, t in run.rows]
    real = [i for i, (n, t) in enumerate(run.rows) if t.strip()]
    if not real or not any(status[i] for i in real):
        return []
    out = []
    for i, (n, t) in enumerate(run.rows):
        if t.strip():
            if status[i]:
                out.append(n)
            continue
        before = next((j for j in reversed(real) if j < i), None)
        after = next((j for j in real if j > i), None)
        if all(status[j] for j in (before, after) if j is not None):
            out.append(n)
    return out


def _spans(numbers: Iterable[int]) -> List[List[int]]:
    out: List[List[int]] = []
    for n in sorted(set(numbers)):
        if out and out[-1][1] + 1 == n:
            out[-1][1] = n
        else:
            out.append([n, n])
    return out


def _blocks(fragments: List[Fragment]) -> List[dict]:
    """The moved lines per (source file, target file), by where they landed."""
    rows: Dict[Tuple[str, str], List[int]] = {}
    for fr in fragments:
        got = rows.setdefault((fr.target, fr.source), [0, 0])
        got[0] += len(fr.target_lines)
        got[1] += 1
    return [{"from": src, "to": to, "lines": n, "blocks": b}
            for (to, src), (n, b) in sorted(rows.items())]


def plan(proj: Project, base: str, head: str, only: Optional[List[str]] = None) -> Optional[dict]:
    """What a read of base..head keeps when moves leave it under the cap, or None to read it
    as before: {payload, record}. None when the project turns moves off, a range, diff or path
    is unreadable or ambiguous, no line is dropped as moved, or what remains is over the cap.
    A changed line is dropped as moved only when no line check (agent_tools.moves) leaves it
    unmatched and it is in a run of at least min_block substantial lines equal, line for line,
    to a run removed elsewhere. With `only`, the files of a read of those files whole: the diff,
    the runs and the unmatched lines are theirs alone."""
    got = cut(proj, base, head, only)
    try:
        return _checked(proj, got[1], got[0], head) if got else None
    except ProjectError:
        return None


def cut(proj: Project, base: str, head: str, only: Optional[List[str]] = None
        ) -> Optional[Tuple[dict, str]]:
    """The moves plan of base..head (of the files `only` names) before its size is checked,
    and the diff it cuts; None as plan() is."""
    rule = proj.moves
    if rule is None:
        return None
    try:
        answer = moves.find(str(proj.root), f"{base}..{head}")
        text = proj.diff(base, head, only)[0]
        payload = _payload(proj, rule, answer, text, only)
        return (payload, text) if payload else None
    except (moves.MovesError, ProjectError, OSError, ValueError):
        return None


def over_cap(proj: Project, base: str, head: str, only: Optional[List[str]] = None
             ) -> Optional[dict]:
    """plan() of a read of base..head (of the files `only` names, each whole) when its raw
    diff is over the size cap, as pr-submit cuts one; None when it fits, cannot be diffed or
    no plan brings it under the cap, so the read goes as before."""
    try:
        _, _, lines, files = proj.diff(base, head, only)
    except ProjectError:
        return None
    if lines <= kinds.MAX_DIFF_LINES and files <= kinds.MAX_DIFF_FILES:
        return None
    return plan(proj, base, head, only)


def _parsed(diffs: List[board_context.FileDiff]) -> Optional[List[Parsed]]:
    out: List[Parsed] = []
    for f in diffs:
        old = old_path(f)
        if old is None or any('"' in line for line in f.header[:1]):
            return None
        out.append(_parse(f, old))
    return out


def share(proj: Project, text: str) -> Optional[float]:
    """The share of a diff's added lines of substance that equal, line for line, a run
    removed elsewhere (the lines a moves cut would drop), 0 to 1; None when it cannot
    be parsed or has no such line. Independent of whether the project cuts reads."""
    parsed = _parsed(board_context.file_diffs(text))
    if parsed is None or sum(len(r.rows) for p in parsed for r in p.removed + p.added) > MAX_ENTRIES:
        return None
    added = [r for p in parsed for r in p.added]
    total = sum(len(r.lines()) for r in added)
    if not total:
        return None
    rule = proj.moves or MovesRule()
    _, covered, _ = match_runs([r for p in parsed for r in p.removed], added, rule.min_block)
    return len(covered) / total


def _payload(proj: Project, rule: MovesRule, answer: moves.Answer, text: str,
             only: Optional[List[str]] = None) -> Optional[dict]:
    diffs = board_context.file_diffs(text)
    parsed = _parsed(diffs)
    if parsed is None or sum(len(r.rows) for p in parsed for r in p.removed + p.added) > MAX_ENTRIES:
        return None
    fragments, got_added, got_removed = match_runs(
        [r for p in parsed for r in p.removed], [r for p in parsed for r in p.added],
        rule.min_block)
    rewrites = pr_rewrites.find(parsed, got_added, got_removed)
    blobs, unmatched = _unmatched(answer, proj, only, rewrites.added | rewrites.removed)
    if unmatched > kinds.MAX_DIFF_LINES:
        return None
    got_added |= rewrites.added
    got_removed |= rewrites.removed
    files: Dict[str, dict] = {}
    renamed: List[dict] = []
    any_dropped = False
    for f, p in zip(diffs, parsed):
        build = rule.is_build(f.path)
        if not f.hunks and any(line.startswith("similarity index 100%") for line in f.header):
            renamed.append({"from": p.old_path, "to": f.path, "lines": 0, "blocks": 0,
                            "renamed": True})
            continue
        old: List[int] = []
        new: List[int] = []
        quiet: List[int] = []
        for run in p.added:
            quiet += _dropped(run, rewrites.added)
        for run in p.removed:
            old += _dropped(run, got_removed if not build else rewrites.removed)
        for run in p.added:
            new += _dropped(run, got_added if not build else rewrites.added)
        total = sum(len(r.rows) for r in p.removed + p.added)
        header = (build and len(old) + len(new) < total) or not f.hunks or f.path in blobs or any(
            line.startswith(("old mode", "new mode", "Binary files", "GIT binary"))
            for line in f.header)
        landed = set(new) - set(quiet)
        any_dropped = any_dropped or bool(old or new)
        if len(old) + len(new) < total or header or landed:
            files[f.path] = {"old": _spans(old), "new": _spans(new), "header": header,
                             **({"quiet": _spans(quiet)} if quiet else {})}
    if not (any_dropped or renamed):
        return None
    return {"context": rule.context, "unmatched": unmatched, "files": files,
            "blocks": _blocks(fragments) + pr_rewrites.blocks(rewrites) + renamed}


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
    checked unchanged, the first SHOWN_BLOCKS of them, then the lines rewritten for a renamed
    file, per file."""
    skipped = record.get("generated_unread") or []
    out = ["", f"Not read, generated files the project leaves out of a read ({len(skipped)}): "
           + ", ".join(f"`{p}`" for p in skipped)] if skipped else []
    return out + _moves_lines(record)


def _moves_lines(record: dict) -> List[str]:
    got = record.get("moves") or (record.get("full_read") or {}).get("moves")
    if not got:
        return []
    blocks = [b for b in got["blocks"] if not b.get("rewrite")]
    rewrites = [b for b in got["blocks"] if b.get("rewrite")]
    total = sum(b["lines"] for b in blocks)
    groups = f", in {got['groups']} groups of files" if got.get("groups") else ""
    out = ["", f"Moves: {got['unmatched']} lines matched no move; this read took {got['read_lines']} "
               f"changed lines in {got['read_files']} files{groups}, not the whole change. "
               f"Checked: moved unchanged, {total} lines in {len(blocks)} file pairs:", ""]
    for b in blocks[:SHOWN_BLOCKS]:
        what = "renamed, no edits" if b.get("renamed") else f"{b['lines']} lines"
        out.append(f"- `{b['from']}` to `{b['to']}` ({what})")
    if len(blocks) > SHOWN_BLOCKS:
        out.append(f"- and {len(blocks) - SHOWN_BLOCKS} more, in the read's result")
    if rewrites:
        out += ["", f"Checked: {sum(b['lines'] for b in rewrites)} lines in {len(rewrites)} files "
                    "only name a renamed file by its new path where they named it by its old "
                    "one:", ""]
        out += [f"- `{b['to']}` ({b['lines']} lines)" for b in rewrites[:SHOWN_BLOCKS]]
        if len(rewrites) > SHOWN_BLOCKS:
            out.append(f"- and {len(rewrites) - SHOWN_BLOCKS} more, in the read's result")
    return out
