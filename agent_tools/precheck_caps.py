"""The size caps a pushed range must keep: a file under 1,000 lines, a function under 80, a doc page under its path's cap from the project's docs-size script; only a file or function the range adds or grows is judged."""

import ast
import re
from pathlib import Path
from typing import Callable, Dict, List, Optional, Tuple

FILE_CAP = 1000
FUNCTION_CAP = 80
SETTINGS = ("fail", "warn")
PYTHON_EXT = (".py",)
CPP_EXT = (".c", ".cc", ".cpp", ".cxx", ".h", ".hh", ".hpp", ".hxx", ".inl")
SKIPPED = ("third_party/",)
FIX = "split by purpose in a moves-only commit"
SHOWN = 12
BLOCK_WORDS = {"namespace", "class", "struct", "union", "enum", "if", "for", "while", "switch", "else", "do", "try",
               "catch", "extern"}
WORD = re.compile(r"[A-Za-z_]\w*")
NAME = re.compile(r"([~\w:]+)\s*\(")
Show = Callable[[str, str], Optional[str]]


def problem(value) -> str:
    return "" if value in SETTINGS else f"caps is one of {', '.join(SETTINGS)}"


def python_functions(text: str) -> Dict[str, int]:
    try:
        tree = ast.parse(text)
    except (SyntaxError, ValueError):
        return {}
    sizes: Dict[str, int] = {}
    for node in ast.walk(tree):
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            top = min([node.lineno] + [d.lineno for d in node.decorator_list])
            sizes[f"{node.name}@{node.lineno}"] = node.end_lineno - top + 1
    return sizes


def _clean(text: str) -> str:
    text = re.sub(r"/\*.*?\*/", lambda m: "\n" * m.group(0).count("\n"), text, flags=re.S)
    text = re.sub(r'R"\((.*?)\)"', lambda m: '""' + "\n" * m.group(1).count("\n"), text, flags=re.S)
    text = re.sub(r'"(?:\\.|[^"\\\n])*"', '""', text)
    text = re.sub(r"'(?:\\.|[^'\\\n])*'", "''", text)
    return re.sub(r"//[^\n]*", "", text)


def _function_name(pending: str) -> str:
    words = WORD.findall(pending.split("(")[0]) if "(" in pending else []
    if not words or pending.lstrip().startswith("#") or ")" not in pending or words[0] in BLOCK_WORDS:
        return ""
    found = NAME.findall(pending)
    return found[0] if found else ""


def cpp_functions(text: str) -> Dict[str, int]:
    sizes: Dict[str, int] = {}
    pending, start, line, depth = "", 0, 1, 0
    body: Optional[Tuple[str, int]] = None
    for ch in _clean(text):
        if ch == "\n":
            line += 1
        if body:
            depth += (ch == "{") - (ch == "}")
            if depth == 0:
                sizes[f"{body[0]}@{body[1]}"] = line - body[1] + 1
                body = None
            continue
        if ch == "{":
            name = _function_name(pending)
            if name:
                body, depth = (name, start or line), 1
            pending, start = "", 0
        elif ch in "};":
            pending, start = "", 0
        else:
            if not pending.strip() and not ch.isspace():
                start = line
            pending += ch
    return sizes


def _grown(now: Dict[str, int], before: Dict[str, int]) -> List[Tuple[str, int, int]]:
    old: Dict[str, int] = {}
    for key, size in before.items():
        name = key.split("@")[0]
        old[name] = max(old.get(name, 0), size)
    return [(key.split("@")[0], size, old.get(key.split("@")[0], 0)) for key, size in now.items()
            if size > FUNCTION_CAP and size > old.get(key.split("@")[0], 0)]


def _functions(path: str, text: str) -> Dict[str, int]:
    if path.endswith(PYTHON_EXT):
        return python_functions(text)
    return cpp_functions(text) if path.endswith(CPP_EXT) else {}


def _rule(repo: str, files: List[str]):
    from agent_tools import open_claims
    if not (Path(repo) / open_claims.DOCS_SIZE).is_file():
        return None
    try:
        return open_claims.cap_rule(repo, tuple(files))
    except open_claims.ClaimsError:
        return None


def _file_cap(path: str, rule) -> Tuple[int, str]:
    if path.endswith(".md"):
        return (rule.limit(path), "doc page") if rule and rule.counted(path) else (0, "")
    return (FILE_CAP, "file") if path.endswith(PYTHON_EXT + CPP_EXT) else (0, "")


def violations(repo: str, files: List[str], base: str, head: str, show: Show) -> List[str]:
    """One line per file, doc page or function the range adds or grows past a cap, each naming the cap and the fix."""
    rule = _rule(repo, files)
    found = []
    for path in sorted(files):
        now = None if path.startswith(SKIPPED) else show(head, path)
        if now is None:
            continue
        before = show(base, path) or ""
        cap, kind = _file_cap(path, rule)
        if cap and now.count("\n") > cap and now.count("\n") > before.count("\n"):
            found.append(f"{path}: {now.count(chr(10))} lines, over the {kind} cap of {cap} and grown from "
                         f"{before.count(chr(10))}: {FIX}")
        for name, size, old in _grown(_functions(path, now), _functions(path, before)):
            grown = f" and grown from {old}" if old else ""
            found.append(f"{path}: {name} is {size} lines, over the function cap of {FUNCTION_CAP}{grown}: {FIX}")
    return found


def check(repo: str, files: List[str], base: str, head: str, show: Show, setting: str, make: Callable) -> Optional[object]:
    """A failure (a warning when the project sets caps to warn) naming each file, doc page or function the range
    pushes past a cap; None when none."""
    found = violations(repo, files, base, head, show)
    if not found:
        return None
    detail = found[:SHOWN] + ([f"... {len(found) - SHOWN} more"] if len(found) > SHOWN else [])
    return make("size-caps", "warn" if setting == "warn" else "fail", detail)
