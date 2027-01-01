"""The names a mechanical edit of one Python line makes it read that the scope it lands in does not bind."""

import ast
import builtins
from typing import List, Optional, Set

SCOPES = (ast.FunctionDef, ast.AsyncFunctionDef, ast.Lambda, ast.ClassDef)
FUNCTIONS = (ast.FunctionDef, ast.AsyncFunctionDef, ast.Lambda)
ANY = "*"


def _statement(tree: ast.AST, line: int) -> Optional[ast.AST]:
    """The innermost statement that spans the line."""
    found = None
    for node in ast.walk(tree):
        if isinstance(node, ast.stmt) and node.lineno <= line <= (node.end_lineno or node.lineno):
            if found is None or node.lineno >= found.lineno and (node.end_lineno or 0) <= (found.end_lineno or 0):
                found = node
    return found


def _reads(node: Optional[ast.AST]) -> Set[str]:
    return set() if node is None else {n.id for n in ast.walk(node) if isinstance(n, ast.Name) and isinstance(n.ctx, ast.Load)}


def _chain(tree: ast.AST, line: int) -> List[ast.AST]:
    """The module, then each function, lambda or class that holds the line, outermost first."""
    chain, node = [tree], tree
    while True:
        inner = next((c for c in ast.walk(node) if c is not node and isinstance(c, SCOPES)
                      and c.lineno <= line <= (c.end_lineno or c.lineno) and _directly_in(node, c)), None)
        if inner is None:
            return chain
        chain.append(inner)
        node = inner


def _directly_in(scope: ast.AST, node: ast.AST) -> bool:
    """Whether node sits in scope with no other function, lambda or class between them."""
    stack = list(ast.iter_child_nodes(scope))
    while stack:
        child = stack.pop()
        if child is node:
            return True
        if not isinstance(child, SCOPES):
            stack.extend(ast.iter_child_nodes(child))
    return False


def _bound(scope: ast.AST) -> Set[str]:
    """The names a scope binds: its parameters, its assignment, loop, with, except and match targets, its imports (ANY for a
    star import) and the functions and classes it defines; a nested scope's own body is not read."""
    names: Set[str] = set()
    if isinstance(scope, FUNCTIONS):
        args = scope.args
        names.update(a.arg for a in args.posonlyargs + args.args + args.kwonlyargs + [args.vararg, args.kwarg] if a)
    stack = list(ast.iter_child_nodes(scope)) if not isinstance(scope, ast.Lambda) else [scope.body]
    while stack:
        node = stack.pop()
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            names.add(node.name)
            continue
        if isinstance(node, ast.Lambda) or isinstance(node, ast.arguments):
            continue
        if isinstance(node, ast.Name) and isinstance(node.ctx, (ast.Store, ast.Del)):
            names.add(node.id)
        elif isinstance(node, (ast.Import, ast.ImportFrom)):
            names.update(ANY if a.name == "*" else (a.asname or a.name).split(".")[0] for a in node.names)
        elif isinstance(node, ast.ExceptHandler) and node.name:
            names.add(node.name)
        elif isinstance(node, (ast.Global, ast.Nonlocal)):
            names.update(node.names)
        elif isinstance(node, (ast.MatchAs, ast.MatchStar)) and node.name:
            names.add(node.name)
        elif isinstance(node, ast.MatchMapping) and node.rest:
            names.add(node.rest)
        stack.extend(ast.iter_child_nodes(node))
    return names


def unbound(before: str, after: str, line: int) -> Optional[List[str]]:
    """The names the statement at the line reads in after and not in before that its scope does not bind (the function and
    those around it, the module and the builtins; a class body only when the line is in it), sorted. None when after does
    not parse though before does."""
    try:
        new = ast.parse(after)
    except (SyntaxError, ValueError):
        try:
            ast.parse(before)
        except (SyntaxError, ValueError):
            return []
        return None
    try:
        old_reads = _reads(_statement(ast.parse(before), line))
    except (SyntaxError, ValueError):
        old_reads = set()
    added = _reads(_statement(new, line)) - old_reads
    if not added:
        return []
    chain = _chain(new, line)
    seen = set(dir(builtins)) | {"__file__", "__name__", "__doc__", "__spec__", "__loader__", "__package__"}
    for at, scope in enumerate(chain):
        if not isinstance(scope, ast.ClassDef) or at == len(chain) - 1:
            seen |= _bound(scope)
    return [] if ANY in seen else sorted(added - seen)
