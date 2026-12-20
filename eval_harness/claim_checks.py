"""The Fortieth Measurement's F2 and F3 checks of a finding's claim against the files its read was given; pure, no board, git or model."""

import re
from typing import Dict, List, Set

from llmorch import index_symbols
from llmorch.diff_reader import IDENT, code_like, read_diff

QUOTED = re.compile(r"`([^`\n]+)`|\"([^\"\n]+)\"|“([^”\n]+)”")
ELLIPSIS = re.compile(r"\.\.\.|…")
MIN_QUOTED = 8


def _squash(text: str) -> str:
    return " ".join(text.split())


def quoted_spans(claim: str) -> List[str]:
    """The text a claim quotes in backticks or double quotation marks, split
    at ellipses, each span with at least MIN_QUOTED characters that are not
    spaces."""
    out = []
    for match in QUOTED.finditer(claim):
        for part in ELLIPSIS.split(next(g for g in match.groups() if g is not None)):
            part = _squash(part)
            if len(part.replace(" ", "")) >= MIN_QUOTED:
                out.append(part)
    return out


def removed_runs(diff: str) -> List[str]:
    """Each run of the diff's consecutive removed lines, joined, whitespace collapsed."""
    runs: List[List[str]] = [[]]
    for tag, text in read_diff(diff):
        if tag == "-":
            runs[-1].append(text)
        elif runs[-1]:
            runs.append([])
    return [_squash(" ".join(r)) for r in runs if r]


def unfound_quotes(claim: str, given: Dict[str, str], diff: str) -> List[str]:
    """F3: the spans a claim quotes that are in no given file at the head
    and in no run of the diff's removed lines, whitespace collapsed."""
    texts = [_squash(t) for t in given.values()] + removed_runs(diff)
    return [s for s in quoted_spans(claim) if not any(s in t for t in texts)]


def claim_names(claim: str) -> Set[str]:
    """The identifiers a claim names: code-like ones anywhere, and every
    one inside backticks."""
    names = {n for n in IDENT.findall(claim) if code_like(n)}
    for match in QUOTED.finditer(claim):
        if match.group(1) is not None:
            names |= set(IDENT.findall(match.group(1)))
    return names


def defines(path: str, text: str, name: str) -> bool:
    """Whether the file defines the name, as the index's symbol pass reads it."""
    if index_symbols.language_of(path) is None:
        return False
    found = index_symbols.sites(text, path, name) or []
    return any(site.kind != "use" for site in found)


def unread_names(claim: str, given: Dict[str, str], elsewhere: Dict[str, str]) -> Set[str]:
    """F2: the names a claim uses that a file outside the read defines
    (elsewhere: the head's other files that name it) and no given file does."""
    return {n for n in claim_names(claim)
            if not any(defines(p, t, n) for p, t in given.items())
            and any(defines(p, t, n) for p, t in elsewhere.items() if p not in given)}
