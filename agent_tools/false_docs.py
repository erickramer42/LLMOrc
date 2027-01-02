"""The false-docs fix-cause check: the committed doc lines still using a name, flag, command, config key, path or constant value the range's diff removes, renames or changes, read with no model."""

import json
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Callable, Dict, List, Optional, Set, Tuple

from agent_tools import doc_check, doc_claims, precheck_caps

NAME = "false-docs"
MAP = "scripts/docs_map.json"
REPLAY_COMMITS = 200
MAX_FALSE_SHARE = 0.05
REPLAY_KEYS = ("commits", "hits", "false_hits")
CPP = precheck_caps.CPP_EXT
SKIPPED = ("third_party/", "changelog.d/")
TEST_PARTS = {"tests", "test", "testdata", "fixtures"}
CHUNK = 80

PY_DEF = re.compile(r"^\s*(?:async\s+)?(?:def|class)\s+([A-Za-z_]\w{3,})")
PY_CONST = re.compile(r"^([A-Z][A-Z0-9_]{3,})\s*(?::[^=]+)?=(?!=)\s*(.+?)\s*(?:#.*)?$")
C_DEFINE = re.compile(r"^\s*#\s*define\s+([A-Z][A-Z0-9_]{3,})\s+(.+?)\s*(?://.*)?$")
C_CONST = re.compile(r"\b(?:constexpr|const)\b[^=;(){}]*?\b([A-Z][A-Z0-9_]{3,}|k[A-Z]\w{2,})\s*(?:\[\])?\s*=\s*([^;{}]+?)\s*;")
C_DECL = re.compile(r"^\s*(?!return\b)[A-Za-z_][\w:<>,*&\s]*?[\s*&]([A-Za-z_]\w{3,})\s*\([^;{}]*\)\s*(?:const\s*)?(?:noexcept\s*)?;")
HEADERS = (".h", ".hh", ".hpp", ".hxx")
PY_FLAG = re.compile(r"add_argument\(([^)]*)")
FLAG = re.compile(r"""["'](--[a-z][a-z0-9]*(?:-[a-z0-9]+)*)(?=["'=\s])""")
COMMAND = re.compile(r"""add_parser\(\s*["']([a-z][\w-]{2,})["']""")
JSON_KEY = re.compile(r'^\s*"([A-Za-z_][\w-]{3,})"\s*:')
CMAKE_OPTION = re.compile(r"^\s*option\(\s*([A-Z][A-Z0-9_]{3,})\b")
LITERAL = re.compile(r"-?\d[\d_']*(?:\.\d+)?[a-zA-Z]{0,3}|\"[^\"]{1,40}\"|'[^']{1,40}'")
GREP_LINE = re.compile(r"^(.+?):(\d+):(.*)$")
IDENTIFIER_LIKE = re.compile(r"[_-]|[a-z][A-Z]|^[A-Z0-9]+$")
HISTORY = re.compile(r"(?:^|/)[^/]*(?:\d{4}-\d{2}-\d{2}|[-_]log\b)[^/]*\.md$")
DEFINES = {
    "name": r"\b(?:def|class)\s+{n}\b|^\s*{n}\s*=",
    "function": r"(?<![\w.]){n}\s*\(",
    "constant": r"(?<![\w.]){n}\s*(?::[^=]*)?=(?!=)|#\s*define\s+{n}\b",
    "command": r"add_parser\(\s*[\"']{n}[\"']",
    "flag": r"[\"']{n}(?![\w-])",
    "key": r"[\"']{n}[\"']",
    "option": r"option\(\s*{n}\b",
}
WHAT = {"name": "name", "function": "function", "constant": "constant", "command": "command", "flag": "flag", "key": "config key",
        "option": "build option", "path": "path", "value": "constant"}


@dataclass(frozen=True)
class Change:
    kind: str
    old: str
    new: str
    source: str
    value: str = ""


def problem(section: dict) -> str:
    """Why the precheck section's false_docs (the replay's {commits, hits, false_hits}) cannot be used, or ""."""
    value = section.get("false_docs")
    if value is None:
        return ""
    ok = isinstance(value, dict) and set(value) == set(REPLAY_KEYS) and all(
        isinstance(value[k], int) and not isinstance(value[k], bool) and value[k] >= 0 for k in REPLAY_KEYS)
    if not ok or value["false_hits"] > value["hits"]:
        return "false_docs is {commits, hits, false_hits}, whole numbers from a replay, false_hits at most hits"
    return ""


