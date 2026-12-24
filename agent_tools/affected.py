"""The tests a git range's changed files name, read from git objects: Testing headers, CMake add_test lines and the changed test files."""

import posixpath
import re
from pathlib import PurePosixPath
from typing import Dict, List, NamedTuple, Optional, Tuple

from agent_tools import stale_pins, where
from agent_tools.logtext import shorten

HEADER_LINES = 40
HEADER_CHARS = 90
MARK = r"(?://+|#+|\*|--|;+)"
HEADER = re.compile(rf"^\s*{MARK}\s*Testing:\s*(.*)$")
CONTINUED = re.compile(rf"^\s*{MARK}\s{{2,}}(\S.*)$")
CTEST_NAME = re.compile(r"(?<![\w.])([A-Z][A-Za-z0-9_]*Test)(?:\.([A-Za-z0-9_*]+))?")
BARE_STEM = re.compile(r"(?<![\w.(])(test_\w+|\w+_test)\b")
TEST_MACRO = re.compile(r"^\s*(?:TYPED_)?TEST(?:_F|_P)?\s*\(\s*(\w+)\s*,", re.M)
ADD_TEST = re.compile(r"\badd_test\s*\(", re.I)
SOURCE_DIR = re.compile(r"\$\{(CMAKE_SOURCE_DIR|PROJECT_SOURCE_DIR|CMAKE_CURRENT_SOURCE_DIR"
                        r"|CMAKE_CURRENT_LIST_DIR)\}/([^\s)\"]+)")
CMAKE_VAR = re.compile(r"\$\{[^}]*\}")
CPP = (".c", ".cc", ".cpp", ".cxx", ".h", ".hh", ".hpp", ".hxx", ".inc")


class AffectedError(Exception):
    """A repository, commit or range that cannot be read; the message says why."""


class Cite(NamedTuple):
    """A ctest name as written (Suite, Suite.case, Suite.case*) or a pytest node id."""
    name: str
    pytest: bool


class FileMap(NamedTuple):
    path: str
    status: str
    cites: List[Cite]
    how: List[str]
    header: Optional[str]


class Answer(NamedTuple):
    base: str
    head: str
    files: List[FileMap]
    ctest: List[str]
    pytest: List[str]
    unregistered: Dict[str, List[str]]
    stale: stale_pins.Stale = stale_pins.NONE


def _run(repo: str, args: List[str]) -> str:
    out = where._git(repo, args)
    if out.returncode != 0:
        detail = out.stderr.decode("utf-8", "replace").strip()
        raise AffectedError(f"git {args[0]} failed" + (f": {detail}" if detail else ""))
    return out.stdout.decode("utf-8", "replace")


def resolve_range(repo: str, spec: str) -> Tuple[str, str]:
    """(base, head) commit ids of A..B, or of A...B from their merge base."""
    three = "..." in spec
    parts = spec.split("..." if three else "..")
    if len(parts) != 2:
        raise AffectedError(f"not a range: {spec!r} (base..head or base...head)")
    try:
        base, head = (where.resolve(repo, p or "HEAD") for p in parts)
    except where.WhereError as exc:
        raise AffectedError(str(exc)) from None
    if three:
        base = _run(repo, ["merge-base", base, head]).strip()
    return base, head


def changed(repo: str, base: str, head: str) -> List[Tuple[str, str]]:
    """(status letter, path) of each file the range changes; a rename is a delete and an add."""
    raw = _run(repo, ["diff", "--name-status", "--no-renames", "-z", base, head]).split("\0")
    fields = [f for f in raw if f]
    return [(fields[i][0], fields[i + 1]) for i in range(0, len(fields) - 1, 2)]


def _texts(repo: str, commit: str, paths: List[str]) -> Dict[str, str]:
    if not paths:
        return {}
    try:
        return where._blobs(repo, commit, paths)
    except where.WhereError as exc:
        raise AffectedError(str(exc)) from None


def header(text: str) -> Optional[str]:
    """The Testing: header in a file's first lines, its continuation lines joined; None without one."""
    lines = text.splitlines()[:HEADER_LINES]
    for index, line in enumerate(lines):
        found = HEADER.match(line)
        if not found:
            continue
        parts = [found.group(1).strip()]
        for more in lines[index + 1:]:
            cont = CONTINUED.match(more)
            if not cont:
                break
            parts.append(cont.group(1).strip())
        return " ".join(p for p in parts if p)
    return None


def stated(text: str, stems: Dict[str, List[str]]) -> List[Cite]:
    """The test names a Testing header states: Suite.<python test file stem> and, beside one,
    a bare stem are pytest files; any other Suite or Suite.case is a ctest name."""
    cites: List[Cite] = []
    python = False
    for found in CTEST_NAME.finditer(text):
        suite, case = found.groups()
        if case in stems:
            cites += [Cite(node, True) for node in stems[case]]
            python = True
        else:
            cites.append(Cite(f"{suite}.{case}" if case else suite, False))
    if python:
        for found in BARE_STEM.finditer(text):
            cites += [Cite(node, True) for node in stems.get(found.group(1), [])]
    return list(dict.fromkeys(cites))


