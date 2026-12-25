"""The test cases a range deletes and the assertions it loosens, read from the diff's removed and added lines; no model."""

import re
from typing import Callable, Dict, List, NamedTuple, Optional, Set, Tuple

from agent_tools.stale_pins import SKIP_SUFFIXES, TEST_PATHS

Git = Callable[[List[str]], Tuple[int, str]]

HUNK = re.compile(r"^@@ -(\d+)(?:,\d+)? \+(\d+)(?:,\d+)? @@")
CPP_CASE = re.compile(r"^\s*(?:TEST|TEST_F|TEST_P)\s*\(\s*(\w+)\s*,\s*(\w+)\s*\)")
PY_CASE = re.compile(r"^\s*(?:async\s+)?def\s+(test_\w*)\s*\(")
ASSERTION = re.compile(r"\b(?:EXPECT|ASSERT)_\w+\s*\(|\bself\.assert\w*\s*\(|(?<![\w.])assert\b(?!\w)")
COMMENT = re.compile(r"^\s*(?:#|//|\*|/\*)")
EQUALITY = re.compile(r"\b(?:EXPECT|ASSERT)_(?:EQ|STREQ)\s*\(|\bself\.assert(?:Equal|Is)\s*\(")
INEQUALITY = re.compile(r"\b(?:EXPECT|ASSERT)_(?:NE|STRNE)\s*\(|\bself\.assert(?:NotEqual|IsNot)\s*\(")
TRIVIAL = re.compile(r"\b(?:EXPECT|ASSERT)_TRUE\s*\(\s*(?:true|1)\s*\)|\b(?:EXPECT|ASSERT)_FALSE\s*\(\s*(?:false|0)\s*\)"
                     r"|\bself\.assertTrue\s*\(\s*True\s*\)|\bself\.assertFalse\s*\(\s*False\s*\)|^\s*assert\s+True\b")
SKIPPED = re.compile(r"\bDISABLED_|\bGTEST_SKIP\b|@(?:unittest\.)?skip\w*|@pytest\.mark\.(?:skip|xfail)\w*"
                     r"|\bpytest\.skip\s*\(|\.skipTest\s*\(")
TOLERANCE = re.compile(r"toler|timeout|epsilon|\beps\b|delta|near|abs_err|rel_err|deadline|wait", re.IGNORECASE)
NUMBER = re.compile(r"(?<![\w.])\d+(?:\.\d+)?(?:[eE][-+]?\d+)?")
PRUNED = re.compile(r"^Tests-pruned:[ \t]*(\S.*?)[ \t]*$", re.MULTILINE)
FIX = "restore it, or add a Tests-pruned trailer saying why"
TEXT_CHARS = 70
MAX_LINES = 12


class Weakened(NamedTuple):
    path: str
    line: int
    what: str


class Hunk(NamedTuple):
    path: str
    old: int
    new: int
    removed: List[str]
    added: List[str]


def _is_python(path: str) -> bool:
    return path.endswith(".py")


def hunks(diff: str) -> List[Hunk]:
    """The changed hunks of a -U0 diff by file, docs and data files left out."""
    out: List[Hunk] = []
    path, header, old, current = "", False, "", None
    for line in diff.splitlines():
        if line.startswith("diff --git "):
            path, header, old, current = "", True, "", None
        elif header and line.startswith("--- "):
            old = line[4:].removeprefix("a/")
        elif header and line.startswith("+++ "):
            path = old if line.endswith("/dev/null") else line[4:].removeprefix("b/")
        elif line.startswith("@@"):
            header = False
            at = HUNK.match(line)
            current = Hunk(path, int(at.group(1)), int(at.group(2)), [], []) if at and path else None
            if current and not path.endswith(SKIP_SUFFIXES):
                out.append(current)
            else:
                current = None
        elif not header and current and line[:1] in "+-":
            (current.removed if line[0] == "-" else current.added).append(line[1:])
    return out


def _case(path: str, line: str) -> str:
    """The test case a line declares, as 'Suite.Name' or 'name'; '' when none."""
    if _is_python(path):
        found = PY_CASE.match(line)
        return found.group(1) if found else ""
    found = CPP_CASE.match(line)
    return f"{found.group(1)}.{found.group(2)}" if found else ""


def _cases(h: Hunk, lines: List[str]) -> List[str]:
    return [c for c in (_case(h.path, ln) for ln in lines) if c]


def _renamed(h: Hunk) -> int:
    """How many declarations the hunk renames: its added ones pair off with its removed ones when no other
    removed line goes missing from the added lines."""
    gone = [ln.strip() for ln in h.removed if ln.strip() and not _case(h.path, ln)]
    kept = {ln.strip() for ln in h.added}
    if any(ln not in kept for ln in gone):
        return 0
    return len([c for c in _cases(h, h.added) if c not in set(_cases(h, h.removed))])


