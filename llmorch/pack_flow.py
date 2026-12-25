"""Order and total facts for the lean context pack (ADR-0166): a count tested before the status its call returns, a running total tested against a cap that only grows."""

import re
from typing import List, Optional

from llmorch.diff_reader import DEV_NULL, Hunk, post_image
from llmorch.pack_guards import Row, blank, rows

_IF = re.compile(r"^\s*(?:\}\s*)?(?:else\s+)?if\s*\((?P<cond>.*)\)\s*\{?\s*$")
_TEST = re.compile(r"\b(?:if|while|switch)\s*\(|\?")
_STATUS_CALL = re.compile(r"^\s*(?:[\w:<>]+[\s*&]+)?(?P<s>\w+)\s*=\s*[\w:.>\-]+\s*\((?P<args>.*)\)\s*;\s*$")
_OUT_ARG = re.compile(r"&\s*(\w+)")
_GATE = re.compile(r"^(?:(?:\w+)\s*->\s*)?(?P<x>\w+)\s*(?P<op>>=|>)\s*(?P<cap>[\w:]+)$")
_HEADER = re.compile(r"^[A-Za-z_][\w:<>\s*&~,]*?\b(\w+)\s*\([^;]*$")
_KEYWORDS = {"if", "for", "while", "switch", "return", "else", "do"}


def _show(text: str, limit: int = 100) -> str:
    text = " ".join(text.split())
    return text if len(text) <= limit else text[:limit - 3] + "..."


def _word(name: str) -> re.Pattern:
    return re.compile(r"\b" + re.escape(name) + r"\b")


def _block_end(side: List[Row], at: int) -> int:
    """The index of the first row after side[at] back at side[at]'s depth
    or shallower: the row that closes the block side[at] opens."""
    k = at + 1
    while k < len(side) and side[k].depth > side[at].depth:
        k += 1
    return k


def _first_test(side: List[Row], at: int) -> Optional[int]:
    """The index of the if that follows side[at] at its depth with only
    blank lines between, or None."""
    for k in range(at + 1, len(side)):
        if not side[k].code.strip():
            continue
        return k if side[k].depth == side[at].depth and _IF.match(side[k].code) else None
    return None


def status_facts(path: str, hunk: Hunk) -> List[str]:
    """One line per call that returns a status and fills a count, where
    the first test after the call reads the count and the status is tested
    only inside that branch, the test or a status test being changed."""
    side = rows(hunk.lines, " +")
    out = []
    for i, row in enumerate(side):
        m = _STATUS_CALL.match(row.code)
        j = _first_test(side, i) if m else None
        if j is None:
            continue
        status, cond = m.group("s"), _IF.match(side[j].code).group("cond")
        counts = [o for o in _OUT_ARG.findall(m.group("args")) if _word(o).search(cond)]
        if not counts or _word(status).search(cond):
            continue
        end = _block_end(side, j)
        stop = next((k for k in range(i + 1, len(side)) if side[k].depth < row.depth), len(side))
        tests = [k for k in range(j + 1, stop) if _TEST.search(side[k].code) and _word(status).search(side[k].code)]
        inside = [k for k in tests if k < end]
        if not inside or len(inside) < len(tests) or not any(side[k].code.strip() for k in range(end + 1, stop)):
            continue
        if side[j].tag == "+" or any(side[k].tag == "+" for k in inside):
            out.append(f"[{path}] count before status: after {_show(row.code)} the first test is "
                       f"if ({_show(cond)}), and {status} is tested only inside that branch; past it the code "
                       f"goes on without testing {status}")
    return out


def _function_of(lines: List[str], at: int) -> str:
    for line in reversed(lines[:at + 1]):
        m = _HEADER.match(line)
        if m and m.group(1) not in _KEYWORDS:
            return m.group(1)
    return ""


def _sites(lines: List[str], rx: re.Pattern) -> List[str]:
    found = []
    for n, line in enumerate(lines):
        name = _function_of(lines, n) if rx.search(line) else None
        if name is not None and name not in found:
            found.append(name)
    return found


def _code_lines(text: str) -> List[str]:
    out, in_comment = [], False
    for raw in text.split("\n"):
        code, in_comment = blank(raw, in_comment)
        out.append(code if code.strip() else "")
    return out


def total_facts(path: str, hunk_list: List[Hunk], base: Optional[str]) -> List[str]:
    """One line per added if that returns when a value reaches a cap, where
    the file after the change only increments the value: no decrement,
    and the places that set it to zero named. No line when the base of a
    changed file was not read (only an added file has no base)."""
    if base is None and hunk_list and hunk_list[0].old_path != DEV_NULL:
        return []
    post = post_image(base or "", hunk_list)
    if post is None:
        return []
    lines = _code_lines(post)
    out = []
    for hunk in hunk_list:
        side = rows(hunk.lines, " +")
        for j, row in enumerate(side):
            m = _IF.match(row.code) if row.tag == "+" else None
            gate = _GATE.match(" ".join(m.group("cond").split())) if m else None
            end = _block_end(side, j) if gate else 0
            if not gate or not any(re.search(r"\breturn\b", r.code) for r in side[j + 1:end]):
                continue
            x = re.escape(gate.group("x"))
            grows = _sites(lines, re.compile(r"\+\+\s*(?:\w+\s*->\s*)?" + x + r"\b|\b" + x + r"\s*(?:\+\+|\+=)"))
            shrinks = _sites(lines, re.compile(r"--\s*(?:\w+\s*->\s*)?" + x + r"\b|\b" + x + r"\s*(?:--|-=)"))
            resets = _sites(lines, re.compile(r"\b" + x + r"\s*=\s*0\s*;"))
            if not grows or shrinks:
                continue
            where = f"set to 0 only in {', '.join(r or 'its declaration' for r in resets)}" if resets \
                else "never set to 0 in this file"
            out.append(f"[{path}] running total against a cap: if ({_show(m.group('cond'))}) returns; "
                       f"{gate.group('x')} only grows (in {', '.join(g or 'file scope' for g in grows)}) and is {where}")
    return out


def facts(path: str, hunk_list: List[Hunk], base: Optional[str]) -> List[str]:
    """The order and total facts for one file's hunks."""
    out = total_facts(path, hunk_list, base)
    for hunk in hunk_list:
        out.extend(status_facts(path, hunk))
    return out
