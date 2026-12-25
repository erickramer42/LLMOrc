"""The thread-role map of C and C++ files (ADR-0090): which thread runs each function body and lambda, and so where each name is read or written; pure, no I/O."""

import re
from typing import Callable, Dict, FrozenSet, Iterable, List, NamedTuple, Optional, Set, Tuple

from llmorch import index_symbols

GUI, WORKER, UNKNOWN = "gui", "worker", ""
QT_FILE = re.compile(r"\bQ_OBJECT\b|\bQObject\b|\bQMetaObject\b|#\s*include\s*<Q")
LAMBDA = re.compile(r"\[[^\[\]{};]*\]\s*(?:\([^()]*\))?\s*(?:mutable\s*)?(?:->\s*[\w:<>*&\s]+?)?\s*\{")
POSTS = frozenset({"invokeMethod", "singleShot", "connect", "postEvent"})
STARTS_THREAD = re.compile(r"(?:\bstd::(?:thread|jthread|async)|\bQtConcurrent::\w+|\bQThread::create|"
                           r"\bQRunnable::create|\bstd::(?:thread|jthread)\s+\w+)\s*(?:<[^<>;{}]*>\s*)?[({]?\s*\Z")
THREAD_CALL = re.compile(r"\b(?:QtConcurrent::\w+|std::async|QThread::create|QRunnable::create)\s*\(")
CONNECT = re.compile(r"\bconnect\s*\(")
CALLEE = re.compile(r"((?:\w+\s*::\s*)*~?\w+)\s*(?:<[^<>;{}]*>)?\s*\Z")
ASSIGNED = re.compile(r"(?<![=!<>+\-*/%&|^])\b(\w+)\s*=\s*\Z")
NOT_CALLS = frozenset({"if", "while", "for", "switch", "return", "sizeof", "catch", "decltype", "alignof",
                       "noexcept", "static_assert", "co_return", "co_yield", "co_await", "throw"})
SYNC_CALLS = frozenset({
    "sort", "stable_sort", "partial_sort", "nth_element", "find_if", "find_if_not", "for_each",
    "for_each_n", "any_of", "all_of", "none_of", "count_if", "remove_if", "remove_copy_if", "copy_if",
    "replace_if", "replace_copy_if", "transform", "accumulate", "reduce", "transform_reduce",
    "inner_product", "partition", "stable_partition", "is_partitioned", "min_element", "max_element",
    "minmax_element", "lower_bound", "upper_bound", "equal_range", "binary_search", "adjacent_find",
    "unique", "unique_copy", "generate", "generate_n", "merge", "includes", "is_sorted", "is_sorted_until",
    "mismatch", "equal", "search", "erase_if", "removeIf", "visit", "invoke", "apply", "call_once",
    "make_heap", "push_heap", "pop_heap", "sort_heap", "is_heap", "qScopeGuard", "max", "min", "clamp"})
HIDDEN_BODY = re.compile(r"\)\s*(?:(?:const|override|final|noexcept|mutable|volatile|&&?)\s*|"
                         r"noexcept\s*\([^()]*\)\s*|->\s*[\w:<>*&\s]+?)*\{")
