"""The repo index's Python harvest (ADR-0016): classes, type aliases and module constants from the standard library's ast; no other parser."""

import ast
import re
from typing import Dict, List, Optional, Tuple

CONSTANT_NAME = re.compile(r"[A-Z][A-Z0-9_]*\Z")
VALUE_LIMIT = 80
ENUM_BASES = {"Enum", "IntEnum", "StrEnum", "Flag", "IntFlag"}


def _parse(text: str) -> Optional[ast.Module]:
    try:
        return ast.parse(text)
    except (SyntaxError, ValueError):
        return None


def module_purpose(text: str) -> Optional[str]:
    """The --no-llm purpose: the module docstring's first paragraph, or None."""
    tree = _parse(text)
    first = _first_line(tree) if tree else None
    return first[:200] if first else None


def _first_line(node) -> Optional[str]:
    """The docstring's first paragraph on one line, or None."""
    doc = (ast.get_docstring(node) or "").strip()
    return " ".join(doc.split("\n\n", 1)[0].split()) or None


def _literal(text: str, node: ast.AST) -> Optional[str]:
    """The value as written, when it is a literal on one line of at most VALUE_LIMIT chars."""
    try:
        ast.literal_eval(node)
    except (ValueError, TypeError, SyntaxError, MemoryError, RecursionError):
        return None
    written = ast.get_source_segment(text, node)
    if not written or "\n" in written or len(written) > VALUE_LIMIT:
        return None
    return written


def _target(stmt: ast.stmt) -> Tuple[Optional[str], Optional[ast.AST]]:
    """(name, value) of an assignment to one plain name, else (None, None)."""
    if isinstance(stmt, ast.Assign) and len(stmt.targets) == 1:
        target = stmt.targets[0]
        return (target.id, stmt.value) if isinstance(target, ast.Name) else (None, None)
    if isinstance(stmt, ast.AnnAssign) and isinstance(stmt.target, ast.Name):
        return stmt.target.id, stmt.value
    return None, None


def _signature(fn) -> str:
    ret = f" -> {ast.unparse(fn.returns)}" if fn.returns else ""
    return f"def {fn.name}({ast.unparse(fn.args)}){ret}"


def _is_enum(cls: ast.ClassDef) -> bool:
    names = {b.id if isinstance(b, ast.Name) else getattr(b, "attr", "") for b in cls.bases}
    return bool(names & ENUM_BASES)


def _class_entry(text: str, cls: ast.ClassDef) -> Dict:
    """One class: kind class or enum, members, values for an enum, a compact
    declaration of its fields and public methods, and its docstring's first line."""
    enum = _is_enum(cls)
    parts, members, values = [], [], {}
    for stmt in cls.body:
        name, value = _target(stmt)
        if isinstance(stmt, (ast.FunctionDef, ast.AsyncFunctionDef)):
            if stmt.name == "__init__" or not stmt.name.startswith("_"):
                parts.append(_signature(stmt))
        elif name and isinstance(stmt, ast.AnnAssign):
            members.append(name)
            parts.append(f"{name}: {ast.unparse(stmt.annotation)}")
        elif name and enum:
            written = _literal(text, value)
            members.append(name)
            values[name] = written
            parts.append(f"{name} = {written}" if written else name)
    bases = ", ".join(ast.unparse(b) for b in cls.bases + cls.keywords)
    head = f"class {cls.name}({bases})" if bases else f"class {cls.name}"
    entry = {"name": cls.name, "kind": "enum" if enum else "class", "members": members}
    if enum:
        entry["values"] = values
    entry["decl"] = (f"{head}: " + "; ".join(parts) if parts else head)[:2000]
    entry["doc"] = _first_line(cls)
    return entry


def _alias_entry(text: str, stmt: ast.stmt) -> Optional[Dict]:
    """A 'type X = ...' statement or an 'X: TypeAlias = ...' assignment."""
    if isinstance(stmt, getattr(ast, "TypeAlias", ())):
        name = stmt.name.id
    elif (isinstance(stmt, ast.AnnAssign) and isinstance(stmt.target, ast.Name)
          and stmt.value is not None
          and ast.unparse(stmt.annotation).split(".")[-1] == "TypeAlias"):
        name = stmt.target.id
    else:
        return None
    decl = " ".join((ast.get_source_segment(text, stmt) or "").split())
    return {"name": name, "kind": "alias", "members": [], "decl": decl[:2000], "doc": None}


def _constant(text: str, stmt: ast.stmt, file_path: str) -> Optional[Dict]:
    name, value = _target(stmt)
    if not name or value is None or not CONSTANT_NAME.match(name):
        return None
    written = _literal(text, value)
    return {"name": name, "value": written, "kind": "const", "file": file_path} if written else None


def harvest(text: str, file_path: str) -> Optional[Tuple[List[Dict], List[Dict], List[Dict]]]:
    """(types, constants, call sites) of a module's top level, or None when it
    does not parse. Types are classes, enums and type aliases; constants are
    upper-case names bound to a literal; Python has no call sites to harvest."""
    tree = _parse(text)
    if tree is None:
        return None
    types, constants = [], []
    for stmt in tree.body:
        if isinstance(stmt, ast.ClassDef):
            types.append(_class_entry(text, stmt))
            continue
        alias = _alias_entry(text, stmt)
        if alias:
            types.append(alias)
            continue
        constant = _constant(text, stmt, file_path)
        if constant:
            constants.append(constant)
    return types, constants, []
