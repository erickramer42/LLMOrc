"""Python's generated-text patterns: the ones that read the syntax tree."""

import ast
import io
import tokenize
import warnings
from typing import List, Optional, Tuple

from agent_tools.unslop_common import (
    DEBUG,
    DEBUG_TEXT,
    FORWARDING,
    REPORT_CALLS,
    REPORTS,
    SWALLOWED,
    Found,
    comment_hits,
    source_line,
)

DEBUGGERS = {"pdb", "ipdb", "pudb"}


def comments(text: str) -> List[Tuple[int, str, bool]]:
    """(line, text, on a line of its own) of each comment token."""
    out = []
    try:
        for tok in tokenize.generate_tokens(io.StringIO(text).readline):
            if tok.type == tokenize.COMMENT:
                out.append((tok.start[0], tok.string[1:].strip(), tok.line.lstrip().startswith("#")))
    except (tokenize.TokenError, IndentationError, SyntaxError):
        return out
    return out


def _dotted(node: ast.AST) -> Optional[str]:
    parts = []
    while isinstance(node, ast.Attribute):
        parts.append(node.attr)
        node = node.value
    if not isinstance(node, ast.Name):
        return None
    return ".".join([node.id] + parts[::-1])


def _catch_all(handler: ast.ExceptHandler) -> bool:
    kinds = handler.type.elts if isinstance(handler.type, ast.Tuple) else [handler.type]
    return any(k is None or (isinstance(k, ast.Name) and k.id in ("Exception", "BaseException")) for k in kinds)


def _reports(handler: ast.ExceptHandler) -> bool:
    for node in (n for stmt in handler.body for n in ast.walk(stmt)):
        if isinstance(node, ast.Raise):
            return True
        if isinstance(node, ast.Name) and handler.name and node.id == handler.name:
            return True
        if isinstance(node, ast.Call):
            name = _dotted(node.func) or ""
            if name.split(".")[-1] in REPORT_CALLS or name.split(".")[0] in REPORTS:
                return True
    return False


def _debug_print(call: ast.Call) -> bool:
    if not call.args:
        return False
    first = call.args[0]
    if isinstance(first, ast.Constant) and isinstance(first.value, str):
        return bool(DEBUG_TEXT.match(first.value))
    if isinstance(first, ast.JoinedStr):
        parts = first.values
        if parts and isinstance(parts[0], ast.Constant) and DEBUG_TEXT.match(str(parts[0].value)):
            return True
        return any(isinstance(a, ast.Constant) and isinstance(b, ast.FormattedValue) and _self_documenting(a, b)
                   for a, b in zip(parts, parts[1:]))
    return False


def _self_documenting(text: ast.Constant, field: ast.FormattedValue) -> bool:
    if field.conversion == -1 and field.format_spec is None:
        return False
    label = "".join(str(text.value).split())
    return label.endswith(ast.unparse(field.value).replace(" ", "") + "=")


def _forwards(fn: ast.AST) -> bool:
    if not isinstance(fn, (ast.FunctionDef, ast.AsyncFunctionDef)) or fn.decorator_list:
        return False
    if fn.name.startswith("__"):
        return False
    body = fn.body[1:] if (isinstance(fn.body[0], ast.Expr) and isinstance(fn.body[0].value, ast.Constant)
                           and isinstance(fn.body[0].value.value, str)) else fn.body
    if len(body) != 1 or not isinstance(body[0], (ast.Return, ast.Expr)):
        return False
    call = body[0].value
    if not isinstance(call, ast.Call) or _dotted(call.func) is None:
        return False
    spec = fn.args
    names = [a.arg for a in spec.posonlyargs + spec.args]
    if names and names[0] in ("self", "cls"):
        names = names[1:]
    if not (names or spec.vararg or spec.kwonlyargs or spec.kwarg):
        return False
    plain = [a for a in call.args if not isinstance(a, ast.Starred)]
    stars = [a.value for a in call.args if isinstance(a, ast.Starred)]
    if call.args != plain + [a for a in call.args if isinstance(a, ast.Starred)]:
        return False
    if [getattr(a, "id", None) for a in plain] != names:
        return False
    if [getattr(a, "id", None) for a in stars] != ([spec.vararg.arg] if spec.vararg else []):
        return False
    keys = {k.arg: (k.value.id if isinstance(k.value, ast.Name) else None) for k in call.keywords}
    want_keys = {a.arg: a.arg for a in spec.kwonlyargs}
    if spec.kwarg:
        want_keys[None] = spec.kwarg.arg
    return keys == want_keys and len(call.keywords) == len(want_keys)


def scan(text: str) -> List[Found]:
    out = comment_hits(text, comments(text))
    try:
        with warnings.catch_warnings():
            warnings.simplefilter("ignore")
            tree = ast.parse(text)
    except (SyntaxError, ValueError):
        return out
    for node in ast.walk(tree):
        end = getattr(node, "end_lineno", None) or getattr(node, "lineno", 0)
        if isinstance(node, ast.ExceptHandler) and _catch_all(node) and not _reports(node):
            out.append(Found(node.lineno, end, SWALLOWED, source_line(text, node.lineno)))
        elif isinstance(node, ast.Call):
            name = _dotted(node.func) or ""
            if (name == "print" and _debug_print(node)) or name == "breakpoint" \
                    or (name.split(".")[0] in DEBUGGERS and name.endswith("set_trace")):
                out.append(Found(node.lineno, end, DEBUG, source_line(text, node.lineno)))
        elif _forwards(node):
            out.append(Found(node.lineno, node.lineno, FORWARDING, source_line(text, node.lineno)))
    return out
