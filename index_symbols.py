"""The repo index's symbol pass: where one name is defined and used in a file's text, for C, C++, QML and Python; standard library only."""

import ast
import bisect
import io
import re
import tokenize
from pathlib import PurePosixPath
from typing import List, NamedTuple, Optional, Tuple

EXTENSIONS = {
    "c": frozenset({".c", ".cpp", ".h", ".hpp", ".qml"}),
    "python": frozenset({".py"}),
}
CODE = frozenset({".c", ".cc", ".cpp", ".cxx", ".h", ".hh", ".hpp", ".hxx", ".qml", ".py"})
TEST_DIRS = frozenset({"test", "tests", "testing", "unittests", "autotests"})
TEST_NAME = re.compile(r"^(?:test|tst)_|_tests?\.\w+$|^conftest\.py$")

_STOP_WORDS = frozenset({"return", "throw", "new", "delete", "else", "do", "case", "goto",
                         "emit", "Q_EMIT", "co_await", "co_return", "co_yield", "sizeof",
                         "typeid", "not", "and", "or", "using", "typedef", "operator", "const",
                         "public", "protected", "private", "virtual"})
_CONTROL = frozenset({"if", "for", "while", "switch", "catch", "return", "sizeof", "else"})
_TYPE_PREFIX = re.compile(r"[\w:<>,*&\s~]*\Z")
_AFTER_PARAMS = re.compile(r"(?:\s|const\b|override\b|final\b|noexcept\b|volatile\b|&)*")
_AGGREGATE = re.compile(r"\b(class|struct|union|enum|namespace)\s+(?:class\s+|struct\s+)?"
                        r"(?:[A-Z_][A-Z0-9_]*\s+)*\Z")
_QML_DEF = [(re.compile(r"\bfunction\s+\Z"), "function"),
            (re.compile(r"\bproperty\s+[\w<>.]+\s+\Z"), "property"),
            (re.compile(r"\bsignal\s+\Z"), "signal"),
            (re.compile(r"^\s*id\s*:\s*\Z"), "id")]
_FUNC_HEAD = re.compile(r"((?:[A-Za-z_]\w*::)*~?[A-Za-z_]\w*)\s*\(")
_FUNC_TAIL = re.compile(r"(?:\s|const\b|override\b|final\b|noexcept\b|volatile\b|&)*"
                        r"(?:->.*|:(?!:).*)?")
_NON_SPACE = re.compile(r"\S")
_MACRO = re.compile(r"[A-Z][A-Z0-9_]*")


class Site(NamedTuple):
    """One line that names the symbol: its kind (a definition kind such as
    function or class, or use), the line, and its scope (the class a
    definition belongs to; the function a use sits in)."""
    kind: str
    line: int
    scope: Optional[str]


def language_of(path: str) -> Optional[str]:
    suffix = PurePosixPath(path).suffix
    return "python" if suffix == ".py" else "c" if suffix in CODE else None


def is_test(path: str) -> bool:
    """Whether a path is a test file: under a tests directory, or named test_*, tst_*, *_test."""
    parts = PurePosixPath(path).parts
    return bool(TEST_DIRS.intersection(p.lower() for p in parts[:-1])
                or TEST_NAME.search(parts[-1].lower()))


def sites(text: str, path: str, name: str) -> Optional[List[Site]]:
    """Each line of the file that names the symbol outside comments and strings,
    by line, or None when a Python file does not parse."""
    return Parsed(text, path).sites(name)


class Parsed:
    """A file read once for the sites of many names."""

    def __init__(self, text: str, path: str):
        self.text, self.path = text, path
        self.c = None if language_of(path) == "python" else _CSites(text, path.endswith(".qml"))

    def sites(self, name: str) -> Optional[List[Site]]:
        if self.c is None:
            return _python_sites(self.text, name)
        return self.c.sites(name, PurePosixPath(self.path).stem)


def function_spans(text: str, path: str) -> List[Tuple[str, int, int]]:
    """(name, first line, last line) of each function in the file, its
    header lines included, a C++ name without its class; none when a Python
    file does not parse."""
    if language_of(path) == "python":
        try:
            tree = ast.parse(text)
        except (SyntaxError, ValueError):
            return []
        return sorted(((n.name, min([n.lineno] + [d.lineno for d in n.decorator_list]),
                        n.end_lineno) for n in ast.walk(tree)
                       if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef))),
                      key=lambda s: s[1])
    found = _CSites(text, path.endswith(".qml"))
    out = []
    for start, end, name, kind in found.scopes:
        if kind != "function" or " " in name:
            continue
        head = max(found.text.rfind(c, 0, start) for c in ";{}") + 1
        for line in found.text[head:start].split("\n"):
            if line.strip() and not line.lstrip().startswith("#"):
                break
            head += len(line) + 1
        head = _NON_SPACE.search(found.text, min(head, start)).start()
        out.append((name.rpartition("::")[2], found.line(head), found.line(end)))
    return sorted(out, key=lambda s: s[1])


