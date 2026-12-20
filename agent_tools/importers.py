"""The test files that import a changed Python module under any alias, or name it in a string such as a mock.patch target."""

import ast
from pathlib import Path
from typing import Iterable, List, Set


def module_name(path: str) -> str:
    parts = path[:-3].split("/")
    if parts[-1] == "__init__" and len(parts) > 1:
        parts.pop()
    return ".".join(parts)


def _names(tree: ast.AST) -> Set[str]:
    found: Set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            found.update(a.name for a in node.names)
        elif isinstance(node, ast.ImportFrom) and node.module and not node.level:
            found.add(node.module)
            found.update(f"{node.module}.{a.name}" for a in node.names)
        elif isinstance(node, ast.Constant) and isinstance(node.value, str):
            found.add(node.value.strip())
    return found


def _hits(names: Set[str], module: str) -> bool:
    return any(n == module or n.startswith(module + ".") for n in names)


def importing(tree: str, changed: Iterable[str], dirs: Iterable[str]) -> List[str]:
    """Paths under dirs, relative to tree, of the test files that name a changed module."""
    modules = [module_name(p) for p in changed if p.endswith(".py")]
    if not modules:
        return []
    out = []
    for folder in dirs:
        for path in sorted((Path(tree) / folder).glob("test_*.py")):
            try:
                names = _names(ast.parse(path.read_text(encoding="utf-8")))
            except (SyntaxError, ValueError, OSError):
                continue
            if any(_hits(names, m) for m in modules):
                out.append(f"{folder}/{path.name}")
    return out
