"""Generated-text tells in the lines a git range adds: code patterns by extension, prose words in docs and commit messages; no model."""

from pathlib import PurePosixPath
from typing import Dict, List, NamedTuple, Optional, Set, Tuple

from agent_tools import affected, moves, prose_tells, unslop_code, where
from agent_tools.unslop_common import FIX as CODE_FIX

PROSE = "slop-word"
FIX = {**CODE_FIX, PROSE: prose_tells.SLOP_FIX}
RULES = unslop_code.RULES + (PROSE,)
SHIPPED = frozenset((rule, lang) for rule in unslop_code.RULES for lang in unslop_code.LANGUAGES)
PROSE_EXT = (".md",)


class UnslopError(Exception):
    """A repository, range or diff that cannot be read; the message says why."""


class Hit(NamedTuple):
    path: str
    line: int
    rule: str
    text: str


class Answer(NamedTuple):
    base: str
    head: str
    files: int
    rules: Tuple[str, ...]
    hits: List[Hit]


def parse_rules(spec: Optional[str]) -> Optional[Tuple[str, ...]]:
    """The rules a --rules list names, in every language; `all` for every rule, None for the shipped patterns."""
    if spec is None:
        return None
    if spec == "all":
        return RULES
    names = tuple(n.strip() for n in spec.split(",") if n.strip())
    unknown = [n for n in names if n not in RULES]
    if unknown:
        raise UnslopError(f"unknown rule {unknown[0]!r} (rules: {', '.join(RULES)}, or all)")
    return names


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
        if side.new:
            _, added, binary = moves.hunk_lines(part)
            if not binary and added:
                out.setdefault(side.path, set()).update(number for number, _ in added)
    return out


def _prose(text: str) -> List[Tuple[int, str]]:
    return [(n, word) for n, word, _ in prose_tells.prose_hits(text)]


def wanted(rule: str, ext: str, rules: Optional[Tuple[str, ...]]) -> bool:
    if rules is None:
        return rule == PROSE or (rule, unslop_code.language(ext)) in SHIPPED
    return rule in rules


def file_hits(path: str, text: str, added: Set[int], rules: Optional[Tuple[str, ...]]) -> List[Hit]:
    ext = PurePosixPath(path).suffix.lower()
    hits = [Hit(path, f.line, f.rule, f.text) for f in unslop_code.scan(ext, text)
            if wanted(f.rule, ext, rules) and any(n in added for n in range(f.line, f.end + 1))]
    if ext in PROSE_EXT:
        hits += [Hit(path, n, PROSE, word) for n, word in _prose(text) if n in added
                 and wanted(PROSE, ext, rules)]
    return sorted(hits, key=lambda h: (h.line, h.rule))


def message_hits(repo: str, base: str, head: str, rules: Optional[Tuple[str, ...]]) -> List[Hit]:
    if not wanted(PROSE, "", rules):
        return []
    raw = _git(repo, ["log", "--reverse", "--no-merges", "--format=%H%x1f%B%x1e", f"{base}..{head}"])
    out = []
    for record in raw.decode("utf-8", "replace").split("\x1e"):
        sha, _, body = record.strip("\n").partition("\x1f")
        out += [Hit(f"commit {sha[:12]}", n, PROSE, word) for n, word in _prose(body)]
    return out


def find(repo: str, spec: str, rules: Optional[Tuple[str, ...]] = None) -> Answer:
    """The hits of the chosen rules on the lines the range adds, files in path order, then commit messages."""
    try:
        base, head = affected.resolve_range(repo, spec)
    except affected.AffectedError as exc:
        raise UnslopError(str(exc)) from None
    added = added_lines(repo, base, head)
    paths = sorted(p for p in added if PurePosixPath(p).suffix.lower() in PROSE_EXT
                   or unslop_code.supported(PurePosixPath(p).suffix.lower()))
    try:
        texts = where._blobs(repo, head, paths) if paths else {}
    except where.WhereError as exc:
        raise UnslopError(str(exc)) from None
    hits: List[Hit] = []
    for path in paths:
        hits += file_hits(path, texts[path], added[path], rules)
    return Answer(base, head, len(added), rules or tuple(sorted({r for r, _ in SHIPPED} | {PROSE})),
                  hits + message_hits(repo, base, head, rules))


def describe(answer: Answer) -> Tuple[List[str], List[str]]:
    """(head line, one block per hit: its place, rule and fix, then its text)."""
    head = f"unslop {answer.base[:12]}..{answer.head[:12]}: {answer.files} files, {len(answer.hits)} hits"
    body = []
    for hit in answer.hits:
        body += [f"{hit.path}:{hit.line}: {hit.rule}: {FIX[hit.rule]}", f"    {hit.text}"]
    return [head], body


def as_json(answer: Answer) -> dict:
    return {"base": answer.base, "head": answer.head, "files": answer.files, "rules": list(answer.rules),
            "count": len(answer.hits),
            "hits": [{"file": h.path, "line": h.line, "rule": h.rule, "text": h.text, "fix": FIX[h.rule]}
                     for h in answer.hits]}
