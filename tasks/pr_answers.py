"""The author's replies in a re-review (ADR-0034): those a delta read is given, and the concerns a reply answered with file:line evidence; reads git through the project, no network."""

import re
from typing import Dict, List, Optional, Set, Tuple

from tasks import kinds
from tasks.projects import Project, ProjectError
from tasks.quotes import quote_lines

REF = re.compile(r"(?<![\w./-])((?:[\w.-]+/)*[\w.-]+\.\w+):(\d+)(?:-(\d+))?")
BLOCK = re.compile(r"\n[ \t]*\n|\n(?=[ \t]*(?:[-*+]|\d+[.)])[ \t])")
MAX_CITED_LINES = 200
MIN_CITED_CHARS = 8
STANDING_KEYS = ("severity", "file", "quote", "claim")


def first_review(record: dict) -> Optional[str]:
    """When the first review at the record's head was posted, or None."""
    stamps = [r["posted_utc"] for r in list(record.get("earlier") or []) + [record.get("review")]
              if r and r.get("posted_utc")]
    return min(stamps) if stamps else None


def unanswered(record: dict, replies: List[dict]) -> List[dict]:
    """The replies posted since the first review at the record's head that
    no re-read at that head took, oldest first."""
    since = first_review(record)
    taken = {i for e in record.get("rereads") or [] for i in e["replies"]}
    return [r for r in replies if since and r["created_utc"] > since and r["id"] not in taken]


def for_delta(proj: Project, record: dict, replies: List[dict]) -> Tuple[List[dict], int]:
    """The replies a delta read from the record's head is given, oldest
    first: the newest unanswered ones that fit the kind's caps, none that
    matches the project's denylist; and how many were left out."""
    new = unanswered(record, replies)
    deny = proj.deny_patterns()
    sent, chars = [], 0
    for r in reversed(new):
        if (len(sent) == kinds.MAX_REPLIES or chars + len(r["text"]) > kinds.MAX_TEXT
                or any(p.search(r["text"]) for p in deny)):
            continue
        sent.append(r)
        chars += len(r["text"])
    return sent[::-1], len(new) - len(sent)


def tree_paths(proj: Project, head: str, cache: Dict[str, List[str]]) -> List[str]:
    if head not in cache:
        try:
            cache[head] = proj.git("ls-tree", "-r", "--name-only", head).splitlines()
        except ProjectError:
            cache[head] = []
    return cache[head]


def resolve_path(name: str, paths: List[str]) -> Optional[str]:
    if name in paths:
        return name
    found = [p for p in paths if p.endswith("/" + name)]
    return found[0] if len(found) == 1 else None


def refs(proj: Project, head: str, block: str, cache: Dict[str, List[str]]
         ) -> List[Tuple[str, Set[int], str]]:
    """Each path:N or path:N-M in the block that names lines a file at the
    head holds, as (path, lines, their text)."""
    out = []
    for m in REF.finditer(block):
        path = resolve_path(m[1], tree_paths(proj, head, cache))
        start, end = int(m[2]), int(m[3] or m[2])
        if not path or not 1 <= start <= end or end - start >= MAX_CITED_LINES:
            continue
        try:
            lines = proj.show(head, path).splitlines()
        except ProjectError:
            continue
        if end <= len(lines):
            out.append((path, set(range(start, end + 1)), "\n".join(lines[start - 1:end])))
    return out


def _answers(proj: Project, head: str, concern: dict, found: List[Tuple[str, Set[int], str]]
             ) -> List[Tuple[str, Set[int], str]]:
    """The evidence a block cites for the concern: none unless the block names
    the concern's own lines; else each other citation with code enough to find."""
    try:
        spans = quote_lines(proj.show(head, concern["file"]), concern["quote"])
    except ProjectError:
        return []
    own = [r for r in found if r[0] == concern["file"] and r[1] & spans]
    if not own:
        return []
    return [r for r in found if r not in own and len("".join(r[2].split())) >= MIN_CITED_CHARS]


def answered(proj: Project, records: List[dict], replies: List[dict], head: str) -> dict:
    """answered_before: each concern that stood after a review at another head
    and that a reply to that review answered with file:line evidence, with
    that head, the reply and the cited lines; a reply answers the latest
    review whose head's first review came before it."""
    reviewed = sorted(((first_review(r), r) for r in records
                       if r["head"] != head and first_review(r)), key=lambda x: x[0])
    out, seen, cache = [], set(), {}
    for reply in replies:
        target = None
        for stamp, record in reviewed:
            target = record if stamp < reply["created_utc"] else target
        concerns = [f for f in (target or {}).get("standing") or [] if f["severity"] == "concern"]
        if not concerns:
            continue
        for block in BLOCK.split(reply["text"]):
            found = refs(proj, target["head"], block, cache)
            for concern in concerns:
                cites = _answers(proj, target["head"], concern, found)
                key = (target["head"], concern["file"], concern["quote"], reply["id"])
                if not cites or key in seen:
                    continue
                seen.add(key)
                where = ", ".join(f"{p}:{min(n)}" + (f"-{max(n)}" if len(n) > 1 else "")
                                  for p, n, _ in cites)
                out.append({**{k: concern[k] for k in STANDING_KEYS}, "head": target["head"],
                            "reply": reply["id"], "how": f"reply {reply['id']} cites {where}",
                            "by_hand": False,
                            "cites": [{"file": p, "quote": text} for p, _, text in cites]})
    return {"answered_before": out} if out else {}
