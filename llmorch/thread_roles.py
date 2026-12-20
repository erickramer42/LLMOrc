"""The thread-role map of C and C++ files (ADR-0090): which thread runs each function body and lambda, and so where each name is read or written; pure, no I/O."""

import re
from typing import Dict, Iterable, List, Set, Tuple

from llmorch import index_symbols

GUI, WORKER = "gui", "worker"
QT_FILE = re.compile(r"\bQ_OBJECT\b|\bQObject\b|\bQMetaObject\b|#\s*include\s*<Q")
LAMBDA = re.compile(r"\[[^\[\]{};]*\]\s*(?:\([^()]*\))?\s*(?:mutable\s*)?(?:->\s*[\w:<>*&\s]+?)?\s*\{")
POSTS_TO_GUI = re.compile(r"(?:\binvokeMethod|\bsingleShot|\bconnect|\bpostEvent)\s*\Z")
STARTS_THREAD = re.compile(r"(?:\bstd::(?:thread|jthread|async)|\bQtConcurrent::run|"
                           r"\bstd::(?:thread|jthread)\s+\w+)\s*[({]?\s*\Z")
REGISTERS = re.compile(r"\b\w*(?:register|callback|set_\w*handler|subscribe)\w*\s*\(", re.I)
THREAD_ENTRY = re.compile(r"\bstd::(?:thread|jthread)\b[^;(){}]*[({]\s*&?((?:\w+::)*\w+)\s*[,)}]")
NAME_ARG = re.compile(r"&?\s*((?:\w+::)*[A-Za-z_]\w*)\s*(?=[,)])")
CALL = re.compile(r"(?<![\w:.>])(?:(?:\w+::)*|(?:\w+\s*(?:->|\.)\s*))?([A-Za-z_]\w*)\s*\(")
NAME = re.compile(r"(?<![\w$])[A-Za-z_]\w*")
Region = Tuple[int, int, str]


def _short(name: str) -> str:
    return name.rpartition("::")[2]


def _closing(text: str, open_at: int, pair: str = "()") -> int:
    depth = 0
    for i in range(open_at, len(text)):
        depth += 1 if text[i] == pair[0] else -1 if text[i] == pair[1] else 0
        if depth == 0:
            return i
    return len(text) - 1


def _open_paren(text: str, at: int) -> int:
    """The offset of the innermost parenthesis open at offset at, or -1."""
    depth = 0
    for i in range(at - 1, -1, -1):
        if text[i] in ")]}":
            depth += 1
        elif text[i] in "([{":
            if depth == 0:
                return i if text[i] == "(" else -1
            depth -= 1
    return -1


def lambdas(blanked: str) -> List[Region]:
    """(opening brace, closing brace, role) of each lambda body whose role
    its call fixes: GUI when posted through invokeMethod, singleShot,
    connect or postEvent, worker when it starts a thread."""
    out = []
    for m in LAMBDA.finditer(blanked):
        start = m.end() - 1
        paren = _open_paren(blanked, m.start())
        head = blanked[max(0, (paren if paren >= 0 else m.start()) - 120):
                       paren if paren >= 0 else m.start()]
        role = (GUI if paren >= 0 and POSTS_TO_GUI.search(head) else
                WORKER if STARTS_THREAD.search(blanked[max(0, m.start() - 120):m.start()])
                else "")
        if role:
            out.append((start, _closing(blanked, start, "{}"), role))
    return out


def entry_points(blanked: str) -> Set[str]:
    """Names of functions another thread runs: passed by name to a
    callback registration or as a thread's entry."""
    found = {_short(m.group(1)) for m in THREAD_ENTRY.finditer(blanked)}
    for m in REGISTERS.finditer(blanked):
        close = _closing(blanked, m.end() - 1)
        found |= {_short(a.group(1)) for a in NAME_ARG.finditer(blanked, m.end(), close + 1)}
    return found


def _calls(blanked: str, start: int, end: int, skip: List[Region]) -> Set[str]:
    return {m.group(1) for m in CALL.finditer(blanked, start, end)
            if not any(s < m.start() < e for s, e, _ in skip)}


def file_roles(text: str) -> Tuple[List[Tuple[str, int, int]], Dict[str, Set[str]], List[Region]]:
    """A file's function bodies, each function's roles and its lambda
    regions. Functions of a Qt file run on the GUI thread; entry points
    and functions a worker body calls (outside a lambda posted back to the
    GUI) also on a worker. A function of another file gets no role but
    worker from these rules."""
    blanked = index_symbols.blank(text)
    bodies = index_symbols.function_bodies(text)
    regions = lambdas(blanked)
    default = {GUI} if QT_FILE.search(text) else set()
    roles = {_short(n): set(default) for n, _, _ in bodies}
    workers = entry_points(blanked) & set(roles)
    worker_lambdas = [r for r in regions if r[2] == WORKER]
    gui_lambdas = [r for r in regions if r[2] == GUI]
    for s, e, _ in worker_lambdas:
        workers |= _calls(blanked, s, e, gui_lambdas) & set(roles)
    queue = list(workers)
    while queue:
        name = queue.pop()
        if WORKER in roles[name]:
            continue
        roles[name].add(WORKER)
        for n, s, e in bodies:
            if _short(n) == name:
                queue += [c for c in _calls(blanked, s, e, gui_lambdas)
                          if c in roles and WORKER not in roles[c]]
    return bodies, roles, regions


def access_roles(files: Dict[str, str]) -> Dict[str, Set[str]]:
    """Each name used in a function body of the C or C++ files, with the
    roles of the code that uses it: the innermost lambda with a role, else
    its function's roles; "" stands for a function with no known role."""
    out: Dict[str, Set[str]] = {}
    for path, text in files.items():
        if index_symbols.language_of(path) != "c" or path.endswith(".qml"):
            continue
        blanked = index_symbols.blank(text)
        bodies, roles, regions = file_roles(text)
        for name, start, end in bodies:
            own = roles.get(_short(name)) or {""}
            inner = [r for r in regions if start < r[0] < end]
            for m in NAME.finditer(blanked, start, end + 1):
                held = [r for r in inner if r[0] < m.start() < r[1]]
                role = {max(held)[2]} if held else own
                out.setdefault(m.group(0), set()).update(role)
    return out


def state_names(files: Dict[str, str], names: Iterable[str]) -> Set[str]:
    """The names a file of files declares as a variable or member outside
    any function body."""
    out = set()
    for name in names:
        for path, text in files.items():
            if index_symbols.language_of(path) != "c":
                continue
            if any(s.kind == "variable" for s in index_symbols.sites(text, path, name) or []):
                out.add(name)
                break
    return out