def refuses(replay: Optional[dict]) -> bool:
    """True when a replay over at least REPLAY_COMMITS first-parent commits found hits and at most MAX_FALSE_SHARE of them false."""
    if not replay or problem({"false_docs": replay}) or replay["commits"] < REPLAY_COMMITS or replay["hits"] < 1:
        return False
    return replay["false_hits"] <= MAX_FALSE_SHARE * replay["hits"]


def _test_path(path: str) -> bool:
    parts = path.split("/")
    base = parts[-1]
    return bool(TEST_PARTS & set(parts[:-1])) or base.startswith("test_") or re.search(r"_tests?\.\w+$|Tests?\.\w+$", base) is not None


def parse_diff(text: str) -> Dict[str, List[Tuple[List[str], List[str]]]]:
    """Each file's -U0 hunks as (removed lines, added lines), keyed by its head path (its base path when deleted)."""
    files: Dict[str, List[Tuple[List[str], List[str]]]] = {}
    hunks, old, new = None, "", ""
    for line in text.splitlines():
        if line.startswith("diff --git "):
            hunks, old, new = None, "", ""
        elif hunks is None and line.startswith("--- "):
            old = line[6:].rstrip("\t") if line.startswith("--- a/") else ""
        elif hunks is None and line.startswith("+++ "):
            new = line[6:].rstrip("\t") if line.startswith("+++ b/") else ""
        elif line.startswith("@@"):
            hunks = files.setdefault(new or old, [])
            hunks.append(([], []))
        elif hunks and line[:1] in ("-", "+"):
            hunks[-1][0 if line[0] == "-" else 1].append(line[1:])
    return files


def _simple(value: str) -> str:
    value = value.rstrip(",").strip()
    return value if LITERAL.fullmatch(value) else ""


def defined(path: str, line: str) -> List[Tuple[str, str, str]]:
    """The (kind, name, value) each source line defines: a Python def or class, command or add_argument flag, a
    constant (Python, #define or const), a quoted C++ flag, a JSON config key or a CMake option."""
    out: List[Tuple[str, str, str]] = []
    if path.endswith(".py"):
        out += [("name", m.group(1), "") for m in [PY_DEF.match(line)] if m]
        out += [("constant", m.group(1), _simple(m.group(2))) for m in [PY_CONST.match(line)] if m]
        out += [("command", c, "") for c in COMMAND.findall(line)]
        out += [("flag", f, "") for args in PY_FLAG.findall(line) for f in FLAG.findall(args)]
    elif path.endswith(CPP):
        const = C_DEFINE.match(line) or C_CONST.search(line)
        out += [("constant", const.group(1), _simple(const.group(2)))] if const else []
        out += [("function", m.group(1), "") for m in [C_DECL.match(line)] if m and path.endswith(HEADERS) and not const]
        out += [("flag", f, "") for f in FLAG.findall(line)]
    elif path.endswith(".json"):
        out += [("key", m.group(1), "") for m in [JSON_KEY.match(line)] if m]
    elif path.endswith(("CMakeLists.txt", ".cmake")):
        out += [("option", m.group(1), "") for m in [CMAKE_OPTION.match(line)] if m]
    return out


def source_changes(files: Dict[str, List[Tuple[List[str], List[str]]]]) -> List[Change]:
    """The names each changed source file loses (renamed when its hunk adds exactly one new name of that kind) and the
    constants it gives another simple value."""
    out: List[Change] = []
    for path, hunks in sorted(files.items()):
        if path.startswith(SKIPPED) or _test_path(path):
            continue
        cut = [[d for ln in h[0] for d in defined(path, ln)] for h in hunks]
        put = [[d for ln in h[1] for d in defined(path, ln)] for h in hunks]
        gone_all = {(k, n) for h in cut for k, n, _ in h}
        came_all = {(k, n) for h in put for k, n, _ in h}
        for removed, added in zip(cut, put):
            for kind in sorted({k for k, _, _ in removed}):
                gone = sorted({n for k, n, _ in removed if k == kind and (k, n) not in came_all})
                came = sorted({n for k, n, _ in added if k == kind and (k, n) not in gone_all})
                out += [Change(kind, n, came[0] if len(gone) == 1 == len(came) else "", path) for n in gone]
        before = {n: v for h in cut for k, n, v in h if k == "constant" and v}
        after = {n: v for h in put for k, n, v in h if k == "constant" and v}
        out += [Change("value", n, after[n], path, before[n]) for n in sorted(before) if n in after and after[n] != before[n]]
    return out


