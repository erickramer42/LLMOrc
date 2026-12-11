"""Check-differ facts for the context pack (ADR-0069): a guard the diff removes, moves deeper, demotes to else-if, or leaves a sibling of."""

import re
from typing import List, NamedTuple, Optional, Tuple

from diff_reader import Hunk

_IF = re.compile(r"^\s*(?:\}\s*)?(?P<else>else\s+)?if\s*\((?P<cond>.*)\)\s*\{?\s*$")
_TEST = re.compile(r"\b(?:if|while|switch)\s*\(|\?")
_CONDITIONAL = re.compile(r"^\s*(?:\}\s*)?(?:else\s+if\s*\(|if\s*\(|else\b)")
_RETURN_ERR = re.compile(r"\breturn\s+(\w*(?:ERR|FAIL|INVALID)\w*)\s*;")
_MEMBER_USE = re.compile(r"\b\w+(?:\[[^\]]*\])?\s*(?:->|\.)")
_FIELD = re.compile(r"(?:->|\.)\s*(\w+)")
_CALL = re.compile(r"\b\w+\s*\(")
_CAST = re.compile(r"\b\w+_cast\s*<[^<>]*>")
_SCOPED = re.compile(r"\b\w+(?:::\w+)+")
_STAR_LINE = re.compile(r"\s*\*(\s|/|$)")
_SKIP_IDS = {"nullptr", "true", "false", "sizeof", "std", "NULL"}
SIBLING_WINDOW = 4


class Row(NamedTuple):
    tag: str
    raw: str
    code: str
    depth: int
    stack: tuple


def blank(raw: str, in_comment: bool) -> Tuple[str, bool]:
    """raw with comments and string and char contents replaced by spaces;
    the second value says the line ends inside a block comment. A line
    that looks like a block comment's middle, seen outside one, is blanked."""
    if not in_comment and _STAR_LINE.match(raw):
        in_comment = True
    out, i, n = [], 0, len(raw)
    while i < n:
        two = raw[i:i + 2]
        if in_comment:
            end = two == "*/"
            out.append("  " if end else " ")
            in_comment = not end
            i += 2 if end else 1
        elif two == "/*":
            in_comment = True
            out.append("  ")
            i += 2
        elif two == "//":
            out.append(" " * (n - i))
            break
        elif raw[i] in "\"'":
            j = i + 1
            while j < n and raw[j] != raw[i]:
                j += 2 if raw[j] == "\\" else 1
            out.append(raw[i] + " " * max(0, min(j, n) - i - 1) + (raw[i] if j < n else ""))
            i = j + 1
        else:
            out.append(raw[i])
            i += 1
    return "".join(out)[:n], in_comment


def rows(lines: List[Tuple[str, str]], keep: str) -> List[Row]:
    """One side of a hunk (keep: the tags on that side) with brace depth
    and the enclosing openers per line."""
    out: List[Row] = []
    depth, stack, in_comment = 0, [], False
    for tag, raw in lines:
        if tag not in keep:
            continue
        code, in_comment = blank(raw, in_comment)
        body = code.lstrip()
        lead = len(body) - len(body.lstrip("}"))
        for _ in range(lead):
            depth -= 1
            if stack:
                stack.pop()
        out.append(Row(tag, raw, code, depth, tuple(stack)))
        for ch in body[lead:]:
            if ch == "{":
                depth += 1
                stack.append((code.strip(), tag, raw[:1] not in ("", " ", "\t", "}")))
            elif ch == "}":
                depth -= 1
                if stack:
                    stack.pop()
    return out


def guard_ids(cond: str) -> List[str]:
    """The variables and fields a condition tests: no objects of member
    access, scope-qualified or capitalized names, called names or keywords."""
    text = _SCOPED.sub("", _CAST.sub("", cond))
    text = _MEMBER_USE.sub("", text)
    text = _CALL.sub("(", text)
    ids = re.findall(r"\b[A-Za-z_]\w*\b", text)
    return sorted({i for i in ids if i not in _SKIP_IDS and not re.fullmatch(r"[A-Z]\w*|k[A-Z]\w*", i)})


def _norm(cond: str) -> str:
    return re.sub(r"\s+", "", cond)


def _show(text: str, limit: int = 100) -> str:
    text = " ".join(text.split())
    return text if len(text) <= limit else text[:limit - 3] + "..."


def _removed_guards(old: List[Row]):
    """(row, condition) for each removed if or else-if on one line, left
    out when its function's own header is removed too."""
    for row in old:
        m = _IF.match(row.code) if row.tag == "-" else None
        if m and not any(tag == "-" and col0 for _, tag, col0 in row.stack):
            yield row, m.group("cond").strip()


def _tests(side: List[Row], ids: List[str]) -> List[Row]:
    pats = [re.compile(r"\b" + re.escape(i) + r"\b") for i in ids]
    return [r for r in side if _TEST.search(r.code) and any(p.search(r.code) for p in pats)]


def _indent(raw: str) -> int:
    return len(raw) - len(raw.lstrip())


