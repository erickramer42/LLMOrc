"""Generated-text and style tells in the lines a git range adds: Markdown files and commit messages, through the shared prose rules; no model."""

from pathlib import PurePosixPath
from typing import Dict, List, NamedTuple, Optional, Set, Tuple

from agent_tools import affected, moves, prose_check, prose_tells, ui_copy, where
from agent_tools.prose_check import Hit

PROSE_EXT = (".md",)


class UnslopError(Exception):
    """A repository, range or diff that cannot be read; the message says why."""


class Answer(NamedTuple):
    base: str
    head: str
    files: int
    hits: List[Hit]


def _git(repo: str, args: List[str]) -> bytes:
    try:
        return moves._git(repo, args)
    except moves.MovesError as exc:
        raise UnslopError(str(exc)) from None


def added_lines(repo: str, base: str, head: str) -> Dict[str, Set[int]]:
    """Each changed file's added line numbers at head."""
    sides, _ = moves.raw_sides(_git(repo, ["diff", "--raw", "-z", "--no-renames", "--no-abbrev", base, head]))
    parts = moves.sections(_git(repo, moves.DIFF + [base, head])) if sides else []
    if len(sides) != len(parts):
        raise UnslopError(f"the diff has {len(parts)} file sections for {len(sides)} changed files")
    out: Dict[str, Set[int]] = {}
    for side, part in zip(sides, parts):
        _, added, binary = moves.hunk_lines(part)
        if not binary and added:
            out.setdefault(side.path, set()).update(number for number, _ in added)
    return out


def extra_rules(repo: str) -> prose_tells.Extra:
    try:
        return prose_tells.load_extra(repo)
    except prose_tells.ProseError as exc:
        raise UnslopError(str(exc)) from None


def message_hits(repo: str, base: str, head: str, extra: prose_tells.Extra) -> List[Hit]:
    """The message rules over each non-merge commit's message in the range, oldest first."""
    return prose_check.commit_hits(_git(repo, prose_check.log_args(base, head)).decode("utf-8", "replace"), extra)


def ui_hits(repo: str, head: str, added: Dict[str, Set[int]], sources: List[dict],
            extra: prose_tells.Extra) -> List[Hit]:
    """The prose rules over the strings of the project's user-facing sources that sit on added lines."""
    paths = sorted(p for p in added if ui_copy.kind_of(p, sources))
    try:
        texts = where._blobs(repo, head, paths) if paths else {}
    except where.WhereError as exc:
        raise UnslopError(str(exc)) from None
    return ui_copy.hits(ui_copy.by_file(texts, sources), added, extra)


def refused_doc_hits(repo: str, base: str, head: str, extra: prose_tells.Extra) -> List[Hit]:
    """The findings of the rules the project's prose_refuse.json `refuse_docs` names on the Markdown lines the range adds."""
    if not extra.refuse_docs:
        return []
    added = added_lines(repo, base, head)
    paths = sorted(p for p in added if PurePosixPath(p).suffix.lower() in PROSE_EXT
                   and prose_tells.doc_rules(p) is not None)
    try:
        texts = where._blobs(repo, head, paths) if paths else {}
    except where.WhereError as exc:
        raise UnslopError(str(exc)) from None
    return [Hit(path, f.line, f.rule, f.text, f.fix) for path in paths
            for f in prose_tells.check_markdown(texts[path], path, extra, added[path], refused=True)]


def find(repo: str, spec: str, messages: bool = True, ui_sources: Optional[List[dict]] = None) -> Answer:
    """The prose findings on the lines the range adds, files in path order, then the strings of `ui_sources` files,
    then commit messages when `messages`."""
    try:
        base, head = affected.resolve_range(repo, spec)
    except affected.AffectedError as exc:
        raise UnslopError(str(exc)) from None
    extra = extra_rules(repo)
    added = added_lines(repo, base, head)
    paths = sorted(p for p in added if PurePosixPath(p).suffix.lower() in PROSE_EXT
                   and prose_tells.doc_rules(p) is not None)
    try:
        texts = where._blobs(repo, head, paths) if paths else {}
    except where.WhereError as exc:
        raise UnslopError(str(exc)) from None
    hits: List[Hit] = []
    for path in paths:
        hits += [Hit(path, f.line, f.rule, f.text, f.fix)
                 for f in prose_tells.check_markdown(texts[path], path, extra, added[path])]
    hits += ui_hits(repo, head, added, ui_sources, extra) if ui_sources else []
    return Answer(base, head, len(added), hits + (message_hits(repo, base, head, extra) if messages else []))


def describe(answer: Answer) -> Tuple[List[str], List[str]]:
    """(head line, one block per hit: its place, rule and fix, then its text)."""
    head = f"unslop {answer.base[:12]}..{answer.head[:12]}: {answer.files} files, {len(answer.hits)} hits"
    body = []
    for hit in answer.hits:
        body += [f"{hit.path}:{hit.line}: {hit.rule}: {hit.fix}", f"    {hit.text.strip()[:160]}"]
    return [head], body


def as_json(answer: Answer) -> dict:
    return {"base": answer.base, "head": answer.head, "files": answer.files, "count": len(answer.hits),
            "hits": [{"file": h.path, "line": h.line, "rule": h.rule, "text": h.text, "fix": h.fix}
                     for h in answer.hits]}
