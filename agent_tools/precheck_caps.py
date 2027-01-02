"""The size caps a pushed range must keep: a file under 1,000 lines, a function under 80, a doc page under its path's cap from the project's docs-size script; only a file or function the range adds or grows is judged, and the project's own file-length script and function baseline exempt what they exempt."""

import ast
import json
import re
import subprocess
import sys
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
CHILD_SECONDS = 30
KEYS = ("caps", "caps_files", "caps_functions")
BLOCK_WORDS = {"namespace", "class", "struct", "union", "enum", "if", "for", "while", "switch", "else", "do", "try",
               "catch", "extern"}
WORD = re.compile(r"[A-Za-z_]\w*")
NAME = re.compile(r"([~\w:]+)\s*\(")
FILES_CHILD = (
    "import importlib.util, json, sys\n"
    "spec = importlib.util.spec_from_file_location('caps_files', sys.argv[1])\n"
    "module = importlib.util.module_from_spec(spec)\n"
    "spec.loader.exec_module(module)\n"
    "test = getattr(module, 'exempt', lambda path: False)\n"
    "print(json.dumps({'limit': int(getattr(module, 'LIMIT', 0)), 'baseline': str(getattr(module, 'BASELINE', '')),\n"
    "                  'exempt': [p for p in sys.argv[2:] if test(p)]}))\n"
)
Show = Callable[[str, str], Optional[str]]


def problem(section: dict) -> str:
    if section.get("caps", "fail") not in SETTINGS:
        return f"caps is one of {', '.join(SETTINGS)}"
    for key in KEYS[1:]:
        value = section.get(key, "")
        if value and (value.startswith(("/", "\\")) or ":" in value or ".." in value.replace("\\", "/").split("/")):
            return f"{key} is a path inside the checkout, with no .. and no drive"
    return ""


def options(section: dict) -> dict:
    return {"mode": section.get("caps", "fail"), "files": section.get("caps_files", ""),
            "functions": section.get("caps_functions", ""), "off": tuple(section.get("checks_off", ())),
            "false_docs": section.get("false_docs")}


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


def _scope(repo: str, enabled: bool) -> Tuple[str, ...]:
    """The top folders the project's clang-tidy judges for function size, from its scripts/tidy.sh; empty when the
    project has no baseline or no readable filter, which leaves every folder judged."""
    from agent_tools import precheck
    if not enabled:
        return ()
    try:
        return precheck.tidy_dirs((Path(repo) / precheck.TIDY_SCRIPT).read_text(encoding="utf-8"))
    except (OSError, precheck.PrecheckError):
        return ()


def _functions(path: str, text: str, scope: Tuple[str, ...] = ()) -> Dict[str, int]:
    if scope and (path.split("/")[0] not in scope or not path.endswith(CPP_EXT)):
        return {}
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


def _baseline(repo: str, rel: str) -> Dict[str, List[Tuple[str, int]]]:
    """A project's baseline file: one `<path> TAB <lines>` or `<path> TAB <function> TAB <lines> ...` row each."""
    rows: Dict[str, List[Tuple[str, int]]] = {}
    try:
        text = (Path(repo) / rel).read_text(encoding="utf-8")
    except OSError:
        return rows
    for line in text.splitlines():
        parts = line.rstrip("\r").split("\t")
        if not line.strip() or line.startswith("#") or len(parts) < 2:
            continue
        fields = [p for p in parts[1:] if p.isdigit()]
        function = parts[1] if not parts[1].isdigit() else ""
        if fields:
            rows.setdefault(parts[0], []).append((function, int(fields[0])))
    return rows


class FileRule:
    """The project's own file-length script, read in an isolated child: its LIMIT, the files it exempts and its baseline."""

    def __init__(self, repo: str, script: str, files: List[str]):
        self.limit, self.exempt, self.baseline = FILE_CAP, set(), {}
        if not script:
            return
        argv = [sys.executable, "-I", "-c", FILES_CHILD, str(Path(repo) / script), *files]
        try:
            done = subprocess.run(argv, cwd=repo, capture_output=True, text=True, check=False, timeout=CHILD_SECONDS)
            found = json.loads(done.stdout.strip().splitlines()[-1]) if done.returncode == 0 else {}
        except (OSError, subprocess.SubprocessError, ValueError, IndexError):
            found = {}
        self.limit = found.get("limit") or FILE_CAP
        self.exempt = set(found.get("exempt", ()))
        self.baseline = {p: rows[0][1] for p, rows in _baseline(repo, found.get("baseline", "")).items()}


def _file_cap(path: str, rule, files: FileRule) -> Tuple[int, str]:
    if path.endswith(".md"):
        return (rule.limit(path), "doc page") if rule and rule.counted(path) else (0, "")
    if path in files.exempt:
        return 0, ""
    return (files.limit, "file") if path.endswith(PYTHON_EXT + CPP_EXT) else (0, "")


def _length(text: str) -> int:
    return text.count("\n") + (1 if text and not text.endswith("\n") else 0)


def violations(repo: str, files: List[str], base: str, head: str, show: Show, opts: Optional[dict] = None) -> List[str]:
    """One line per file, doc page or function the range adds or grows past a cap, each naming the cap and the fix."""
    opts = opts or {}
    rule = _rule(repo, files)
    sources = FileRule(repo, opts.get("files", ""), files)
    scope = _scope(repo, bool(opts.get("functions")))
    listed = _baseline(repo, opts.get("functions", "")) if opts.get("functions") else {}
    found = []
    for path in sorted(files):
        now = None if path.startswith(SKIPPED) else show(head, path)
        if now is None:
            continue
        before = show(base, path) or ""
        cap, kind = _file_cap(path, rule, sources)
        allowed = max(sources.baseline.get(path, 0), 0)
        if cap and _length(now) > max(cap, allowed) and _length(now) > _length(before):
            found.append(f"{path}: {_length(now)} lines, over the {kind} cap of {max(cap, allowed)} and grown from "
                         f"{_length(before)}: {FIX}")
        for name, size, old in _grown(_functions(path, now, scope), _functions(path, before, scope)):
            room = max([n for fn, n in listed.get(path, []) if fn.split("::")[-1] == name.split("::")[-1]] or [0])
            if size > room:
                grown = f" and grown from {old}" if old else ""
                found.append(f"{path}: {name} is {size} lines, over the function cap of {FUNCTION_CAP}{grown}: {FIX}")
    return found


def check(repo: str, files: List[str], base: str, head: str, show: Show, opts: Optional[dict], make: Callable) -> Optional[object]:
    """A failure (a warning when the project sets caps to warn) naming each file, doc page or function the range
    pushes past a cap its own scripts do not exempt; None when none."""
    found = violations(repo, files, base, head, show, opts)
    if not found:
        return None
    detail = found[:SHOWN] + ([f"... {len(found) - SHOWN} more"] if len(found) > SHOWN else [])
    return make("size-caps", "warn" if (opts or {}).get("mode") == "warn" else "fail", detail)