def path_changes(status: str) -> List[Change]:
    """A deleted or renamed file from `git diff --name-status -M` lines, with its new path when renamed."""
    out = []
    for line in status.splitlines():
        parts = line.split("\t")
        if parts[0].startswith("D") and len(parts) == 2 and not parts[1].startswith(SKIPPED):
            out.append(Change("path", parts[1], "", parts[1]))
        elif parts[0].startswith("R") and len(parts) == 3 and not parts[1].startswith(SKIPPED):
            out.append(Change("path", parts[1], parts[2], parts[1]))
    return out


def bounded(word: str) -> re.Pattern:
    return re.compile(rf"(?<![\w-]){re.escape(word)}(?![\w-])")


def still_defined(change: Change, lines: List[str]) -> bool:
    """True when a non-doc line at the head still defines the old name (for a value, with its old value)."""
    if change.kind == "value":
        pattern = re.compile(rf"(?<![\w.]){re.escape(change.old)}\s*(?::[^=]*)?=\s*{re.escape(change.value)}(?![\w.])"
                             rf"|#\s*define\s+{re.escape(change.old)}\s+{re.escape(change.value)}(?![\w.])")
    else:
        pattern = re.compile(DEFINES[change.kind].format(n=re.escape(change.old)))
    return any(pattern.search(ln) for ln in lines)


def value_words(value: str) -> List[str]:
    """The ways a doc writes a simple literal: as written, unquoted, and an integer of 1,000 or more with commas."""
    bare = value.strip("\"'").replace("_", "").replace("'", "")
    words = {value, bare}
    if bare.isdigit() and len(bare) > 3:
        words.add(f"{int(bare):,}")
    return sorted(w for w in words if w)


def uses(change: Change, line: doc_claims.Line, bare: bool) -> bool:
    """True when the doc line uses the old name the way a claim would: a flag or path anywhere, another name in a code
    span or a fenced block (anywhere on a line of a mapped doc when it reads as an identifier), a value beside its name."""
    text = line.text
    if change.kind == "path":
        return re.search(rf"(?<![\w.-]){re.escape(change.old)}(?![\w/-])", text) is not None
    if change.kind == "flag":
        return bounded(change.old).search(text) is not None
    if change.kind == "value":
        return bounded(change.old).search(text) is not None and any(
            re.search(rf"(?<![\w.,]){re.escape(w)}(?![\w]|[.,]\d)", text) for w in value_words(change.value))
    if change.kind == "command" and not any(bounded(w).search(text) for w in programs(change.source)):
        return False
    found = bounded(change.old)
    if change.kind == "option":
        found = re.compile(rf"(?:(?<![\w-])|(?<=-D)){re.escape(change.old)}(?![\w-])")
    elif not IDENTIFIER_LIKE.search(change.old) and change.kind != "command":
        word = re.escape(change.old)
        found = re.compile(rf"(?<![\w-])(?:(?<=\.){word}|{word}(?=[(.:=])|(?<=\"){word}(?=\"))")
    if line.fenced or (bare and IDENTIFIER_LIKE.search(change.old)):
        return found.search(text) is not None
    return any(found.search(span) for span in doc_claims.spans(line))


def programs(source: str) -> List[str]:
    """The words a doc names a command's program by: its file, the file's stem and its top folder (a package's -m name)."""
    parts = source.split("/")
    return sorted({parts[-1], parts[-1].rsplit(".", 1)[0]} | ({parts[0]} if len(parts) > 1 and parts[0] != "scripts" else set()))


def says_new(change: Change, text: str) -> bool:
    """True when the line already names what is true now, or reads as history."""
    now = change.new if change.kind != "value" else ""
    if now and bounded(now).search(text):
        return True
    if change.kind == "value" and any(bounded(w).search(text) for w in value_words(change.new)):
        return True
    return doc_claims.PAST.search(text) is not None


def describe(change: Change) -> Tuple[str, str]:
    what = WHAT[change.kind]
    if change.kind == "value":
        return (f"{what} `{change.old}` is {change.new} now, not {change.value} ({change.source})",
                f"write {change.new}")
    if change.new:
        return f"{what} `{change.old}` is `{change.new}` now ({change.source})", f"write `{change.new}`"
    return f"{what} `{change.old}` is gone ({change.source})", "remove the claim or name what replaced it"


def mapped_docs(entries, changed: Set[str]) -> Set[str]:
    """The docs a docs_map entry ties to a changed source."""
    out: Set[str] = set()
    for entry in entries if isinstance(entries, list) else []:
        paths = entry.get("paths", []) if isinstance(entry, dict) else []
        if any(doc_claims.matches(p, paths) for p in changed):
            out.update(d.split("#")[0] for d in entry.get("docs", []) if isinstance(d, str))
    return out


