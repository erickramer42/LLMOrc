"""The user-facing strings in a project's source files (lanes.json prose.ui_sources), by file, and the prose rules over those a range adds."""

import ast
import re
from typing import Dict, List, NamedTuple, Optional, Set

from agent_tools import prose_tells
from agent_tools.prose_check import Hit

KINDS = ("cpp", "qml", "python")
ESCAPES = {"n": " ", "t": " ", "r": "", "0": "", "a": "", "b": "", "f": "", "v": ""}
SKIP_HISTORY = ("history",)
CPP_STRING = re.compile(r'"((?:[^"\\\n]|\\.)*)"')
CPP_SKIP = re.compile(r"//[^\n]*|/\*.*?\*/|\s+", re.DOTALL)
CPP_OTHER = re.compile(r"'(?:[^'\\\n]|\\.)*'|R\"([^(\s]*)\(|//[^\n]*|/\*.*?\*/|[^\"'/R]+|.", re.DOTALL)
INCLUDE = re.compile(r"[ \t]*#[ \t]*(?:include|import|pragma|line)\b")
QML_CALL = re.compile(r"\bqsTr\(\s*")
QML_PART = re.compile(r"\"((?:[^\"\\\n]|\\.)*)\"|'((?:[^'\\\n]|\\.)*)'")
QML_JOIN = re.compile(r"\s*\+\s*")
LEGAL_RULES = [(r"\bhereby\b", "legalese: hereby"),
               (r"\byou (?:acknowledge|agree|understand) that\b", "legalese: you acknowledge that")]
LEGAL_FIX = "say what happens in plain words; drop the contract phrasing"
CPP_ROW = re.compile(r"\{\s*([A-Za-z_][\w:]*)\s*,")
QML_ID = re.compile(r"\bid\s*:\s*([A-Za-z_]\w*)")
QML_DISAMBIGUATION = re.compile(r"\s*,\s*(?:\"((?:[^\"\\\n]|\\.)*)\"|'((?:[^'\\\n]|\\.)*)')")
ESCAPE = re.compile(r"\\(u[0-9a-fA-F]{4}|x[0-9a-fA-F]{2}|.)", re.DOTALL)


class Copy(NamedTuple):
    path: str
    line: int
    end: int
    text: str
    key: str = ""


def problem(sources) -> str:
    """Why a prose.ui_sources value cannot be used, or an empty string."""
    if not isinstance(sources, list) or not sources:
        return "ui_sources is a non-empty list of {glob, kind}"
    for item in sources:
        ok = isinstance(item, dict) and set(item) == {"glob", "kind"} and isinstance(item["glob"], str) \
            and bool(item["glob"].strip()) and item["kind"] in KINDS
        if not ok:
            return f"each ui_sources item is {{\"glob\": a path glob, \"kind\": one of {', '.join(KINDS)}}}"
    return ""


def _unescape(raw: str) -> str:
    def one(m: "re.Match") -> str:
        code = m.group(1)
        if code[0] in "ux" and len(code) > 1:
            return chr(int(code[1:], 16))
        return ESCAPES.get(code, code)
    return ESCAPE.sub(one, raw)


def _line(text: str, at: int) -> int:
    return text.count("\n", 0, at) + 1


def _row_key(text: str, at: int) -> str:
    """The identifier opening the braced row that holds offset `at` (`{ID, ...}`), or an empty string outside a row."""
    brace = max(text.rfind("{", 0, at), text.rfind("}", 0, at))
    m = CPP_ROW.match(text, brace) if brace >= 0 and text[brace] == "{" else None
    return m.group(1) if m else ""


def _qml_key(text: str, call: "re.Match", end: int) -> str:
    """The qsTr disambiguation string when given, else the nearest `id:` above the call."""
    dis = QML_DISAMBIGUATION.match(text, end)
    if dis:
        return dis.group(1) if dis.group(1) is not None else dis.group(2)
    ids = QML_ID.findall(text, 0, call.start())
    return ids[-1] if ids else ""


