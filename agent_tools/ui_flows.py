"""Word budgets and legalese tells per UI flow (lanes.json prose.ui_flows), read from the strings ui_copy.py extracts."""

import re
from typing import Callable, Dict, List, NamedTuple, Optional, Set, Tuple, Union

from agent_tools import ui_copy, where

BIGGEST = 3
SENTENCE = re.compile(r"(?<=[.!?])\s+")
MIN_WORDS = 4
RISK = [re.compile(rx, re.IGNORECASE) for rx in
        (r"\bat your own risk\b", r"\bwithout (?:any )?warrant(?:y|ies)\b", r"\bliabilit(?:y|ies)\b", r"\bliable\b")]


class Flow(NamedTuple):
    name: str
    sources: List[str]
    words: int
    keys: Union[str, List[str], None] = None


def _keys_ok(keys) -> bool:
    if keys is None:
        return True
    if isinstance(keys, str):
        try:
            return bool(keys) and re.compile(keys) is not None
        except re.error:
            return False
    return isinstance(keys, list) and bool(keys) and all(isinstance(k, str) and k for k in keys)


def problem(flows) -> str:
    """Why a prose.ui_flows value cannot be used, or an empty string."""
    shape = "ui_flows is a non-empty list of {name, sources: [globs], words: a whole number above 0, optional keys: a regex or a list of string ids}"
    if not isinstance(flows, list) or not flows:
        return shape
    names: Set[str] = set()
    for item in flows:
        ok = isinstance(item, dict) and {"name", "sources", "words"} <= set(item) <= {"name", "sources", "words", "keys"} and isinstance(item["name"], str) \
            and bool(item["name"].strip()) and isinstance(item["sources"], list) and bool(item["sources"]) \
            and all(isinstance(g, str) and g.strip() for g in item["sources"]) \
            and isinstance(item["words"], int) and not isinstance(item["words"], bool) and item["words"] > 0 \
            and _keys_ok(item.get("keys"))
        if not ok or item["name"] in names:
            return shape + ", names unique"
        names.add(item["name"])
    return ""


def flows_of(items: List[dict]) -> List[Flow]:
    return [Flow(i["name"], i["sources"], i["words"], i.get("keys")) for i in items]


def words(text: str) -> int:
    return len(text.split())


def _matches(flow: Flow, path: str) -> bool:
    return any(ui_copy.glob_re(g).match(path) for g in flow.sources)


def _selected(flow: Flow, c: ui_copy.Copy) -> bool:
    if flow.keys is None:
        return True
    if isinstance(flow.keys, str):
        return bool(c.key) and re.search(flow.keys, c.key) is not None
    return c.key in flow.keys


def strings(repo: str, rev: str, flow: Flow, sources: List[dict]) -> List[ui_copy.Copy]:
    """The flow's strings at the revision: every file matching its globs and one of the ui_sources, narrowed to its keys when it has them."""
    listing = where._git(repo, ["ls-tree", "-r", "--name-only", rev])
    if listing.returncode != 0:
        raise where.WhereError(f"git ls-tree failed: {listing.stderr.decode('utf-8', 'replace').strip()}")
    paths = sorted(p for p in listing.stdout.decode("utf-8", "replace").splitlines()
                   if _matches(flow, p) and ui_copy.kind_of(p, sources))
    texts = where._blobs(repo, rev, paths) if paths else {}
    return [c for found in ui_copy.by_file(texts, sources).values() for c in found if _selected(flow, c)]


def total(found: List[ui_copy.Copy]) -> int:
    return sum(words(c.text) for c in found)


def added_strings(before: List[ui_copy.Copy], after: List[ui_copy.Copy]) -> List[ui_copy.Copy]:
    """The strings of `after` with no equal string left in `before`, the biggest first."""
    left: Dict[Tuple[str, str, str], int] = {}
    for c in before:
        left[(c.path, c.key, c.text)] = left.get((c.path, c.key, c.text), 0) + 1
    new = []
    for c in after:
        if left.get((c.path, c.key, c.text), 0):
            left[(c.path, c.key, c.text)] -= 1
        else:
            new.append(c)
    return sorted(new, key=lambda c: (-words(c.text), c.path, c.line))


def budget(flow: Flow, before: List[ui_copy.Copy], after: List[ui_copy.Copy]) -> Optional[Tuple[str, List[str]]]:
    """('warn' | 'note', lines) when the flow is over its budget: a warning when the range grew it, else a note."""
    was, now = total(before), total(after)
    if now <= flow.words:
        return None
    head = f"{flow.name}: {was} -> {now} words, budget {flow.words}"
    if now <= was:
        return "note", [f"{head}; over budget, not grown by the range"]
    lines = [head + f"; grew by {now - was}"]
    for c in added_strings(before, after)[:BIGGEST]:
        lines.append(f"    {c.path}:{c.line}: {words(c.text)} words: {c.text.strip()[:100]}")
    return "warn", lines


def legalese(flow: Flow, found: List[ui_copy.Copy]) -> List[str]:
    """Flow-level tells: risk phrases twice or more across the flow, and one sentence repeated across its strings."""
    out: List[str] = []
    risk = [(c, m.group(0)) for c in found for rx in RISK for m in rx.finditer(c.text)]
    if len(risk) >= 2:
        out.append(f"{flow.name}: {len(risk)} risk phrases ({', '.join(sorted({t.lower() for _, t in risk}))}) in one flow; "
                   f"say the risk once, plainly, where the person acts")
    seen: Dict[str, Set[Tuple[str, int]]] = {}
    for c in found:
        for sentence in SENTENCE.split(c.text.strip()):
            key = " ".join(sentence.lower().split()).rstrip(".!?")
            if words(key) >= MIN_WORDS:
                seen.setdefault(key, set()).add((c.path, c.line))
    for key, where_ in sorted(seen.items()):
        if len(where_) >= 2:
            path, line = sorted(where_)[0]
            out.append(f"{flow.name}: the sentence \"{key[:80]}\" repeats in {len(where_)} strings (first {path}:{line}); say it once")
    return out


def check(repo: str, base: str, head: str, added: Dict[str, Set[int]], sources: List[dict], flows: List[Flow],
          make: Callable) -> List[object]:
    """ui-copy-budget and ui-copy-legalese results for the flows the range touches."""
    warns: List[str] = []
    notes: List[str] = []
    tells: List[str] = []
    for flow in flows:
        if not any(_matches(flow, p) for p in added):
            continue
        after = strings(repo, head, flow, sources)
        found = budget(flow, strings(repo, base, flow, sources), after)
        if found:
            (warns if found[0] == "warn" else notes).extend(found[1])
        tells += legalese(flow, after)
    out = []
    if warns or notes:
        out.append(make("ui-copy-budget", "warn" if warns else "note", warns + notes))
    if tells:
        out.append(make("ui-copy-legalese", "warn", tells))
    return out
