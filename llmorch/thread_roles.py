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
GUI_CLASSES = frozenset({
    "QWidget", "QMainWindow", "QDialog", "QFrame", "QLabel", "QAbstractButton", "QPushButton",
    "QToolButton", "QCheckBox", "QRadioButton", "QLineEdit", "QTextEdit", "QPlainTextEdit",
    "QComboBox", "QAbstractSpinBox", "QSpinBox", "QDoubleSpinBox", "QAbstractSlider", "QSlider",
    "QDial", "QScrollBar", "QProgressBar", "QGroupBox", "QTabWidget", "QTabBar", "QStackedWidget",
    "QScrollArea", "QAbstractScrollArea", "QAbstractItemView", "QListView", "QTreeView",
    "QTableView", "QListWidget", "QTreeWidget", "QTableWidget", "QHeaderView", "QGraphicsView",
    "QOpenGLWidget", "QMenu", "QMenuBar", "QToolBar", "QStatusBar", "QDockWidget", "QSplitter",
    "QMessageBox", "QFileDialog", "QInputDialog", "QWizard", "QWizardPage", "QCalendarWidget",
    "QApplication", "QGuiApplication"})
QT_BASES: Dict[str, Tuple[str, ...]] = {"QObject": (), "QRunnable": (), "QThread": ("QObject",),
                                        **{c: () for c in GUI_CLASSES}}
QNAME = re.compile(r"(?:::)?(?:\w+::)*\w+")
NAMESPACE = re.compile(r"\bnamespace\s+((?:\w+\s*::\s*)*\w+)\s*\{")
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
    class's bases by its name with its namespaces and outer classes, the
    type names of the objects passed to moveToThread, whether one such
    object's type is not given, the names passed to QtConcurrent::run, and
    the qualified names of each short class name."""
    bases: Dict[str, Set[str]]
    moved: Set[str]
    every: bool
    names: Set[str]
    short: Dict[str, Set[str]]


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
    connect or postEvent (file_roles drops it when posted from a body whose
    thread is unknown), worker when it starts a thread."""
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


Cls = Tuple[int, int, str, Set[str]]
Scope = Tuple[int, int, str]


def _around(at: int, scopes: List[Scope]) -> List[str]:
    return [n for s, e, n in sorted(scopes) if s < at < e]


def _layout(blanked: str) -> Tuple[List[Cls], List[Scope]]:
    """(opening brace, closing brace, name, base names) of each class or
    struct body the text declares, the name with the namespaces and
    classes around it and each base name as written; and (opening brace,
    closing brace, name) of each named namespace and class body."""
    found = [(m, _closing(blanked, m.end() - 1, "{}")) for m in CLASS.finditer(blanked)]
    scopes = [(m.end() - 1, _closing(blanked, m.end() - 1, "{}"), re.sub(r"\s+", "", m.group(1)))
              for m in NAMESPACE.finditer(blanked)] + [(m.end() - 1, e, m.group(1)) for m, e in found]
    out = []
    for m, end in found:
        bases = set()
        for part in re.sub(r"<[^<>]*>", "", m.group(2) or "").split(","):
            words = [w for w in QNAME.findall(re.sub(r"\s*::\s*", "::", part)) if w not in NO_TYPE]
            bases |= {w.lstrip(":") for w in words[-1:]}
        out.append((m.end() - 1, end, "::".join(_around(m.end() - 1, scopes) + [m.group(1)]), bases))
    return out, scopes


def _class_of(name: str, start: int, classes: List[Cls], scopes: List[Scope]) -> str:
    """The class of the function body opening at start, with its
    namespaces: its name's qualifier inside the namespaces and classes
    around the body, else the innermost class body holding it, else ""."""
    owner = name.rpartition("::")[0]
    if owner.startswith("::"):
        return owner.lstrip(":")
    if owner:
        return "::".join(_around(start, scopes) + [owner])
    inside = [c for c in classes if c[0] < start < c[1]]
    return max(inside)[2] if inside else ""


def _matches(ref: str, unread: Unread) -> List[str]:
    """The declared classes a class name as written may name: the same
    name, or one with more namespaces or outer classes before it."""
    ref = ref.lstrip(":")
    return sorted(q for q in unread.short.get(_short(ref), ()) if q == ref or q.endswith("::" + ref))


def _derives(cls: str, targets: Iterable[str], unread: Unread,
             seen: FrozenSet[str] = frozenset()) -> bool:
    """Whether cls is one of targets or may derive from one: through the
    bases of every class the files declare that it may name, and a class
    no file declares may derive from anything, but QObject, QRunnable,
    QThread and the known widget classes, whose bases are given."""
    if _short(cls) in targets:
        return True
    found = _matches(cls, unread)
    if not found:
        known = QT_BASES.get(cls.lstrip(":"))
        return known is None or any(_derives(b, targets, unread, seen) for b in known)
    return any(_derives(b, targets, unread, seen | {q})
               for q in found if q not in seen for b in unread.bases[q])


def _members(text: str, open_at: int, close: int, bodies: List[Tuple[str, int, int]],
             classes: List[Cls]) -> str:
    """A class body's text without the function and class bodies inside it."""
    cut = sorted([(s, e) for _, s, e in bodies if open_at < s < close]
                 + [(c[0], c[1]) for c in classes if open_at < c[0] < close])
    out, pos = [], open_at + 1
    for s, e in cut:
        if s >= pos:
            out.append(text[pos:s])
        pos = max(pos, e + 1)
    return " ; ".join(out + [text[pos:close]])