RENDER_THREAD: Dict[str, Tuple[str, ...]] = {
    "updatePaintNode": (), "render": ("Renderer", "QSGRenderNode"), "synchronize": ("Renderer",),
    "prepare": ("QSGRenderNode",), "paint": ("QQuickPaintedItem",)}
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
    object's type is not given, the names passed to a thread start other
    than std::thread or connected to run on the sending thread, the
    qualified names of each short class name, and each class's member
    declarations."""
    bases: Dict[str, Set[str]]
    moved: Set[str]
    every: bool
    names: Set[str]
    short: Dict[str, Set[str]]
    members: Dict[str, List[str]]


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


def _args(text: str, paren: int) -> List[Tuple[int, int]]:
    """(start, end) of each top-level argument of the call whose
    parenthesis opens at offset paren."""
    close = _closing(text, paren)
    out, depth, begin = [], 0, paren + 1
    for i in range(paren + 1, close):
        if text[i] in "([{":
            depth += 1
        elif text[i] in ")]}":
            depth -= 1
        elif text[i] == "," and depth == 0:
            out.append((begin, i))
            begin = i + 1
    return out + [(begin, close)]


def _this_only(ctx: str, at: int) -> Optional[str]:
    return GUI if ctx == "this" else UNKNOWN


Place = Callable[[str, int], Optional[str]]


def lambdas(blanked: str, place: Optional[Place] = None) -> List[Region]:
    """(opening brace, closing brace, role) of each lambda body whose role
    differs from that of the body around it. A lambda posted through
    invokeMethod, singleShot, connect or postEvent runs on the thread of
    its context object, which place reads (GUI for this alone when not
    given; file_roles drops a GUI one posted from a body whose thread is
    unknown), and on no known thread when posted with no context object
    (but singleShot's, on the caller's) or by a direct connection; one
    passed to a thread start runs on a worker; one passed to any other
    call but a standard algorithm, or stored where more than a direct call
    of its name can reach it, runs on no known thread (UNKNOWN)."""
    out = []
    for m in LAMBDA.finditer(blanked):
        start = m.end() - 1
        role = _lambda_role(blanked, m.start(), place or _this_only)
        if role is not None:
            out.append((start, _closing(blanked, start, "{}"), role))
    return out


def _lambda_role(blanked: str, at: int, place: Place) -> Optional[str]:
    """The role of the lambda opening at offset at, None for that of the
    body around it."""
    before = blanked[max(0, at - 160):at]
    if STARTS_THREAD.search(before):
        return WORKER
    paren = _open_paren(blanked, at)
    if paren < 0:
        return _stored_role(blanked, at, before)
    head = blanked[max(0, paren - 160):paren]
    if STARTS_THREAD.search(head):
        return WORKER
    callee = CALLEE.search(head)
    if not callee:
        return UNKNOWN if head.rstrip()[-1:] in (")", "]", ">") else None
    name = re.sub(r"\s+", "", callee.group(1))
    short, qualifier = _short(name), name.rpartition("::")[0]
    if short in NOT_CALLS:
        return None
    method = head[:callee.start()].rstrip().endswith((".", "->"))
    if short in POSTS:
        return _post_role(blanked, paren, at, short, place)
    standard = not qualifier or qualifier == "std" or qualifier.startswith("std::")
    if short in SYNC_CALLS and (short == "removeIf" if method else standard):
        return None
    return UNKNOWN


def _stored_role(blanked: str, at: int, before: str) -> Optional[str]:
    """A lambda in no call: UNKNOWN when returned or stored in a name,
    but a local auto one the text only ever calls, else None (it runs
    where its body is)."""
    if re.search(r"\breturn\s*\Z", before):
        return UNKNOWN
    named = ASSIGNED.search(before)
    if not named:
        return None
    if not re.search(r"\bauto\s+(?:const\s+)?&?\s*" + re.escape(named.group(1)) + r"\s*=\s*\Z", before):
        return UNKNOWN
    x = re.escape(named.group(1))
    own = at - len(before) + named.start(1)
    uses = [u for u in re.finditer(r"(?<![\w.>:])" + x + r"\b(?!\s*\()", blanked) if u.start() != own]
    return UNKNOWN if uses else None


def _post_role(blanked: str, paren: int, at: int, short: str, place: Place) -> Optional[str]:
    args = _args(blanked, paren)
    k = next((i for i, (s, e) in enumerate(args) if s <= at <= e), 0)
    if "DirectConnection" in blanked[args[k][1]:args[-1][1]]:
        return UNKNOWN
    if short == "singleShot" and k == 1:
        return None
    if k == 0 or short == "connect" and k < 3:
        return UNKNOWN
    return place(blanked[args[k - 1][0]:args[k - 1][1]].strip(), at)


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
        for m in THREAD_CALL.finditer(text):
            close = _closing(text, m.end() - 1)
            names |= {_short(a.group(1)) for a in NAME_ARG.finditer(text, m.end(), close + 1)}
        names |= _direct_slots(text)
    unread = Unread(bases, set(), False, names, short, members)
    moved: Set[str] = set()
    every = False
    for text, (bodies, classes, scopes) in zip(blanked, read):
        for m in MOVES.finditer(text):
            types = _moved(text, m.start(), (bodies, classes, scopes), unread, members)
            moved |= types
            every = every or not types
    return unread._replace(moved=moved, every=every)


def _direct_slots(blanked: str) -> Set[str]:
    """The names a connect hands to the sending thread: its slot and
    context arguments with a direct connection, its third with no context
    object (but an old-style SLOT, whose receiver is this)."""
    out: Set[str] = set()
    for m in CONNECT.finditer(blanked):
        args = [blanked[s:e] for s, e in _args(blanked, m.end() - 1)]
        if any("DirectConnection" in a for a in args):
            slots = args[2:]
        elif len(args) == 3 and "SLOT" not in args[2]:
            slots = args[2:]
        else:
            continue
        out |= {_short(n) for a in slots if "{" not in a for n in QNAME.findall(a)}
    return out - {"this", "SLOT", ""}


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
    regions, the bodies the index does not list among them with no known
    role. Functions of a Qt file run on the GUI thread; entry points and
    functions a worker body calls (outside a lambda posted back to the
    GUI) also on a worker; functions an UNKNOWN lambda or unlisted body
    calls also on no known thread. A function of another file gets no role
    but worker from these rules, and neither does one whose thread unread
    (that of the text alone when not given) leaves unknown, nor a function
    such a body calls outside a lambda posted back, nor a lambda such a
    body posts: a run of a class that may derive from QThread or
    QRunnable, a function of a class that may be one passed to
    moveToThread, every function when such an object's type is not given,
    a render-thread function (updatePaintNode, a renderer's render), a
    name passed to a thread start other than std::thread and a slot a
    connection runs on the sending thread."""
    blanked = index_symbols.blank(text)
    bodies = index_symbols.function_bodies(text)
    unread = unread or unread_threads([text])
    classes, scopes = _layout(blanked)
    regions = lambdas(blanked, _placer(blanked, bodies, classes, scopes, unread))
    default = {GUI} if QT_FILE.search(text) else set()
    roles = {_short(n): set(default) for n, _, _ in bodies}
    worker_lambdas = [r for r in regions if r[2] == WORKER]
    unknown = {_short(n) for n, s, _ in bodies if _unknown(n, s, classes, scopes, unread)}
    gui_lambdas, gone = _posted(regions, unknown, bodies, blanked, roles)
    for name in gone:
        roles[name].discard(GUI)
    workers = entry_points(blanked) & set(roles)
    for s, e, _ in worker_lambdas:
        workers |= _calls(blanked, s, e, gui_lambdas) & set(roles)
    for name in _reach(workers, bodies, blanked, gui_lambdas, roles):
        roles[name].add(WORKER)
    hidden = _hidden(blanked, bodies)
    loose: Set[str] = set()
    for s, e, _ in [r for r in regions if r[2] == UNKNOWN] + hidden:
        loose |= _calls(blanked, s, e, gui_lambdas) & set(roles)
    for name in _reach(loose, bodies, blanked, gui_lambdas, roles):
        roles[name].add(UNKNOWN)
    return bodies, roles, [r for r in regions if r[2] != GUI or r in gui_lambdas] + hidden