def is_python_test(path: str) -> bool:
    name = PurePosixPath(path).name
    return name.endswith(".py") and (name.startswith("test_") or name.endswith("_test.py"))


def python_stems(paths: List[str]) -> Dict[str, List[str]]:
    stems: Dict[str, List[str]] = {}
    for path in paths:
        if is_python_test(path):
            stems.setdefault(PurePosixPath(path).stem, []).append(path)
    return stems


def _call_body(text: str, start: int) -> str:
    """The arguments of the call whose open paren is just before start."""
    depth, at = 1, start
    while at < len(text) and depth:
        depth += {"(": 1, ")": -1}.get(text[at], 0)
        at += 1
    return text[start:at - 1]


def registrations(cmake_path: str, text: str) -> List[Tuple[str, List[str]]]:
    """Each add_test in a CMake file: its name (a ${...} part read as *) and the
    repository paths its command names under a source-directory variable."""
    folder = PurePosixPath(cmake_path).parent
    out = []
    for found in ADD_TEST.finditer(text):
        body = _call_body(text, found.end())
        words = body.split()
        if len(words) < 2:
            continue
        name = words[1] if words[0] == "NAME" else words[0]
        paths = []
        for var, rel in SOURCE_DIR.findall(body):
            if "${" in rel:
                continue
            root = folder if var.startswith("CMAKE_CURRENT") else PurePosixPath()
            path = posixpath.normpath(str(root / rel))
            if not path.startswith(".."):
                paths.append(path)
        out.append((CMAKE_VAR.sub("*", name), paths))
    return out


def _tracked(repo: str, head: str) -> List[str]:
    return [p for p in _run(repo, ["ls-tree", "-r", "-z", "--name-only", head]).split("\0") if p]


def _macro_suites(repo: str, head: str) -> set:
    specs = [f"*{ext}" for ext in CPP]
    out = where._git(repo, ["grep", "-h", "-I", "-E", r"^\s*(TYPED_)?TEST(_F|_P)?\s*\(",
                            head, "--", *specs])
    if out.returncode not in (0, 1):
        raise AffectedError(f"git grep failed: {out.stderr.decode('utf-8', 'replace').strip()}")
    return set(TEST_MACRO.findall(out.stdout.decode("utf-8", "replace")))


class Registry(NamedTuple):
    """What the head's build files and test sources register: names by path, and known suites."""
    by_path: Dict[str, List[str]]
    suites: set
    stems: Dict[str, List[str]]


def registry(repo: str, head: str) -> Registry:
    tracked = _tracked(repo, head)
    cmake = [p for p in tracked
             if PurePosixPath(p).name == "CMakeLists.txt" or p.endswith(".cmake")]
    by_path: Dict[str, List[str]] = {}
    suites = _macro_suites(repo, head)
    for path, text in _texts(repo, head, cmake).items():
        for name, paths in registrations(path, text):
            suite = name.split(".", 1)[0]
            if "*" not in suite:
                suites.add(suite)
            for target in paths:
                by_path.setdefault(target, []).append(name)
    return Registry(by_path, suites, python_stems(tracked))


def _own_tests(path: str, text: str) -> Tuple[List[Cite], List[str]]:
    """What a changed test file runs itself: a pytest file, a conftest's folder, its TEST suites."""
    name = PurePosixPath(path).name
    if is_python_test(path):
        return [Cite(path, True)], ["a pytest file"]
    if name == "conftest.py":
        return [Cite(str(PurePosixPath(path).parent), True)], ["a conftest"]
    if path.endswith(CPP):
        suites = list(dict.fromkeys(TEST_MACRO.findall(text)))
        if suites:
            return [Cite(s, False) for s in suites], ["its TEST macros"]
    return [], []


def map_file(path: str, status: str, text: str, reg: Registry) -> FileMap:
    cites: List[Cite] = []
    how: List[str] = []
    stated_header = header(text)
    if stated_header:
        named = stated(stated_header, reg.stems)
        cites += named
        how += ["Testing header"] if named else []
    named = [Cite(n, False) for n in reg.by_path.get(path, []) if not n.startswith("*")]
    cites += named
    how += ["add_test"] if named else []
    if status != "D":
        own, why = _own_tests(path, text)
        cites += own
        how += why
    return FileMap(path, status, list(dict.fromkeys(cites)), how, stated_header)


