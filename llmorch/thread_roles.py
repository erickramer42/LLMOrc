"""The thread-role map of C and C++ files (ADR-0090): which thread runs each function body and lambda, and so where each name is read or written; pure, no I/O."""

import re
from typing import Dict, FrozenSet, Iterable, List, NamedTuple, Optional, Set, Tuple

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
THREAD_BASES = frozenset({"QThread", "QRunnable"})
QT_CLASS = re.compile(r"Q[A-Z]\w*\Z")
CLASS = re.compile(r"\b(?:class|struct)\s+(?:\w+\s+)*?(\w+)\s*(?:final\s*)?(?::(?!:)([^{};()]*))?\{")
MOVES = re.compile(r"\bmoveToThread\s*\(")
RECEIVER = re.compile(r"(?:\b(\w+)\s*(?:\[[^\[\]]*\]|\(\s*\))*\s*)?(?:->|\.)\s*\Z")
CONCURRENT = re.compile(r"\bQtConcurrent::run\s*\(")
TYPE_OF = (r"\b{x}\s*(?:=|\(|\{{)\s*(?:new\s+((?:\w+::)*\w+)|(?:\w+::)*\w+\s*<\s*((?:\w+::)*\w+)[\s*&]*>)",
           r"(?:\A|[;{{}}(,:])\s*(?:(?:const|static|mutable|inline|extern)\s+)*"
           r"((?:\w+::)*\w+(?:\s*<[^<>;(){{}}]*>)?)(?:\s*\*+\s*(?:const\s+)?|\s*&\s*|\s+){x}\s*(?=[;=({{,)\[])")
NO_TYPE = frozenset({"return", "delete", "new", "else", "auto", "const", "static", "mutable", "emit",
                     "Q_EMIT", "throw", "case", "goto", "co_return", "co_yield", "co_await",
                     "typename", "volatile", "extern", "inline", "public", "protected", "private",
                     "virtual"})
Region = Tuple[int, int, str]


class Unread(NamedTuple):
    """What the files give of the threads no rule can place: each declared
    class's bases, the type names of the objects passed to moveToThread,
    whether one such object's type is not given, and the names passed to
    QtConcurrent::run."""
    bases: Dict[str, Set[str]]
    moved: Set[str]
    every: bool
    names: Set[str]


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


def _classes(blanked: str) -> List[Tuple[int, int, str, Set[str]]]:
    """(opening brace, closing brace, name, base names) of each class or
    struct body the text declares."""
    out = []
    for m in CLASS.finditer(blanked):
        bases = set()
        for part in re.sub(r"<[^<>]*>", "", m.group(2) or "").split(","):
            words = [w for w in NAME.findall(part) if w not in NO_TYPE]
            bases |= set(words[-1:])
        out.append((m.end() - 1, _closing(blanked, m.end() - 1, "{}"), m.group(1), bases))
    return out


def _class_of(name: str, start: int, classes: List[Tuple[int, int, str, Set[str]]]) -> str:
    """The class of the function body opening at start: its name's
    qualifier, else the innermost class body holding it, else ""."""
    owner = name.rpartition("::")[0]
    if owner:
        return _short(owner)
    inside = [c for c in classes if c[0] < start < c[1]]
    return max(inside)[2] if inside else ""


def _derives(cls: str, targets: Iterable[str], bases: Dict[str, Set[str]],
             seen: FrozenSet[str] = frozenset()) -> bool:
    """Whether cls is one of targets or may derive from one: through the
    bases the files declare, and a class no file declares may derive from
    anything, but a Qt class."""
    if cls in targets:
        return True
    if cls in seen:
        return False
    if cls not in bases:
        return not QT_CLASS.match(cls)
    return any(_derives(b, targets, bases, seen | {cls}) for b in bases[cls])


def unread_threads(texts: List[str]) -> Unread:
    """What the C and C++ texts give of the threads no rule can place. A
    moveToThread outside every function body is a declaration, not a call;
    one with no object moves the object of its function's class."""
    blanked = [index_symbols.blank(t) for t in texts]
    bases: Dict[str, Set[str]] = {}
    moved: Set[str] = set()
    names: Set[str] = set()
    every = False
    for text in blanked:
        for _, _, cls, found in _classes(text):
            bases.setdefault(cls, set()).update(found)
        for m in CONCURRENT.finditer(text):
            close = _closing(text, m.end() - 1)
            names |= {_short(a.group(1)) for a in NAME_ARG.finditer(text, m.end(), close + 1)}
    for raw, text in zip(texts, blanked):
        bodies = index_symbols.function_bodies(raw)
        classes = _classes(text)
        for m in MOVES.finditer(text):
            inside = [(s, n) for n, s, e in bodies if s < m.start() < e]
            if not inside:
                continue
            receiver = RECEIVER.search(text, max(0, m.start() - 200), m.start())
            name = receiver.group(1) if receiver else "this"
            if name == "this":
                start, func = max(inside)
                types = {_class_of(func, start, classes)} - {""}
            else:
                types = _types_of(name, blanked) if name else set()
            moved |= types
            every = every or not types
    return Unread(bases, moved, every, names)


