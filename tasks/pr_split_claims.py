"""A split read's finding that says something is missing from the change while another part's files have it (ADR-0137): model-free, over the whole diff's added lines."""

import re
from typing import Dict, List, Optional

from llmorch.diff_reader import read_diff

_THE = r"(?:this|the)\s+(?:pull\s+request|diff|change)"
MISSING = re.compile("|".join((
    rf"\bnot\s+(?:in|part\s+of)\s+{_THE}",
    rf"\b(?:outside|beyond)\s+{_THE}",
    rf"\bnothing\s+in\s+{_THE}",
    rf"\bno\s+(?:\w+\s+){{1,2}}in\s+{_THE}",
    rf"{_THE}(?:'s)?\s+(?:adds|changes|touches|contains|defines|updates|has)\s+(?:no|nothing)\b",
    r"\b(?:adds|defines|includes)\s+no\b")), re.IGNORECASE)
QUOTED = re.compile(r"`([^`\n]{2,80})`")
IDENTIFIER = re.compile(
    r"--[A-Za-z][\w-]*|[\w.-]+(?:/[\w.-]+)+|[\w-]+\.[A-Za-z]{1,5}\b|[A-Za-z_]\w*(?:::\w+)+"
    r"|[A-Za-z]\w*_\w+|[a-z]+(?:[A-Z][a-z0-9]+)+|[A-Z][a-z0-9]+(?:[A-Z][a-z0-9]+)+")
PATH_LIKE = re.compile(r"/|\.[A-Za-z]{1,5}$")


def added_lines(diff_text: str) -> Dict[str, List[str]]:
    """Each file's added lines of the diff."""
    out: Dict[str, List[str]] = {}
    path = None
    for tag, text in read_diff(diff_text):
        if tag == "+++":
            path = text
            out.setdefault(path, [])
        elif tag == "+" and path:
            out[path].append(text)
    return out


def named(claim: str) -> List[str]:
    """The identifiers and paths a claim quotes in backticks, in order."""
    found: List[str] = []
    for span in QUOTED.findall(claim):
        for token in IDENTIFIER.findall(span):
            if token not in found:
                found.append(token)
    return found


def _has(token: str, path: str, lines: List[str]) -> bool:
    if PATH_LIKE.search(token) and (path == token or path.endswith("/" + token)):
        return True
    pattern = re.compile(r"(?<![\w-])" + re.escape(token) + r"(?![\w-])")
    return any(pattern.search(line) for line in lines)


def elsewhere(item: dict, parts: List[dict], added: Dict[str, List[str]]) -> Optional[str]:
    """Why the finding is a follow-up row, or None: its claim says something is
    missing from the change (MISSING), and an identifier or path it quotes is
    in a file of a part the finding does not come from, by that file's path or
    added lines. A file also in one of the finding's own parts is not
    counted: that read had it."""
    own = set(item.get("parts") or [])
    claim = item.get("claim") or ""
    if not own or not MISSING.search(claim):
        return None
    mine = {f for row in parts if row["part"] in own for f in row["files"]}
    other = [(row["part"], f) for row in parts if row["part"] not in own
             for f in row["files"] if f not in mine]
    for token in named(claim):
        for number, path in other:
            if _has(token, path, added.get(path, [])):
                return (f"the claim says {token} is missing from the change, but part "
                        f"{number}'s {path} has it")
    return None