def cpp_strings(path: str, text: str) -> List[Copy]:
    """String literals outside comments, character literals and raw strings; adjacent literals join into one, keyed by their table row id."""
    out: List[Copy] = []
    at, size = 0, len(text)
    while at < size:
        m = CPP_STRING.match(text, at)
        if not m:
            o = CPP_OTHER.match(text, at)
            raw = o.group(1) if o and o.group(1) is not None else None
            if raw is not None:
                close = text.find(")" + raw + '"', o.end())
                at = size if close < 0 else close + len(raw) + 2
            else:
                at = o.end() if o else at + 1
            continue
        first, parts, end = at, [m.group(1)], m.end()
        while True:
            gap = end
            while True:
                s = CPP_SKIP.match(text, gap)
                if not s or s.end() == gap:
                    break
                gap = s.end()
            nxt = CPP_STRING.match(text, gap)
            if not nxt:
                break
            parts.append(nxt.group(1))
            end = nxt.end()
        if not INCLUDE.match(text, text.rfind(chr(10), 0, first) + 1):
            out.append(Copy(path, _line(text, first), _line(text, end - 1), _unescape("".join(parts)), _row_key(text, first)))
        at = end
    return out


def qml_strings(path: str, text: str) -> List[Copy]:
    """The text of each qsTr(...) call; literals joined with + are one string, keyed by the disambiguation or the nearest id."""
    out: List[Copy] = []
    for call in QML_CALL.finditer(text):
        part = QML_PART.match(text, call.end())
        pieces, end = [], call.end()
        while part:
            pieces.append(part.group(1) if part.group(1) is not None else part.group(2))
            end = part.end()
            joint = QML_JOIN.match(text, end)
            part = QML_PART.match(text, joint.end()) if joint else None
        if pieces:
            out.append(Copy(path, _line(text, call.start()), _line(text, end - 1), _unescape("".join(pieces)),
                        _qml_key(text, call, end)))
    return out


def python_strings(path: str, text: str) -> List[Copy]:
    """Every string constant that is not a docstring; a source that does not parse holds none."""
    try:
        tree = ast.parse(text)
    except (SyntaxError, ValueError):
        return []
    docs = {id(node.body[0].value) for node in ast.walk(tree)
            if isinstance(node, (ast.Module, ast.ClassDef, ast.FunctionDef, ast.AsyncFunctionDef))
            and node.body and isinstance(node.body[0], ast.Expr)}
    return [Copy(path, n.lineno, n.end_lineno or n.lineno, n.value) for n in ast.walk(tree)
            if isinstance(n, ast.Constant) and isinstance(n.value, str) and id(n) not in docs and n.value.strip()]


EXTRACT = {"cpp": cpp_strings, "qml": qml_strings, "python": python_strings}


def glob_re(glob: str) -> "re.Pattern":
    """`*` stays inside one folder, `**` crosses folders."""
    body = re.escape(glob.replace("\\", "/")).replace(r"\*\*", "\0").replace(r"\*", "[^/]*").replace("\0", ".*")
    return re.compile(body.replace(r"\?", "[^/]") + r"\Z")


def kind_of(path: str, sources: List[dict]) -> Optional[str]:
    p = prose_tells.norm(path)
    return next((s["kind"] for s in sources if glob_re(s["glob"]).match(p)), None)


def by_file(texts: Dict[str, str], sources: List[dict]) -> Dict[str, List[Copy]]:
    """Each source file's strings, files in path order, each file's strings in line order."""
    out: Dict[str, List[Copy]] = {}
    for path in sorted(texts):
        kind = kind_of(path, sources)
        if kind:
            out[path] = sorted(EXTRACT[kind](path, texts[path]), key=lambda c: (c.line, c.end))
    return out


def hits(copies: Dict[str, List[Copy]], added: Dict[str, Set[int]], extra: prose_tells.Extra) -> List[Hit]:
    """The prose rules over each string that touches a line the range adds, as path:line findings."""
    rules = [r for r in prose_tells.compiled(prose_tells.REVIEW_LABELS + prose_tells.SLOP + LEGAL_RULES) + list(extra.rules)
             if not r[1].startswith(SKIP_HISTORY)]
    out: List[Hit] = []
    for path, found in copies.items():
        lines = added.get(path, set())
        for c in found:
            if not lines.intersection(range(c.line, c.end + 1)):
                continue
            seen = prose_tells._unique(prose_tells.line_checks(c.text, c.text, rules, allow=extra.allow))
            for rule, text in seen:
                f = prose_tells._finding(extra, c.line, rule, text)
                out.append(Hit(path, f.line, f.rule, f.text, LEGAL_FIX if rule.startswith("legalese") else f.fix))
    return out