def _types_of(name: str, blanked: List[str]) -> Set[str]:
    """The type names the texts give the variable or member name: in its
    declaration, or where it is set to a new object or a cast."""
    found = set()
    for rx in (re.compile(p.format(x=re.escape(name))) for p in TYPE_OF):
        for text in blanked:
            for m in rx.finditer(text):
                found |= {w for g in m.groups() if g for w in NAME.findall(g)}
    return found - NO_TYPE


def _reach(names: Iterable[str], bodies: List[Tuple[str, int, int]], blanked: str,
           skip: List[Region], known: Iterable[str]) -> Set[str]:
    """names and each function of known that a body of one of them calls,
    outside the skip regions, and so on."""
    found: Set[str] = set()
    queue = list(names)
    while queue:
        name = queue.pop()
        if name in found:
            continue
        found.add(name)
        for n, s, e in bodies:
            if _short(n) == name:
                queue += [c for c in _calls(blanked, s, e, skip) if c in known and c not in found]
    return found


def file_roles(text: str, unread: Optional[Unread] = None,
               ) -> Tuple[List[Tuple[str, int, int]], Dict[str, Set[str]], List[Region]]:
    """A file's function bodies, each function's roles and its lambda
    regions. Functions of a Qt file run on the GUI thread; entry points
    and functions a worker body calls (outside a lambda posted back to the
    GUI) also on a worker. A function of another file gets no role but
    worker from these rules, and neither does one whose thread unread
    (that of the text alone when not given) leaves unknown, nor a function
    such a body calls outside a lambda posted back: a run of a class that
    may derive from QThread or QRunnable, a function of a class that may
    be one passed to moveToThread, every function when such an object's
    type is not given, and a name passed to QtConcurrent::run."""
    blanked = index_symbols.blank(text)
    bodies = index_symbols.function_bodies(text)
    regions = lambdas(blanked)
    unread = unread or unread_threads([text])
    default = {GUI} if QT_FILE.search(text) else set()
    roles = {_short(n): set(default) for n, _, _ in bodies}
    worker_lambdas = [r for r in regions if r[2] == WORKER]
    gui_lambdas = [r for r in regions if r[2] == GUI]
    classes = _classes(blanked)
    unknown = {_short(n) for n, s, _ in bodies if _unknown(n, s, classes, unread)}
    for name in _reach(unknown, bodies, blanked, gui_lambdas, roles):
        roles[name].discard(GUI)
    workers = entry_points(blanked) & set(roles)
    for s, e, _ in worker_lambdas:
        workers |= _calls(blanked, s, e, gui_lambdas) & set(roles)
    for name in _reach(workers, bodies, blanked, gui_lambdas, roles):
        roles[name].add(WORKER)
    return bodies, roles, regions


def _unknown(name: str, start: int, classes: List[Tuple[int, int, str, Set[str]]],
             unread: Unread) -> bool:
    """Whether no rule can place the thread of the function body opening
    at start (file_roles)."""
    cls, short = _class_of(name, start, classes), _short(name)
    if unread.every or short in unread.names:
        return True
    if not cls:
        return False
    return (bool(unread.moved) and _derives(cls, unread.moved, unread.bases)
            or short == "run" and _derives(cls, THREAD_BASES, unread.bases))


def access_roles(files: Dict[str, str]) -> Dict[str, Set[str]]:
    """Each name used in a function body of the C or C++ files, with the
    roles of the code that uses it: the innermost lambda with a role, else
    its function's roles; "" stands for a function with no known role."""
    out: Dict[str, Set[str]] = {}
    texts = {p: t for p, t in files.items()
             if index_symbols.language_of(p) == "c" and not p.endswith(".qml")}
    unread = unread_threads(list(texts.values()))
    for text in texts.values():
        blanked = index_symbols.blank(text)
        bodies, roles, regions = file_roles(text, unread)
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