def _hidden(blanked: str, bodies: List[Tuple[str, int, int]]) -> List[Region]:
    """(opening brace, closing brace, UNKNOWN) of each function-like body
    (a brace after a closing parenthesis, or a lambda's) outside every
    body the index lists: a functor's operator(), another operator, a
    test macro's body, a lambda at file scope."""
    found = [m.end() - 1 for m in HIDDEN_BODY.finditer(blanked)] + \
            [m.end() - 1 for m in LAMBDA.finditer(blanked)]
    return [(s, _closing(blanked, s, "{}"), UNKNOWN) for s in sorted(set(found))
            if not any(b <= s <= e for _, b, e in bodies)]


VALUE_DECL = (r"(?:\A|[;{{}}(,])\s*(?:(?:const|static)\s+)*(?!(?:auto|return|delete|new|else)\b)"
              r"(?:\w+::)*\w+(?:\s*<[^<>;(){{}}]*>)?\s+{x}\s*[;({{=]")
CREATED = r"\b{x}\s*(?:=|\(|\{{)\s*(?:new\b|(?:std::)?make_(?:unique|shared)\b)"


def _placer(blanked: str, bodies: List[Tuple[str, int, int]], classes: List[Cls], scopes: List[Scope],
            unread: Unread) -> Place:
    """The thread of a posted lambda's context object (lambdas): GUI for
    this or qApp and for an object whose type a declaration in its
    function or among its class's members gives, when that type may not
    be one passed to moveToThread; None (its function's) for an object the
    function creates; else UNKNOWN."""
    def place(ctx: str, at: int) -> Optional[str]:
        ctx = ctx.lstrip("&* ").strip()
        if ctx in ("this", "qApp"):
            return GUI
        inside = [(s, n) for n, s, e in bodies if s < at < e]
        if unread.every or not re.fullmatch(r"[A-Za-z_]\w*", ctx) or not inside:
            return UNKNOWN
        start, func = max(inside)
        local = blanked[max(blanked.rfind(c, 0, start) for c in ";{}") + 1:at]
        x = re.escape(ctx)
        cls = _class_of(func, start, classes, scopes)
        scope = [local] + [t for q in (_matches(cls, unread) if cls else []) for t in unread.members.get(q, [])]
        types = _types_of(ctx, scope)
        if unread.moved and any(_derives(t, unread.moved, unread) for t in types):
            return UNKNOWN
        if re.search(CREATED.format(x=x), local) or re.search(VALUE_DECL.format(x=x), local):
            return None
        return GUI if types else UNKNOWN
    return place


def _unknown(name: str, start: int, classes: List[Cls], scopes: List[Scope],
             unread: Unread) -> bool:
    """Whether no rule can place the thread of the function body opening
    at start (file_roles)."""
    cls, short = _class_of(name, start, classes, scopes), _short(name)
    if unread.every or short in unread.names:
        return True
    if short in RENDER_THREAD and not RENDER_THREAD[short]:
        return True
    if not cls:
        return False
    return (bool(unread.moved) and _derives(cls, unread.moved, unread)
            or short == "run" and _derives(cls, THREAD_BASES, unread)
            or short in RENDER_THREAD and _derives(cls, RENDER_THREAD[short], unread))


def access_roles(files: Dict[str, str]) -> Dict[str, Set[str]]:
    """Each name used in a function body of the C or C++ files, with the
    roles of the code that uses it: the innermost lambda with a role, else
    its function's roles; "" (UNKNOWN) stands for a function with no known
    role and for code in a body the index does not list."""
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
        for start, end, _ in regions:
            if not any(s <= start <= e for _, s, e in bodies):
                for m in NAME.finditer(blanked, start, end + 1):
                    out.setdefault(m.group(0), set()).add(UNKNOWN)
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