def unread_threads(texts: List[str]) -> Unread:
    """What the C and C++ texts give of the threads no rule can place. A
    moveToThread outside every function body the index reads (a
    declaration, a macro, a body it does not list) leaves every function
    unknown; one with no object moves the object of its function's class."""
    blanked = [index_symbols.blank(t) for t in texts]
    read = [(index_symbols.function_bodies(raw),) + _layout(text) for raw, text in zip(texts, blanked)]
    bases: Dict[str, Set[str]] = {}
    short: Dict[str, Set[str]] = {}
    members: Dict[str, List[str]] = {}
    names: Set[str] = set()
    for text, (bodies, classes, _) in zip(blanked, read):
        for open_at, close, cls, found in classes:
            bases.setdefault(cls, set()).update(found)
            short.setdefault(_short(cls), set()).add(cls)
            members.setdefault(cls, []).append(_members(text, open_at, close, bodies, classes))
        for m in CONCURRENT.finditer(text):
            close = _closing(text, m.end() - 1)
            names |= {_short(a.group(1)) for a in NAME_ARG.finditer(text, m.end(), close + 1)}
    unread = Unread(bases, set(), False, names, short)
    moved: Set[str] = set()
    every = False
    for text, (bodies, classes, scopes) in zip(blanked, read):
        for m in MOVES.finditer(text):
            types = _moved(text, m.start(), (bodies, classes, scopes), unread, members)
            moved |= types
            every = every or not types
    return unread._replace(moved=moved, every=every)


def _moved(text: str, at: int, read: Tuple[List[Tuple[str, int, int]], List[Cls], List[Scope]],
           unread: Unread, members: Dict[str, List[str]]) -> Set[str]:
    """The type names of the object the moveToThread call at offset at
    moves: its function's class for this, else what a declaration of the
    object gives in its function before the call or among its class's
    members; none outside every function body."""
    bodies, classes, scopes = read
    inside = [(s, n) for n, s, e in bodies if s < at < e]
    if not inside:
        return set()
    start, func = max(inside)
    cls = _class_of(func, start, classes, scopes)
    receiver = RECEIVER.search(text, max(0, at - 200), at)
    name = receiver.group(1) if receiver else "this"
    if name == "this":
        return {_short(cls)} - {""}
    if not name:
        return set()
    head = max(text.rfind(c, 0, start) for c in ";{}") + 1
    scope = [text[head:at]] + [t for q in (_matches(cls, unread) if cls else []) for t in members[q]]
    return _types_of(name, scope)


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


def _poster(at: int, bodies: List[Tuple[str, int, int]]) -> str:
    inside = [(s, n) for n, s, e in bodies if s < at < e]
    return _short(max(inside)[1]) if inside else ""


def _posted(regions: List[Region], unknown: Set[str], bodies: List[Tuple[str, int, int]],
            blanked: str, roles: Dict[str, Set[str]]) -> Tuple[List[Region], Set[str]]:
    """The GUI lambdas no body whose thread is unknown posts, and the
    functions whose thread is unknown: those of unknown, and what their
    bodies and the lambdas they post call, and so on (a lambda posted from
    an unknown thread runs on its object's thread)."""
    gui = [r for r in regions if r[2] == GUI]
    while True:
        gone = _reach(unknown, bodies, blanked, gui, roles)
        kept = [r for r in gui if _poster(r[0], bodies) not in gone]
        if len(kept) == len(gui):
            return gui, gone
        gui = kept


def file_roles(text: str, unread: Optional[Unread] = None,
               ) -> Tuple[List[Tuple[str, int, int]], Dict[str, Set[str]], List[Region]]:
    """A file's function bodies, each function's roles and its lambda
    regions. Functions of a Qt file run on the GUI thread; entry points
    and functions a worker body calls (outside a lambda posted back to the
    GUI) also on a worker. A function of another file gets no role but
    worker from these rules, and neither does one whose thread unread
    (that of the text alone when not given) leaves unknown, nor a function
    such a body calls outside a lambda posted back, nor a lambda such a
    body posts: a run of a class that may derive from QThread or
    QRunnable, a function of a class that may be one passed to
    moveToThread, every function when such an object's type is not given,
    and a name passed to QtConcurrent::run."""
    blanked = index_symbols.blank(text)
    bodies = index_symbols.function_bodies(text)
    regions = lambdas(blanked)
    unread = unread or unread_threads([text])
    default = {GUI} if QT_FILE.search(text) else set()
    roles = {_short(n): set(default) for n, _, _ in bodies}
    worker_lambdas = [r for r in regions if r[2] == WORKER]
    classes, scopes = _layout(blanked)
    unknown = {_short(n) for n, s, _ in bodies if _unknown(n, s, classes, scopes, unread)}
    gui_lambdas, gone = _posted(regions, unknown, bodies, blanked, roles)
    for name in gone:
        roles[name].discard(GUI)
    workers = entry_points(blanked) & set(roles)
    for s, e, _ in worker_lambdas:
        workers |= _calls(blanked, s, e, gui_lambdas) & set(roles)
    for name in _reach(workers, bodies, blanked, gui_lambdas, roles):
        roles[name].add(WORKER)
    return bodies, roles, [r for r in regions if r[2] == WORKER or r in gui_lambdas]


def _unknown(name: str, start: int, classes: List[Cls], scopes: List[Scope],
             unread: Unread) -> bool:
    """Whether no rule can place the thread of the function body opening
    at start (file_roles)."""
    cls, short = _class_of(name, start, classes, scopes), _short(name)
    if unread.every or short in unread.names:
        return True
    if not cls:
        return False
    return (bool(unread.moved) and _derives(cls, unread.moved, unread)
            or short == "run" and _derives(cls, THREAD_BASES, unread))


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
