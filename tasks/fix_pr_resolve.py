"""fix-pr --apply's text work: a conflicted file's hunks, the trimmed window a model merges, the prompts and the checked replies; no git, no model call (ADR-0059)."""

import collections
import json
import re
from dataclasses import dataclass, field
from difflib import SequenceMatcher

from tasks import fix_pr_prompts as prompts

MARKER_SIZE = 15
OPEN, BASE, SPLIT, CLOSE = "<" * MARKER_SIZE, "|" * MARKER_SIZE, "=" * MARKER_SIZE, ">" * MARKER_SIZE
WIDEN = 2
CONTEXT_LINES = 20
CONTEXT_CHARS = 240
FENCE = re.compile(r"^```(?:json)?\s*\n(.*)\n```\s*$", re.S)
MARKERS = re.compile(r"^(<{7}|>{7})( |$)", re.M)


class ReplyError(Exception):
    """A model's reply cannot be applied; the message says why."""


@dataclass
class Block:
    head: list = field(default_factory=list)
    base: list = field(default_factory=list)
    onto: list = field(default_factory=list)


@dataclass
class Window:
    base: tuple
    head: tuple
    onto: tuple


def segments(text: str) -> list:
    """git merge-file --diff3 output (MARKER_SIZE markers) as plain lines and Blocks, in
    order, each line keeping its end."""
    out, cur, part = [], None, None
    for line in text.splitlines(keepends=True):
        bare = line.rstrip("\r\n")
        if bare.startswith(OPEN):
            cur = Block()
            part = cur.head
        elif cur is not None and bare.startswith(BASE):
            part = cur.base
        elif cur is not None and bare == SPLIT:
            part = cur.onto
        elif cur is not None and bare.startswith(CLOSE):
            out.append(cur)
            cur = None
        elif cur is not None:
            part.append(line)
        else:
            out.append(line)
    return out


def blocks(parts: list) -> list:
    return [p for p in parts if isinstance(p, Block)]


def join(parts: list, answers: list) -> str:
    """The file with the n-th Block replaced by answers[n] (a list of lines)."""
    found = iter(answers)
    return "".join("".join(next(found)) if isinstance(p, Block) else p for p in parts)


def _bare(lines) -> list:
    return [x.rstrip("\r\n") for x in lines]


def _map(a: list, b: list, lo: int, hi: int) -> tuple:
    """The range of b that holds a[lo:hi]: equal runs map line for line, as do changed
    runs of one length; a changed run of another length maps whole."""
    span = None
    for tag, i1, i2, j1, j2 in SequenceMatcher(None, a, b, autojunk=False).get_opcodes():
        if tag == "equal" or (i2 - i1 == j2 - j1 and i1 < i2):
            s, e = max(lo, i1), min(hi, i2)
            if s >= e:
                continue
            got = (j1 + s - i1, j1 + e - i1)
        elif (i1 < hi and i2 > lo) if i1 < i2 else lo <= i1 <= hi:
            got = (j1, j2)
        else:
            continue
        span = got if span is None else (min(span[0], got[0]), max(span[1], got[1]))
    return span or (0, len(b))


def window(block: Block) -> Window:
    """The smallest part of the block a model needs: base lines around the head's
    change, widened by WIDEN, and the head and onto lines that hold them."""
    base, head, onto = _bare(block.base), _bare(block.head), _bare(block.onto)
    changed = [(i1, i2) for tag, i1, i2, _, _ in
               SequenceMatcher(None, base, head, autojunk=False).get_opcodes() if tag != "equal"]
    if not base or not changed:
        return Window((0, len(base)), (0, len(head)), (0, len(onto)))
    lo = max(0, min(c[0] for c in changed) - WIDEN)
    hi = min(len(base), max(c[1] for c in changed) + WIDEN)
    return Window((lo, hi), _map(base, head, lo, hi), _map(base, onto, lo, hi))


def _cut(lines: list) -> str:
    out = []
    for line in _bare(lines):
        out.append(line if len(line) <= CONTEXT_CHARS else line[:CONTEXT_CHARS] + " ...")
    return "\n".join(out)


def _text(lines: list) -> str:
    return "".join(x if x.endswith("\n") else x + "\n" for x in lines)


def _flat(parts: list) -> list:
    return [x for p in parts for x in (p.onto if isinstance(p, Block) else [p])]


