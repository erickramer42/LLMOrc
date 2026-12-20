"""Arithmetic and bounds facts for the context pack (ADR-0069): a cap checked before it scales, a length field used as a copy length."""

import ast
import re
from typing import Dict, List, Optional, Tuple

from llmorch.diff_reader import Hunk

INT_MAX = {"uint8_t": 255, "quint8": 255, "unsigned char": 255, "uchar": 255,
           "uint16_t": 65535, "quint16": 65535, "unsigned short": 65535, "ushort": 65535,
           "uint32_t": 4294967295, "quint32": 4294967295, "unsigned int": 4294967295,
           "uint": 4294967295, "uint64_t": 2 ** 64 - 1, "quint64": 2 ** 64 - 1,
           "int8_t": 127, "qint8": 127, "int16_t": 32767, "qint16": 32767,
           "int32_t": 2147483647, "qint32": 2147483647, "int": 2147483647}

_COMMENT = re.compile(r"/\*.*?\*/|//[^\n]*", re.S)
_DEFINE = re.compile(r"^\s*#\s*define\s+(\w+)\s+(.+?)\s*$")
_CONST = re.compile(r"^\s*(?:static\s+)?(?:constexpr|const)\s+[\w:\s]*?\b(\w+)\s*=\s*([^;{]+?)\s*;")
_ASSIGN = re.compile(r"\b(?P<x>[\w.\[\]>-]+?)\s*=\s*(?P<v>\w+)\s*;")
_X = r"(?P<x>[\w.\[\]>-]+?)"
_SCALE = r"(?P<scale>\*|\+|<<)\s*(?P<k>\w+)"
TERNARY = re.compile(_X + r"\s*=\s*\(?\s*(?P=x)\s*(?P<op><=|<)\s*(?P<cap>\w+)\s*\)?\s*\?\s*(?P=x)\s*" + _SCALE
                     + r"\s*:\s*(?P=cap)")
TERNARY_REV = re.compile(_X + r"\s*=\s*\(?\s*(?P=x)\s*(?P<op>>=|>)\s*(?P<cap>\w+)\s*\)?\s*\?\s*(?P=cap)\s*:\s*(?P=x)\s*"
                         + _SCALE)
IF_SCALE = re.compile(r"\bif\s*\(\s*" + _X + r"\s*(?P<op><=|<)\s*(?P<cap>\w+)\s*\)\s*\{?\s*(?P=x)\s*"
                      r"(?:(?P<aop>\*=|\+=|<<=)\s*(?P<k1>\w+)|=\s*(?P=x)\s*(?P<scale>\*|\+|<<)\s*(?P<k2>\w+))\s*;")
SINK = re.compile(r"\b(QByteArray::fromRawData|QByteArray|memcpy|memmove|std::copy_n)\s*\(")
FIELD = re.compile(r"(\w+)\s*(?:->|\.)\s*(\w+)")
_CAST = re.compile(r"\b\w+_cast\s*<[^<>]*>")
_MEMBER = re.compile(r"^\s*(?P<type>[A-Za-z_][\w\s:]*?)\s+\**(?P<name>\w+)\s*(?:\[(?P<size>\w+)\])?\s*$")
_TEMPLATE = re.compile(r"<[^<>()]*>(?=\s*\()")
MAX_TERMS = 8


def _value_text(text: str) -> str:
    """A constant's initializer without comments, integer suffixes, digit
    separators and static_cast wrappers."""
    text = _COMMENT.sub("", text).replace("'", "")
    text = re.sub(r"\bstatic_cast\s*<[^<>]*>", "", text)
    return re.sub(r"(?<=[0-9a-fA-F])[uUlL]+\b", "", text).strip()


def constant_table(hunk_list: List[Hunk], index: dict, base_text: Dict[str, str]) -> Dict[str, str]:
    """name -> initializer text, from the index, then the base files, then
    the diff's new side (the last one wins)."""
    table = {c["name"]: str(c["value"]) for c in index.get("constants", []) if c.get("name")}
    texts = list(base_text.values())
    texts.append("\n".join(t for h in hunk_list for tag, t in h.lines if tag in (" ", "+")))
    for text in texts:
        for line in text.split("\n"):
            m = _DEFINE.match(line) or _CONST.match(line)
            if m:
                table[m.group(1)] = m.group(2)
    return table


def evaluate(expr: str, table: Dict[str, str], depth: int = 0) -> Optional[int]:
    """The integer an initializer or a literal names, folding named
    constants from the table; None when it is anything else."""
    if depth > 6:
        return None
    try:
        tree = ast.parse(_value_text(expr).replace("/", "//"), mode="eval")
    except SyntaxError:
        return None
    return _fold(tree.body, table, depth)


