"""The test files that import a changed Python module under any alias, or name it in a string such as a mock.patch target."""

import ast
from pathlib import Path
from typing import Iterable, List, Set, Tuple

CAP = 40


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


def _uses(tree: ast.AST, module: str) -> bool:
    bound: Set[str] = set()
    named: Set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            bound.update(a.asname or a.name for a in node.names if a.name == module)
        elif isinstance(node, ast.ImportFrom) and node.module and not node.level:
            bound.update(a.asname or a.name for a in node.names if f"{node.module}.{a.name}" == module)
            if node.module == module:
                named.update(a.asname or a.name for a in node.names if a.name != "*")
    for node in ast.walk(tree):
        if isinstance(node, ast.Name) and isinstance(node.ctx, ast.Load) and node.id in named:
            return True
        if isinstance(node, ast.Constant) and isinstance(node.value, str) and node.value.strip().startswith(module + "."):
            return True
        if isinstance(node, ast.Attribute) and ast.unparse(node.value) in bound:
            return True
    return False


def importing_capped(tree: str, changed: Iterable[str], dirs: Iterable[str], cap: int = CAP) -> Tuple[List[str], int]:
    """The importing files and how many were skipped: past cap, only files that use the module (a patch target, an attribute of its import or a name taken from it) stay."""
    modules = [module_name(p) for p in changed if p.endswith(".py")]
    if not modules:
        return [], 0
    found = []
    for folder in dirs:
        for path in sorted((Path(tree) / folder).glob("test_*.py")):
            try:
                parsed = ast.parse(path.read_text(encoding="utf-8"))
            except (SyntaxError, ValueError, OSError):
                continue
            names = _names(parsed)
            hit = [m for m in modules if _hits(names, m)]
            if hit:
                found.append((f"{folder}/{path.name}", any(_uses(parsed, m) for m in hit)))
    if len(found) <= cap:
        return [p for p, _ in found], 0
    kept = [p for p, used in found if used]
    return kept, len(found) - len(kept)


def importing(tree: str, changed: Iterable[str], dirs: Iterable[str]) -> List[str]:
    """Paths under dirs, relative to tree, of the test files that name a changed module."""
    return importing_capped(tree, changed, dirs, cap=10**9)[0]