def hunk_prompt(parts: list, index: int, win: Window, path: str, trunk: str,
                subjects: tuple) -> str:
    """The prompt for the index-th Block's window, with CONTEXT_LINES lines either side
    of it as merged (the onto side inside the block)."""
    spots = [i for i, p in enumerate(parts) if isinstance(p, Block)]
    at, block = spots[index], parts[spots[index]]
    before = _flat(parts[:at]) + block.onto[:win.onto[0]]
    after = block.onto[win.onto[1]:] + _flat(parts[at + 1:])
    return prompts.HUNK.format(
        trunk=trunk, trunk_upper=trunk.upper(), path=path, head_subject=subjects[0] or "(none)",
        onto_subject=subjects[1] or "(none)", before=_cut(before[-CONTEXT_LINES:]),
        base=_text(block.base[slice(*win.base)]), head=_text(block.head[slice(*win.head)]),
        onto=_text(block.onto[slice(*win.onto)]), after=_cut(after[:CONTEXT_LINES]))


def whole_prompt(path: str, trunk: str, why: str, sides: tuple) -> str:
    base, head, onto = sides
    return prompts.WHOLE_FILE.format(trunk=trunk, trunk_upper=trunk.upper(), path=path, why=why,
                                     base=base, head=head, onto=onto)


def reply_json(reply: str) -> dict:
    text = reply.strip()
    fenced = FENCE.match(text)
    try:
        answer = json.loads(fenced[1] if fenced else text)
    except json.JSONDecodeError:
        raise ReplyError("the reply is not one JSON object") from None
    if not isinstance(answer, dict):
        raise ReplyError("the reply is not one JSON object")
    return answer


def merged_lines(reply: str, eol: str) -> list:
    """The merged lines a hunk or whole-file reply holds, each ending in eol."""
    merged = reply_json(reply).get("merged")
    if not isinstance(merged, str):
        raise ReplyError("the reply has no merged text")
    if MARKERS.search(merged):
        raise ReplyError("the merged text holds a conflict marker")
    return [line + eol for line in merged.splitlines()]


def eol_of(lines: list) -> str:
    return "\r\n" if sum(x.endswith("\r\n") for x in lines) * 2 > len(lines) else "\n"


def edits(reply: str, allowed: set) -> tuple:
    """(edits, why) from an edits reply, each edit's file in allowed; raises ReplyError."""
    answer = reply_json(reply)
    found, why = answer.get("edits"), answer.get("why") or ""
    if not isinstance(found, list) or not isinstance(why, str):
        raise ReplyError("the reply has no edits list")
    for e in found:
        if not (isinstance(e, dict) and all(isinstance(e.get(k), str) for k in ("file", "old", "new"))
                and e["old"]):
            raise ReplyError("an edit lacks file, old or new")
        if e["file"] not in allowed:
            raise ReplyError(f"an edit names {e['file']}, not one of {sorted(allowed)}")
    return found, why


def apply_edits(texts: dict, found: list) -> dict:
    """The edited texts: each edit's old found exactly once in its file, as it then reads
    (CRLF files matched and written with CRLF); raises ReplyError."""
    out = dict(texts)
    for e in found:
        text = out[e["file"]]
        crlf = "\r\n" in text
        old, new = (e["old"], e["new"]) if not crlf else (
            e["old"].replace("\r\n", "\n").replace("\n", "\r\n"),
            e["new"].replace("\r\n", "\n").replace("\n", "\r\n"))
        count = text.count(old)
        if count != 1:
            raise ReplyError(f"an edit's old text is found {count} times in {e['file']}, not once")
        out[e["file"]] = text.replace(old, new)
    return out


def append_only(base: str, head: str, onto: str) -> str:
    """onto's lines, then the lines the head added to base that onto did not add too, in the head's order."""
    kept = base.splitlines(keepends=True)
    theirs = collections.Counter(x.rstrip("\r\n") for x in onto.splitlines(keepends=True) if x not in kept)
    added = []
    for x in head.splitlines(keepends=True):
        if x in kept:
            continue
        if theirs[x.rstrip("\r\n")] > 0:
            theirs[x.rstrip("\r\n")] -= 1
            continue
        added.append(x)
    text = onto if onto.endswith("\n") or not onto else onto + "\n"
    return text + "".join(added)


def excerpt(text: str, line: int | None, lines: int) -> str:
    rows = text.splitlines()
    at = (line or 1) - 1
    lo, hi = max(0, at - lines), min(len(rows), at + lines + 1)
    return "\n".join(rows[lo:hi])