def _fold(node, table: Dict[str, str], depth: int) -> Optional[int]:
    if isinstance(node, ast.Constant) and type(node.value) is int:
        return node.value
    if isinstance(node, ast.Name):
        return evaluate(table[node.id], table, depth + 1) if node.id in table else None
    if isinstance(node, ast.UnaryOp) and isinstance(node.op, ast.USub):
        inner = _fold(node.operand, table, depth)
        return None if inner is None else -inner
    if isinstance(node, ast.BinOp):
        left, right = _fold(node.left, table, depth), _fold(node.right, table, depth)
        ops = {ast.Add: lambda a, b: a + b, ast.Sub: lambda a, b: a - b, ast.Mult: lambda a, b: a * b,
               ast.LShift: lambda a, b: a << b if 0 <= b < 64 else None,
               ast.FloorDiv: lambda a, b: a // b if b else None}
        op = ops.get(type(node.op))
        return None if op is None or left is None or right is None else op(left, right)
    return None


def _step(value: int, scale: str, k: int) -> int:
    return value * k if scale == "*" else value + k if scale == "+" else value << k


def _grows(value: int, op: str, cap: int) -> bool:
    return {"<": value < cap, "<=": value <= cap, ">=": value < cap, ">": value <= cap}[op]


def _sequence(start: int, op: str, cap: int, scale: str, k: int) -> List[int]:
    """The values from start while the check passes, ending with the first
    that the check stops (at most 64 steps)."""
    seq = [start]
    while _grows(seq[-1], op, cap) and len(seq) < 64:
        nxt = _step(seq[-1], scale, k)
        if nxt <= seq[-1]:
            break
        seq.append(nxt)
    return seq


def _terms(seq: List[int]) -> str:
    shown = [str(v) for v in seq]
    return ", ".join(shown if len(shown) <= MAX_TERMS else shown[:3] + ["..."] + shown[-2:])


def _starts(text: str, x: str, cap: int, table: Dict[str, str]) -> List[int]:
    """Positive values below the cap that the diff assigns to x."""
    found = []
    for m in _ASSIGN.finditer(text):
        value = evaluate(m.group("v"), table) if m.group("x") == x else None
        if value and 0 < value < cap:
            found.append(value)
    return found


def _clamped_later(text: str, x: str, cap: str) -> bool:
    """Whether the changed lines clamp x to the cap in another statement."""
    x_, cap_ = re.escape(x), re.escape(cap)
    return bool(re.search(r"\b(?:std::)?(?:min|qMin)\s*\([^;]*" + cap_, text)
                or re.search(x_ + r"\s*(?:>=|>)\s*" + cap_ + r"\s*\)\s*\{?\s*" + x_ + r"\s*=\s*" + cap_, text))


def _scale_matches(text: str):
    """(match, x, op, cap, scale, k) for each check-then-scale statement."""
    for rx in (TERNARY, TERNARY_REV, IF_SCALE):
        for m in rx.finditer(text):
            g = m.groupdict()
            scale = g.get("scale") or {"*=": "*", "+=": "+", "<<=": "<<"}.get(g.get("aop"))
            yield m, g["x"], g["op"], g["cap"], scale, g.get("k") or g.get("k1") or g.get("k2")


def scale_facts(path: str, hunk_list: List[Hunk], table: Dict[str, str]) -> List[str]:
    """One line per cap checked before the value scales: the sequence from
    the diff's start value and the first value above the cap."""
    added = " ".join(t.strip() for h in hunk_list for tag, t in h.lines if tag == "+")
    context = " ".join(t.strip() for h in hunk_list for tag, t in h.lines if tag != "-")
    out = []
    for m, x, op, cap, scale, k_text in _scale_matches(added):
        cap_v, k = evaluate(cap, table), evaluate(k_text or "", table)
        if cap_v is None or k is None or k < 1 and scale != "+" or _clamped_later(added.replace(m.group(0), ""), x, cap):
            continue
        head = f"[{path}] cap check before scaling: {x} {op} {cap} then {x} {scale} {k_text}"
        starts = _starts(context, x, cap_v, table)
        if not starts:
            top = _step(cap_v - 1, scale, k)
            if top > cap_v:
                out.append(f"{head}; any {x} below {cap} ({cap_v}) can reach {top} > {cap_v}")
            continue
        seq = _sequence(min(starts), op, cap_v, scale, k)
        if seq[-1] > cap_v:
            out.append(f"{head}; from {seq[0]}: {_terms(seq)}; {seq[-1]} > {cap} ({cap_v})")
    return out


def _split_args(text: str) -> Optional[List[str]]:
    """The top-level arguments of a call whose '(' was just consumed, or
    None when the call does not close."""
    depth, args, cur = 1, [], []
    for ch in text:
        if ch in "([{":
            depth += 1
        elif ch in ")]}":
            depth -= 1
            if depth == 0:
                args.append("".join(cur).strip())
                return args
        if ch == "," and depth == 1:
            args.append("".join(cur).strip())
            cur = []
        else:
            cur.append(ch)
    return None


def _sinks(text: str):
    """(name, source args, length arg) for each copy or construct call."""
    for m in SINK.finditer(text):
        args = _split_args(text[m.end():])
        name = m.group(1)
        if args is None:
            continue
        if name.startswith(("QByteArray")) and len(args) == 2:
            yield name, [args[0]], args[1]
        elif name in ("memcpy", "memmove") and len(args) == 3:
            yield name, args[:2], args[2]
        elif name == "std::copy_n" and len(args) == 3:
            yield name, [args[0], args[2]], args[1]


def struct_members(index: dict) -> Dict[str, Dict[str, Tuple[str, Optional[str]]]]:
    """type name -> member name -> (type text, array size text or None),
    from the index's declarations."""
    out: Dict[str, Dict[str, Tuple[str, Optional[str]]]] = {}
    for t in index.get("types", []):
        decl = _COMMENT.sub(" ", t.get("decl") or "")
        body = decl[decl.find("{") + 1:decl.rfind("}")] if "{" in decl else ""
        members = {}
        for part in body.split(";"):
            m = _MEMBER.match(" ".join(part.split()))
            if m:
                members[m.group("name")] = (" ".join(m.group("type").split()), m.group("size"))
        if members:
            out[t["name"]] = members
    return out


def _unbounded(lines: List[str], field: str, sink_name: str) -> bool:
    """Whether no changed line of the function compares or clamps the field."""
    f = re.escape(field)
    cmp_ = re.compile(r"\b" + f + r"\b\s*(?:<=|>=|<|>)|(?:<=|>=|<|>)\s*[\w.>\-\[\]()]*\b" + f + r"\b"
                      r"|\b(?:std::)?(?:min|max)\s*\([^;]*\b" + f + r"\b|\b(?:qMin|qMax|qBound|clamp)\s*\([^;]*\b" + f + r"\b")
    plain = [_TEMPLATE.sub("", _CAST.sub("", ln)).replace("->", ".") for ln in lines if sink_name not in ln]
    return not any(cmp_.search(ln) for ln in plain)


def _is_header(text: str) -> bool:
    return (text[:1] not in ("", " ", "	", "}", "#", "/", "*") and "(" in text
            and not text.rstrip().endswith(";"))


def function_lines(rows: List[Tuple[str, str]], at: int) -> List[str]:
    """The new-side lines of the function around rows[at], cut at the
    column-0 header above and the column-0 '}' below."""
    top = at
    while top > 0 and not _is_header(rows[top][1]):
        top -= 1
    bottom = at
    while bottom < len(rows) - 1 and not rows[bottom][1].startswith("}"):
        bottom += 1
    return [text for _, text in rows[top:bottom + 1]]


def length_facts(path: str, hunk: Hunk, members: Dict[str, Dict[str, Tuple[str, Optional[str]]]],
                 table: Dict[str, str]) -> List[str]:
    """One line per length field used as a copy length into a fixed array
    of a smaller size, with no compare or min on it in the function."""
    rows = [(tag, text) for tag, text in hunk.lines if tag in (" ", "+")]
    out = []
    joined = " ".join(t.strip() for tag, t in rows if tag == "+")
    for name, sources, length in _sinks(joined):
        fields = FIELD.findall(_CAST.sub("", length))
        for obj, field in fields:
            for arr in (f for src in sources for o, f in FIELD.findall(_CAST.sub("", src)) if o == obj):
                for _tname, mem in members.items():
                    if field in mem and arr in mem and mem[arr][1] and mem[field][0] in INT_MAX:
                        size, top = evaluate(mem[arr][1], table), INT_MAX[mem[field][0]]
                        at = next((i for i, (tag, t) in enumerate(rows) if tag == "+" and name in t), 0)
                        if size is not None and top > size and _unbounded(function_lines(rows, at), field, name):
                            out.append(f"[{path}] unchecked length: {obj}->{field} ({mem[field][0]}, up to {top}) "
                                       f"is the length of {obj}->{arr} ({arr}[{size}]) in {name}; "
                                       f"no compare or min on {field} in the function's changed lines")
    return out


def facts(path: str, hunk_list: List[Hunk], index: dict, base_text: str) -> List[str]:
    """The arithmetic and bounds facts for one file's hunks."""
    table = constant_table(hunk_list, index, {path: base_text} if base_text else {})
    out = scale_facts(path, hunk_list, table)
    members = struct_members(index)
    for hunk in hunk_list:
        out.extend(length_facts(path, hunk, members, table))
    return out