def removed_cases(found: List[Hunk]) -> List[Weakened]:
    """Each declaration a hunk removes that no hunk of the range adds back by name and no rename accounts for."""
    added = {c for h in found for c in _cases(h, h.added)}
    out: List[Weakened] = []
    for h in found:
        skip = _renamed(h)
        for number, line in enumerate(h.removed):
            case = _case(h.path, line)
            if not case or case in added:
                continue
            if skip > 0:
                skip -= 1
                continue
            out.append(Weakened(h.path, h.old + number, f"test case {case} was removed (line in the base)"))
    return out


def _count(lines: List[str]) -> int:
    return sum(len(ASSERTION.findall(ln)) for ln in lines if not COMMENT.match(ln))


def _moved(found: List[Hunk]) -> Set[int]:
    """Indexes of hunks whose declaration a different hunk adds back or removes, a moved case."""
    where: Dict[str, Set[int]] = {}
    for i, h in enumerate(found):
        for c in set(_cases(h, h.removed)) | set(_cases(h, h.added)):
            where.setdefault(c, set()).add(i)
    return {i for hits in where.values() if len(hits) > 1 for i in hits}


def fewer_assertions(found: List[Hunk]) -> List[Weakened]:
    """Each file whose changed lines hold fewer assertions after than before; a moved case's lines don't count."""
    moved = _moved(found)
    totals: Dict[str, List[int]] = {}
    for i, h in enumerate(found):
        if i in moved:
            continue
        row = totals.setdefault(h.path, [0, 0, 0])
        first = next((h.old + n for n, ln in enumerate(h.removed) if _count([ln])), 0)
        row[2] = row[2] or first
        row[0] += _count(h.removed)
        row[1] += _count(h.added)
    return [Weakened(p, row[2], f"assertion lines: {row[0]} removed, {row[1]} added (line in the base)")
            for p, row in totals.items() if row[0] > row[1]]


def _numbers(line: str) -> List[float]:
    return [float(n) for n in NUMBER.findall(line)]


def _raised(old: str, new: str) -> bool:
    if not TOLERANCE.search(old) or NUMBER.sub("#", old) != NUMBER.sub("#", new):
        return False
    return any(b > a for a, b in zip(_numbers(old), _numbers(new)))


def _loosened(old: str, new: str) -> Optional[str]:
    if ASSERTION.search(old) and TRIVIAL.search(new) and not TRIVIAL.search(old):
        return "an assertion that can't fail"
    if EQUALITY.search(old) and INEQUALITY.search(new):
        return "an equality turned into an inequality"
    if _raised(old, new):
        return "a tolerance or timeout raised"
    return None


def loosened(found: List[Hunk]) -> List[Weakened]:
    """A changed line weaker than the one it replaces, and each skip or DISABLED_ the range adds."""
    out: List[Weakened] = []
    for h in found:
        for number, (old, new) in enumerate(zip(h.removed, h.added)):
            why = _loosened(old, new)
            if why:
                out.append(Weakened(h.path, h.new + number, f"{why}: {old.strip()[:TEXT_CHARS]!r} became "
                                                            f"{new.strip()[:TEXT_CHARS]!r}"))
    dropped = {(h.path, ln.strip()) for h in found for ln in h.removed}
    for h in found:
        for number, line in enumerate(h.added):
            if SKIPPED.search(line) and not COMMENT.match(line) and (h.path, line.strip()) not in dropped:
                out.append(Weakened(h.path, h.new + number, f"a skip or DISABLED_ was added: "
                                                            f"{line.strip()[:TEXT_CHARS]!r}"))
    return out


def find(git: Git, base: str, head: str, test_paths: Tuple[str, ...] = ()) -> Optional[List[Weakened]]:
    """The weakenings in the test files of base..head, named by `test_paths` (git globs) else the usual test paths;
    None when git cannot read the diff."""
    specs = tuple(f":(glob){p}" for p in test_paths) or TEST_PATHS
    code, diff = git(["diff", "-U0", "--no-renames", "--no-color", base, head, "--", *specs])
    if code != 0:
        return None
    found = hunks(diff)
    return removed_cases(found) + loosened(found) + fewer_assertions(found)


def pruned(git: Git, base: str, head: str) -> List[str]:
    """The reasons of the `Tests-pruned:` trailers on the range's commits."""
    code, out = git(["log", "--format=%B", f"{base}..{head}"])
    return list(dict.fromkeys(PRUNED.findall(out))) if code == 0 else []


def describe(found: List[Weakened], reasons: List[str]) -> List[str]:
    """One line per weakening: the place, what changed and the fix, or the reason a trailer accepts it."""
    tail = f"accepted, Tests-pruned: {'; '.join(reasons)}" if reasons else FIX
    lines = [f"{w.path}:{w.line}: {w.what}; {tail}" for w in found[:MAX_LINES]]
    if len(found) > MAX_LINES:
        lines.append(f"+{len(found) - MAX_LINES} more")
    return lines
