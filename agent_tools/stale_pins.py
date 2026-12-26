"""The literals a range removes (message text, numbers, constant names), grepped across every test file of the head tree; one the tree's other sources still hold is live, not stale."""

import re
from typing import Callable, Dict, List, NamedTuple, Tuple

Git = Callable[[List[str]], Tuple[int, str]]

TEST_PATHS = tuple(f":(glob){p}" for p in ("**/test/**", "**/tests/**", "**/tests_*/**", "**/test_*", "**/*_test.*",
                                           "**/*_tests.*", "**/*Test.*", "**/*Tests.*"))
SKIP_PATHS = ("docs/", "changelog.d/")
SKIP_SUFFIXES = (".md", ".txt", ".rst")
SOURCE_PATHS = (".", *(f":(exclude,glob){p}" for p in ("**/test/**", "**/tests/**", "**/tests_*/**", "**/test_*", "**/*_test.*",
                                                      "**/*_tests.*", "**/*Test.*", "**/*Tests.*", "docs/**", "changelog.d/**",
                                                      "**/*.md", "**/*.txt", "**/*.rst")))
INDEXED = re.compile(r"\b[A-Za-z]\w*_\d+\b")
STRING = re.compile(r'"((?:[^"\\\n]|\\.)*)"')
SINGLE = re.compile(r"'((?:[^'\\\n]|\\.)*)'")
NUMBER = re.compile(r"(?<![\w.])(0[xX][0-9A-Fa-f]{3,}|[0-9]{4,})(?!\w)")
CODE_NAME = re.compile(r"\b[A-Z][A-Z0-9]*_[A-Z0-9_]{3,}\b")
WORD = re.compile(r"\w+")
NUMERIC = re.compile(r"\d+|0[xX]\w+")
MIN_TEXT = 12
MAX_LITERALS = 40
MAX_HITS = 5
LINE_CHARS = 120


class Hit(NamedTuple):
    literal: str
    path: str
    line: int
    text: str


class Stale(NamedTuple):
    hits: List[Hit]
    more: Dict[str, int]
    common: Dict[str, int]
    renames: Dict[str, str] = {}
    unread: bool = False


NONE = Stale([], {}, {})
UNREAD = Stale([], {}, {}, unread=True)
NOT_READ = "stale pins not read: git diff failed, so no test line was checked"


def line_literals(line: str, path: str) -> List[str]:
    """The strings, numbers of four digits or more and SCREAMING_CASE names on one changed line."""
    texts = [m.group(1) for m in STRING.finditer(line)]
    if path.endswith(".py"):
        texts += [m.group(1) for m in SINGLE.finditer(STRING.sub('""', line))]
    texts = [t for t in texts if len(t) >= MIN_TEXT and re.search("[A-Za-z]", t)]
    return texts + NUMBER.findall(line) + CODE_NAME.findall(line)


def _skipped(path: str) -> bool:
    return path.startswith(SKIP_PATHS) or path.endswith(SKIP_SUFFIXES)


def removed_literals(diff: str) -> List[str]:
    """Literals on removed lines that no added line of the diff holds, in the order they were removed."""
    removed: Dict[str, None] = {}
    added: set = set()
    path, header, old = "", False, ""
    for line in diff.splitlines():
        if line.startswith("diff --git "):
            path, header, old = "", True, ""
        elif header and line.startswith("--- "):
            old = line[4:].removeprefix("a/")
        elif header and line.startswith("+++ "):
            path = old if line.endswith("/dev/null") else line[4:].removeprefix("b/")
        elif line.startswith("@@"):
            header = False
        elif not header and path and not _skipped(path) and line[:1] in "+-":
            for lit in line_literals(line[1:], path):
                if line[0] == "-":
                    removed.setdefault(lit)
                else:
                    added.add(lit)
    return [lit for lit in removed if lit not in added]


def indexed(text: str) -> bool:
    """True when the text names an indexed identifier (connectRow_1): the next index is another row, not a rename."""
    return INDEXED.search(text) is not None


def _pair(old: str, new: str) -> Tuple[str, str]:
    """(old, new): the one string literal two lines differ in, when the rest of the line is the same; else ("", "")."""
    was, now = STRING.findall(old), STRING.findall(new)
    changed = [(a, b) for a, b in zip(was, now) if a != b]
    if len(was) != len(now) or len(changed) != 1 or STRING.sub('""', old) != STRING.sub('""', new):
        return "", ""
    a, b = changed[0]
    return (a, b) if len(a.strip()) >= MIN_TEXT and re.search("[A-Za-z]", a) else ("", "")