def _demoted(stream: List[Row], norm: str) -> Optional[Tuple[Row, Row]]:
    """(else-if row, the added if that heads its chain) when the condition
    came back as an else-if. The chain is matched by indentation, so it
    holds across hunks."""
    for j, row in enumerate(stream):
        m = _IF.match(row.code)
        if not (m and m.group("else") and _norm(m.group("cond")) == norm):
            continue
        for head in reversed(stream[:j]):
            if not head.code.strip():
                continue
            if _indent(head.raw) < _indent(row.raw):
                break
            if _indent(head.raw) == _indent(row.raw) and head.tag == "+" and re.match(r"\s*if\s*\(", head.code):
                return row, head
    return None


def _moved(own: List[Row], file_tests: List[Row], ids: List[str], old_depth: int) -> Optional[Row]:
    """The first test of the ids in this hunk, when every test of them in
    the file lies deeper than the removed guard and sits inside a new
    conditional opener."""
    tests = _tests(own, ids)
    if not tests or len(tests) != len(file_tests) or min(t.depth for t in tests) <= old_depth:
        return None
    first = min(tests, key=lambda t: t.depth)
    if not first.stack:
        return None
    code, tag, _ = first.stack[-1]
    return first if tag == "+" and _CONDITIONAL.match(code) else None


def _mentioned(side: List[Row], ids: List[str]) -> bool:
    """Whether any of the ids still occurs on the new side."""
    return any(re.search(r"\b" + re.escape(i) + r"\b", r.code) for i in ids for r in side)


def _kept_in_base(base: Optional[str], gone: set, ids: List[str]) -> bool:
    """Whether the base file tests the ids on a line the diff does not remove."""
    if not base:
        return False
    lines = [Row(" ", ln, blank(ln, False)[0], 0, ()) for ln in base.splitlines() if ln.strip() not in gone]
    return bool(_tests(lines, ids))


def depth_facts(path: str, hunk_list: List[Hunk], base: Optional[str]) -> List[str]:
    """Facts about each guard the diff removes: demoted to an else-if
    behind a new branch, moved deeper, or dropped."""
    olds = [rows(h.lines, " -") for h in hunk_list]
    news = [rows(h.lines, " +") for h in hunk_list]
    stream = [r for rs in news for r in rs]
    gone = {r.raw.strip() for rs in olds for r in rs if r.tag == "-"}
    out = []
    for old, own in zip(olds, news):
        for row, cond in _removed_guards(old):
            ids = guard_ids(cond)
            if ids:
                out.extend(_guard_fact(path, cond, ids, row, own, stream, base, gone))
    return out


def _guard_fact(path, cond, ids, row, own, stream, base, gone) -> List[str]:
    head = f"[{path}] guard"
    demoted = _demoted(stream, _norm(cond))
    if demoted:
        return [f"{head} demoted: removed if ({_show(cond)}); it is now else if ({_show(cond)}) "
                f"behind {_show(demoted[1].raw.strip())}"]
    file_tests = _tests(stream, ids)
    moved = _moved(own, file_tests, ids, row.depth)
    if moved:
        opener = _show(moved.stack[-1][0].lstrip("} "))
        return [f"{head} moved deeper: removed if ({_show(cond)}); the test of {', '.join(ids)} "
                f"now sits only inside {opener}"]
    if (not file_tests and not _CALL.search(_CAST.sub("", cond)) and _mentioned(stream, ids)
            and not _kept_in_base(base, gone, ids)):
        return [f"{head} removed: if ({_show(cond)}); no line of the new side tests {', '.join(ids)}"]
    return []


def sibling_facts(path: str, hunk: Hunk, base: Optional[str]) -> List[str]:
    """Facts for a removed check that returns an error: the same field and
    error checked elsewhere in the base file, outside the hunk's removed lines."""
    if not base:
        return []
    old = rows(hunk.lines, " -")
    gone = {r.raw.strip() for r in old if r.tag == "-"}
    base_lines = base.split("\n")
    out = []
    for n, row in enumerate(old):
        m = _IF.match(row.code) if row.tag == "-" else None
        err = next((_RETURN_ERR.search(r.code) for r in old[n + 1:n + 1 + SIBLING_WINDOW]
                    if _RETURN_ERR.search(r.code)), None)
        fields = set(_FIELD.findall(m.group("cond"))) if m else set()
        if not (m and err and fields):
            continue
        for at, line in enumerate(base_lines):
            sib = _IF.match(line)
            window = "\n".join(base_lines[at + 1:at + 1 + SIBLING_WINDOW])
            if (sib and line.strip() not in gone and fields & set(_FIELD.findall(sib.group("cond")))
                    and err.group(1) in window):
                out.append(f"[{path}] guard removed: if ({_show(m.group('cond'))}) returned {err.group(1)}; the same "
                           f"field and error are checked at base line {at + 1}: {_show(line.strip())}")
    return out


def facts(path: str, hunk_list: List[Hunk], base: Optional[str]) -> List[str]:
    """The check-differ facts for one file's hunks."""
    out = depth_facts(path, hunk_list, base)
    for hunk in hunk_list:
        out.extend(sibling_facts(path, hunk, base))
    return out