class Reader:
    """git at one repository through the precheck runner: text or None."""

    def __init__(self, run: Callable, repo: str):
        self.run, self.repo = run, repo

    def text(self, *args: str, ok=(0,)) -> Optional[str]:
        code, out = self.run(["git", "--no-optional-locks", "-c", "core.quotepath=off", "-C", self.repo, *args], self.repo, None)
        return out if code in ok else None

    def grep(self, head: str, words: List[str], *paths: str) -> List[Tuple[str, int, str]]:
        """(path, line number, text) of each line at `head` holding one of `words` in the paths given."""
        found = []
        for at in range(0, len(words), CHUNK):
            args = [a for w in words[at:at + CHUNK] for a in ("-e", w)]
            out = self.text("grep", "-n", "-I", "-F", *args, head, "--", *paths, ok=(0, 1)) or ""
            for raw in out.splitlines():
                m = GREP_LINE.match(raw.removeprefix(f"{head}:"))
                if m:
                    found.append((m.group(1), int(m.group(2)), m.group(3)))
        return found


def changes_of(git: Reader, base: str, head: str) -> Tuple[List[Change], Set[str]]:
    """The range's changes and every path its diff touches."""
    diff = git.text("diff", "-U0", "--no-color", "--no-ext-diff", "-M", base, head)
    status = git.text("diff", "--name-status", "-M", "--no-color", base, head)
    if diff is None or status is None:
        return [], set()
    touched = {p for ln in status.splitlines() for p in ln.split("\t")[1:]}
    return source_changes(parse_diff(diff)) + path_changes(status), touched


def findings(repo: str, base: str, head: str, run: Callable) -> List[str]:
    """One line per committed doc line at `head` that still uses a name, flag, command, key, path or constant value
    base..head removes, renames or changes, with the old and the new; a name still defined elsewhere at the head and a
    record (changelog, release notes, ADR entries) are skipped."""
    git = Reader(run, repo)
    changes, touched = changes_of(git, base, head)
    if not changes:
        return []
    tracked = [t for t in (git.text("ls-tree", "-r", "-z", "--name-only", head) or "").split("\0") if t]
    ctx = doc_claims.RevCtx(Path(repo), tracked, {}, show=lambda rel: git.text("show", f"{head}:{rel}"))
    words = sorted({c.old for c in changes if c.kind != "path"})
    code = [ln for _, _, ln in git.grep(head, words, ".", ":(exclude)*.md", ":(exclude)changelog.d")] if words else []
    live = [c for c in changes if not (c.kind == "path" and c.old in ctx.tracked_set)
            and not (c.kind != "path" and still_defined(c, code))]
    if not live:
        return []
    docs = {d for d in doc_check.docs_of(ctx, []) if not ctx.is_record(d) and not HISTORY.search(d)}
    try:
        entries = json.loads(ctx.read(MAP) or "{}").get("entries", [])
    except (ValueError, AttributeError):
        entries = []
    bare = mapped_docs(entries, touched) - touched
    out, seen = [], set()
    for rel, number, _ in git.grep(head, sorted({c.old for c in live}), "*.md"):
        if rel not in docs:
            continue
        line = next((ln for ln in doc_claims.doc_lines(ctx.read(rel)) if ln.number == number), None)
        for change in live:
            key = (rel, number, change.kind, change.old)
            if line is None or key in seen or not uses(change, line, rel in bare) or says_new(change, line.text):
                continue
            seen.add(key)
            now, fix = describe(change)
            out.append(f"{rel}:{number}: {now}: fix: {fix}")
    return sorted(out, key=lambda s: (s.split(":")[0], int(s.split(":")[1]), s))


def result(repo: str, base: str, head: str, run: Callable, make: Callable, replay: Optional[dict]) -> Optional[object]:
    """A warning naming each doc line the range makes false, a failure once the project's replay numbers pass; None when none."""
    found = findings(repo, base, head, run)
    if not found:
        return None
    return make(NAME, "fail" if refuses(replay) else "warn", found[:12] + ([f"... {len(found) - 12} more"] if len(found) > 12 else []))


def replay(repo: str, ref: str, count: int, run: Callable) -> List[Tuple[str, List[str]]]:
    """The findings on each of the last `count` first-parent commits of `ref`, each against its first parent."""
    git = Reader(run, repo)
    shas = (git.text("rev-list", "--first-parent", "-n", str(count), ref) or "").split()
    return [(sha, findings(repo, f"{sha}^1", sha, run)) for sha in shas if git.text("rev-parse", "-q", "--verify", f"{sha}^1")]