def renamed_literals(diff: str) -> Dict[str, str]:
    """Each string a hunk replaces one for one on a same-shaped line, old to new; a string with two new forms is left out."""
    out: Dict[str, str] = {}
    clash: set = set()
    path, header, old = "", False, ""
    gone: List[str] = []
    came: List[str] = []

    def close() -> None:
        if path and not _skipped(path) and len(gone) == len(came):
            for a, b in (_pair(x, y) for x, y in zip(gone, came)):
                if a and out.setdefault(a, b) != b:
                    clash.add(a)
        gone.clear()
        came.clear()

    for line in diff.splitlines():
        if line.startswith("diff --git ") or line.startswith("@@"):
            close()
        if line.startswith("diff --git "):
            path, header, old = "", True, ""
        elif header and line.startswith("--- "):
            old = line[4:].removeprefix("a/")
        elif header and line.startswith("+++ "):
            path = old if line.endswith("/dev/null") else line[4:].removeprefix("b/")
        elif line.startswith("@@"):
            header = False
        elif not header and line[:1] == "-":
            gone.append(line[1:])
        elif not header and line[:1] == "+":
            came.append(line[1:])
    close()
    return {a: b for a, b in out.items() if a not in clash and a != b and not indexed(a)}


def _grep(git: Git, head: str, literal: str) -> List[Hit]:
    word = ["-w"] if WORD.fullmatch(literal) else []
    code, out = git(["grep", "-n", "-I", "-F", "--no-color", *word, "-e", literal, head, "--", *TEST_PATHS])
    if code != 0:
        return []
    hits = []
    for row in out.splitlines():
        parts = row.removeprefix(f"{head}:").split(":", 2)
        if len(parts) == 3 and parts[1].isdigit():
            hits.append(Hit(literal, parts[0], int(parts[1]), parts[2].strip()[:LINE_CHARS]))
    return hits


def live(git: Git, head: str, literal: str) -> bool:
    """True when a source file of head that is no test, doc or changelog still holds the literal."""
    word = ["-w"] if WORD.fullmatch(literal) else []
    code, _ = git(["grep", "-q", "-I", "-F", *word, "-e", literal, head, "--", *SOURCE_PATHS])
    return code == 0


def find(git: Git, base: str, head: str) -> Stale:
    """Each old literal of base..head found in a test file of head and in no other source of head, at most MAX_HITS
    lines per literal; a number more than MAX_HITS lines hold is too common to name a pin and is counted instead.
    A rename is carried only for a literal whose every line is listed."""
    code, diff = git(["diff", "-U0", "--no-renames", "--no-color", base, head])
    if code != 0:
        return UNREAD
    hits: List[Hit] = []
    more: Dict[str, int] = {}
    common: Dict[str, int] = {}
    seen: set = set()
    for literal in removed_literals(diff)[:MAX_LITERALS]:
        found = _grep(git, head, literal)
        if found and live(git, head, literal):
            continue
        if NUMERIC.fullmatch(literal) and len(found) > MAX_HITS:
            common[literal] = len(found)
            continue
        fresh = [h for h in found if (h.path, h.line) not in seen]
        seen.update((h.path, h.line) for h in fresh)
        hits += fresh[:MAX_HITS]
        if len(fresh) > MAX_HITS:
            more[literal] = len(fresh) - MAX_HITS
    pinned = {h.literal for h in hits} - more.keys()
    return Stale(hits, more, common, {a: b for a, b in renamed_literals(diff).items() if a in pinned})


def describe(stale: Stale) -> List[str]:
    """A line per finding; one NOT_READ line when the range was never read, so an empty list means none found."""
    if stale.unread:
        return [NOT_READ]
    lines = [f"{h.path}:{h.line}: old {h.literal!r} is still here: {h.text}" for h in stale.hits]
    lines += [f"+{n} more test lines hold old {lit!r}" for lit, n in stale.more.items()]
    lines += [f"{lit}: {n} test lines hold it, too common to list" for lit, n in stale.common.items()]
    return lines