def function_bodies(text: str) -> List[Tuple[str, int, int]]:
    """(name, opening brace, closing brace) offsets of each C or C++
    function body, the name with its class; comments and literals blanked."""
    return [(name, start, end) for start, end, name, kind in _CSites(text, False).scopes
            if kind == "function" and " " not in name]


def _python_sites(text: str, name: str) -> Optional[List[Site]]:
    try:
        tree = ast.parse(text)
        used = {t.start[0] for t in tokenize.generate_tokens(io.StringIO(text).readline)
                if t.type == tokenize.NAME and t.string == name}
    except (SyntaxError, ValueError, tokenize.TokenError):
        return None
    scopes, defs = [], {}

    def walk(node, qual: str, parent: str) -> None:
        for child in ast.iter_child_nodes(node):
            if isinstance(child, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
                is_class = isinstance(child, ast.ClassDef)
                inner = f"{qual}.{child.name}" if qual else child.name
                if child.name == name:
                    kind = "class" if is_class else "method" if parent == "class" else "function"
                    defs[child.lineno] = Site(kind, child.lineno, qual or None)
                scopes.append((child.lineno, child.end_lineno, inner))
                walk(child, inner, "class" if is_class else "function")
                continue
            if parent != "function" and isinstance(child, (ast.Assign, ast.AnnAssign)):
                targets = child.targets if isinstance(child, ast.Assign) else [child.target]
                if any(isinstance(t, ast.Name) and t.id == name for t in targets):
                    defs.setdefault(child.lineno, Site("variable", child.lineno, qual or None))
            walk(child, qual, parent)

    walk(tree, "", "module")
    out = list(defs.values()) + [Site("use", n, _innermost(scopes, n))
                                 for n in used if n not in defs]
    return sorted(out, key=lambda s: s.line)


def _innermost(scopes: List[Tuple[int, int, str]], line: int) -> Optional[str]:
    inside = [s for s in scopes if s[0] <= line <= s[1]]
    return max(inside, key=lambda s: s[0])[2] if inside else None


def blank(text: str) -> str:
    """text with comments and the insides of string and char literals turned
    to spaces, newlines kept, so offsets and line numbers still match."""
    out, i, n = list(text), 0, len(text)
    while i < n:
        two = text[i:i + 2]
        if two in ("//", "/*"):
            j = text.find("\n" if two == "//" else "*/", i + 2)
            j = n if j == -1 else j + (0 if two == "//" else 2)
        elif text[i] in "\"'":
            j = i + 1
            while j < n and text[j] not in (text[i], "\n"):
                j += 2 if text[j] == "\\" else 1
            i, j = i + 1, min(j, n)
        else:
            i += 1
            continue
        for k in range(i, j):
            if out[k] != "\n":
                out[k] = " "
        i = j + (1 if j < n and text[j] in "\"'" else 0)
    return "".join(out)


class _CSites:
    """A C, C++ or QML file blanked, with the offsets of its braces' scopes."""

    def __init__(self, text: str, qml: bool):
        self.text, self.qml = blank(text), qml
        self.starts = [0] + [m.end() for m in re.finditer("\n", self.text)]
        self.scopes = self._scopes()

    def line(self, offset: int) -> int:
        return bisect.bisect_right(self.starts, offset)

    def _scopes(self) -> List[Tuple[int, int, str, str]]:
        """(open, close, name, kind) of each class, namespace, enum and function body."""
        out, stack, last = [], [], 0
        for i, ch in enumerate(self.text):
            if ch == "{":
                stack.append((i, self._scope_of(self.text[last:i])))
            elif ch == "}" and stack:
                start, scope = stack.pop()
                if scope:
                    out.append((start, i, *scope))
            if ch in ";{}" or (ch == "\n" and (self.qml or self._directive(last, i))):
                last = i + 1
        return out

    def _directive(self, start: int, end: int) -> bool:
        return self.text[start:end].lstrip().startswith("#")

    def _scope_of(self, header: str) -> Optional[Tuple[str, str]]:
        head = " ".join(header.split())
        m = re.search(r"\b(class|struct|union|namespace|enum)\b([^()]*)\Z", head)
        if m:
            names = re.findall(r"[A-Za-z_]\w*", re.split(r"(?<!:):(?!:)", m.group(2))[0])
            names = [x for x in names if x not in ("class", "struct", "final")]
            return (names[-1] if names else "", m.group(1))
        if self.qml:
            m = (re.search(r"\bfunction\s+(\w+)\s*\(", head)
                 or re.search(r"\b(on\w+)\s*:\s*\Z", head))
            return (m.group(1), "function") if m else None
        if head.count("(") != head.count(")"):
            return None
        for m in _FUNC_HEAD.finditer(head):
            before = head[:m.start()]
            if before.count("(") != before.count(")"):
                continue
            close = _closing(head, m.end() - 1)
            if (close is not None and _FUNC_TAIL.fullmatch(head[close + 1:])
                    and "=" not in _flat(before)
                    and m.group(1).rpartition("::")[2] not in _CONTROL):
                macro = _MACRO.fullmatch(m.group(1))
                return (" ".join(head[m.start():close + 1].split())[:80] if macro
                        else m.group(1), "function")
        return None

    def _enclosing(self, offset: int, kinds: Tuple[str, ...]) -> Optional[Tuple[str, str]]:
        inside = [s for s in self.scopes if s[0] < offset < s[1] and s[3] in kinds]
        if not inside:
            return None
        best = max(inside, key=lambda s: s[0])
        return best[2], best[3]

    def _next(self, offset: int) -> str:
        """The first two characters after offset that are not white space."""
        m = _NON_SPACE.search(self.text, offset)
        return self.text[m.start():m.start() + 2] if m else ""

    def sites(self, name: str, stem: str) -> List[Site]:
        found = {}
        if self.qml and stem == name:
            found[1] = Site("component", 1, None)
        for m in re.finditer(rf"(?<![\w$]){re.escape(name)}(?![\w$])", self.text):
            line = self.line(m.start())
            prefix = self.text[self.starts[line - 1]:m.start()]
            kind, owner = self._kind(prefix, m.start(), m.end())
            if kind == "use":
                if line not in found:
                    found[line] = Site("use", line, self._user(m.start(), prefix))
            elif line not in found or found[line].kind == "use":
                found[line] = Site(kind, line, owner)
        return sorted(found.values(), key=lambda s: s.line)

    def _user(self, start: int, prefix: str) -> Optional[str]:
        """The function a use sits in, or in QML the handler whose binding holds it."""
        func = self._enclosing(start, ("function",))
        if func:
            return func[0]
        handler = re.match(r"\s*(on\w+)\s*:", prefix) if self.qml else None
        return handler.group(1) if handler else None

    def _kind(self, prefix: str, start: int, end: int) -> Tuple[str, Optional[str]]:
        after = self._next(end)
        if re.search(r"#\s*define\s+\Z", prefix):
            return "macro", None
        m = _AGGREGATE.search(prefix)
        if m and after[:1] in ("{", ":") and after != "::":
            return m.group(1), self._owner(prefix, start)
        if m and after[:1] == ";":
            return "forward", None
        if self.qml:
            kind = next((k for rx, k in _QML_DEF if rx.search(prefix)), None)
            return (kind, None) if kind else ("use", None)
        if (re.search(r"\busing\s+\Z", prefix) and after[:1] == "=") or (
                re.search(r"\btypedef\b", prefix) and after[:1] in (";", "[", ")")):
            return "alias", None
        if re.fullmatch(r"\s*}\s*", prefix) and after[:1] == ";":
            return "alias", None
        kind = self._declared(prefix, start, end, after)
        return (kind, self._owner(prefix, start)) if kind else ("use", None)

    def _owner(self, prefix: str, start: int) -> Optional[str]:
        m = re.search(r"((?:\w+::)*\w+)::~?\Z", prefix)
        if m:
            return m.group(1)
        scope = self._enclosing(start, ("class", "struct", "union", "namespace"))
        return scope[0] if scope and scope[0] else None

    def _declared(self, prefix: str, start: int, end: int, after: str) -> Optional[str]:
        """function, declaration, variable or enumerator when the name is
        declared here, else None. Nothing inside a function body counts."""
        if self._enclosing(start, ("function",)):
            return None
        if (self._enclosing(start, ("enum",)) and re.search(r"(?:^|[{,])\s*\Z", prefix)
                and after[:1] in (",", "=", "}", "") and after != "=="):
            return "enumerator"
        head = prefix.strip()
        words = re.findall(r"[A-Za-z_]\w*", head)
        typed = (bool(words) and bool(_TYPE_PREFIX.match(prefix)) and "<<" not in prefix
                 and not re.search(r"(?<!:):(?!:)", prefix)
                 and head.count("<") == head.count(">") and words[-1] not in _STOP_WORDS)
        if after[:1] == "(":
            ctor = not head and self._enclosing(start, ("class", "struct"))
            if not (typed or ctor or re.search(r"(?:^|\s)~\Z", prefix)):
                return None
            return _after_call(self.text, self.text.index("(", end))
        if typed and after[:1] in ("=", ";", "{", "[") and after != "==":
            return "variable"
        return None


def _flat(text: str) -> str:
    """text with its parenthesized groups taken out."""
    while True:
        flat = re.sub(r"\([^()]*\)", "", text)
        if flat == text:
            return flat
        text = flat


def _closing(text: str, open_paren: int) -> Optional[int]:
    depth = 0
    for i in range(open_paren, len(text)):
        depth += {"(": 1, ")": -1}.get(text[i], 0)
        if depth == 0:
            return i
    return None


def _after_call(text: str, open_paren: int) -> Optional[str]:
    """function when a body or an initializer list follows the parameters,
    declaration when a semicolon or = 0, = default or = delete does."""
    close = _closing(text, open_paren)
    if close is None:
        return None
    rest = text[close + 1:close + 400]
    nxt = rest[_AFTER_PARAMS.match(rest).end():][:2]
    if nxt[:1] == "{" or (nxt[:1] == ":" and nxt != "::"):
        return "function"
    if nxt[:1] in (";", "=") and nxt != "==":
        return "declaration"
    return None