def find(repo: str, spec: str) -> Answer:
    """Each file the range changes, with the tests its head (a deleted file: its base) names."""
    base, head = resolve_range(repo, spec)
    changes = changed(repo, base, head)
    reg = registry(repo, head) if changes else Registry({}, set(), {})
    texts = _texts(repo, head, [p for s, p in changes if s != "D"])
    texts.update(_texts(repo, base, [p for s, p in changes if s == "D"]))
    files = [map_file(p, s, texts[p], reg) for s, p in changes]
    ctest = list(dict.fromkeys(c.name for f in files for c in f.cites if not c.pytest))
    pytest = list(dict.fromkeys(c.name for f in files for c in f.cites if c.pytest))
    unregistered: Dict[str, List[str]] = {}
    for f in files:
        for c in f.cites:
            suite = c.name.split(".", 1)[0]
            if not c.pytest and suite not in reg.suites:
                unregistered.setdefault(suite, []).append(f.path)
    return Answer(base, head, files, ctest, pytest,
                  {k: list(dict.fromkeys(v)) for k, v in unregistered.items()}, _stale(repo, base, head))


def _stale(repo: str, base: str, head: str) -> stale_pins.Stale:
    def git(args: List[str]) -> Tuple[int, str]:
        try:
            out = where._git(repo, args)
        except where.WhereError:
            return 1, ""
        return out.returncode, out.stdout.decode("utf-8", "replace")
    return stale_pins.find(git, base, head)


def _pattern(name: str) -> Tuple[str, bool]:
    """A ctest name as a regex and whether it is a prefix: Suite -> Suite\\., Suite.a* -> Suite\\.a."""
    if "." not in name:
        name += ".*"
    exact = not name.endswith("*")
    body = ".*".join(re.escape(piece) for piece in name.rstrip("*").split("*"))
    return body + ("$" if exact else ""), not exact


def ctest_regex(names: List[str]) -> str:
    """One ctest -R pattern for the names, each anchored, a name another one's prefix covers left out."""
    patterns = dict.fromkeys(_pattern(n) for n in names)
    prefixes = [body for body, prefix in patterns if prefix and ".*" not in body]
    kept = sorted(body for body, _ in patterns
                  if not any(body != p and body.startswith(p) for p in prefixes))
    if not kept:
        return ""
    return "^" + kept[0] if len(kept) == 1 else "^(" + "|".join(kept) + ")"


def unmapped(answer: Answer) -> List[FileMap]:
    return [f for f in answer.files if not f.cites]


def _names(f: FileMap) -> str:
    return ", ".join(c.name for c in f.cites)


def _list_line(title: str, items: List[str], limit: int = 300) -> str:
    line = title + ", ".join(items)
    if len(line) <= limit:
        return line
    shown, used = [], len(title)
    for item in items:
        if used + len(item) + 2 > limit - 12:
            break
        shown.append(item)
        used += len(item) + 2
    return title + ", ".join(shown) + f", +{len(items) - len(shown)} more"


def describe(answer: Answer) -> Tuple[List[str], List[str]]:
    """(head lines always printed, per-file lines printed while they fit)."""
    span = f"{answer.base[:12]}..{answer.head[:12]}"
    if not answer.files:
        return [f"affected {span}: no files changed"], []
    none = unmapped(answer)
    regex = ctest_regex(answer.ctest)
    head = [f"affected {span}: {len(answer.files)} files changed, "
            f"{len(answer.files) - len(none)} name tests, {len(none)} name none",
            f"ctest -R '{regex}'" if regex else "ctest: no ctest names",
            "pytest " + " ".join(answer.pytest) if answer.pytest else "pytest: no pytest files"]
    if answer.unregistered:
        head.append(_list_line("named, but no TEST macro or add_test registers the suite: ", [
            f"{suite} ({', '.join(paths[:2])})" for suite, paths in answer.unregistered.items()]))
    if answer.stale.unread:
        head.append(stale_pins.NOT_READ)
    elif answer.stale.hits:
        head.append(_list_line("old literal still in a test: ", [
            f"{h.path}:{h.line} {h.literal!r}" for h in answer.stale.hits]))
    if none:
        head.append(_list_line("no test named for: ", [f.path for f in none]))
    body = [f"  {f.path}: Testing: {shorten(f.header, HEADER_CHARS)}" for f in none if f.header]
    body += [f"  {f.path}: {_names(f)} ({', '.join(f.how)})" for f in answer.files if f.cites]
    return head, body


def as_json(answer: Answer) -> dict:
    return {"base": answer.base, "head": answer.head,
            "ctest_regex": ctest_regex(answer.ctest), "ctest": answer.ctest,
            "pytest": answer.pytest, "unregistered": answer.unregistered,
            "stale_pins": [h._asdict() for h in answer.stale.hits], "stale_pins_unread": answer.stale.unread,
            "files": [{"path": f.path, "status": f.status,
                       "ctest": [c.name for c in f.cites if not c.pytest],
                       "pytest": [c.name for c in f.cites if c.pytest],
                       "how": f.how, "header": f.header} for f in answer.files]}
