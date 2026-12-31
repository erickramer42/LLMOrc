"""The files and symbols an item's text names, looked up at one commit with `where`'s index and no model, as a capped list for a job's brief (ADR-0220)."""

import ast
import re
from collections import Counter
from pathlib import PurePosixPath
from typing import List, NamedTuple, Optional, Tuple

from agent_tools import where
from llmorch import index_symbols

MAX_NAMES = 24
MAX_LINES = 60
MAX_CHARS = 6000
MAX_DEFINITIONS = 2
SHORT_LINES = 12
SHORT_CHARS = 900
MAX_REFS = 4
EXTENSIONS = ("py", "md", "json", "toml", "yml", "yaml", "c", "cc", "cpp", "h", "hpp", "qml", "txt", "cfg", "ini", "sh", "ps1", "cmake")
PATH = re.compile(r"(?<![\w/.\\-])((?:[\w.-]+/)*[\w-][\w.-]*\.(?:" + "|".join(EXTENSIONS) + r"))(?::(\d+)(?:-(\d+))?)?(?![\w/-])")
TICKED = re.compile(r"`([^`\n]+)`")
IDENT = r"[A-Za-z_]\w*"
DOTTED = re.compile(rf"(?<![\w./\\-])({IDENT}(?:(?:\.|::){IDENT})+)(?:\(\))?(?![\w/-]|\.\w)")
CODE_WORD = re.compile(r"(?<![\w./\\-])([A-Za-z_]\w*_\w+|[A-Z][a-z0-9]+[A-Z]\w*)(?:\(\))?(?![\w/-]|\.\w)")
ONE_NAME = re.compile(rf"{IDENT}(?:(?:\.|::){IDENT})*")
HYPHENED = re.compile(r"(?<![\w./\\-])([a-z][a-z0-9]*(?:-[a-z0-9]+)+)(?![\w/-])")


class Name(NamedTuple):
    """One thing the text names: a path, with the line range the text gives, or a symbol."""
    kind: str
    text: str
    first: Optional[int] = None
    last: Optional[int] = None


class Pack(NamedTuple):
    """The list for the brief, and its counts: entries shown, names that resolved to nothing, entries the cap cut."""
    commit: str
    lines: List[str]
    found: int
    unresolved: int
    cut: int

    def text(self) -> str:
        return "\n".join(self.lines)

    def stats(self) -> dict:
        return {"commit": self.commit, "found": self.found, "unresolved": self.unresolved, "cut": self.cut,
                "lines": len(self.lines), "chars": len(self.text())}


def names(text: str) -> List[Name]:
    """The paths and symbols the text names, in the order it names them, each once: paths (with `:A-B` when given), dotted
    names (`module.func`, `Class::name`), then names in backticks and code-like words (snake_case, CamelCase)."""
    out, seen, rest = [], set(), text

    def add(name: Name, start: int) -> None:
        key = (name.kind, name.text)
        if key not in seen:
            seen.add(key)
            out.append((start, name))

    for found in PATH.finditer(text):
        last = found.group(3) or found.group(2)
        add(Name("path", found.group(1), int(found.group(2)) if found.group(2) else None, int(last) if last else None), found.start())
    rest = PATH.sub(lambda m: " " * len(m.group(0)), rest)
    for found in TICKED.finditer(rest):
        inner = found.group(1).strip().removesuffix("()")
        if ONE_NAME.fullmatch(inner):
            add(Name("symbol", inner), found.start())
    rest = TICKED.sub(lambda m: " " * len(m.group(0)), rest)
    for pattern in (DOTTED, CODE_WORD):
        for found in pattern.finditer(rest):
            if pattern is CODE_WORD or all(len(part) > 1 for part in re.split(r"::|\.", found.group(1))):
                add(Name("symbol", found.group(1)), found.start())
        rest = pattern.sub(lambda m: " " * len(m.group(0)), rest)
    for found in HYPHENED.finditer(rest):
        add(Name("word", found.group(1)), found.start())
    return [name for _, name in sorted(out, key=lambda pair: pair[0])]


def by_stem(word: str, paths: List[str]) -> Optional[str]:
    """The one code file whose stem is the word with `-` read as `_` (a command's name, a module named in prose), the file
    outside tests when a test shares the stem; None when no file or several do."""
    stem = word.replace("-", "_")
    found = [p for p in paths if index_symbols.language_of(p) and PurePosixPath(p).stem == stem]
    if len(found) > 1:
        found = [p for p in found if not index_symbols.is_test(p)]
    return found[0] if len(found) == 1 else None


def tracked(repo: str, sha: str) -> List[str]:
    out = where._git(repo, ["ls-tree", "-r", "-z", "--name-only", sha])
    if out.returncode != 0:
        raise where.WhereError(f"git ls-tree failed: {out.stderr.decode('utf-8', 'replace').strip()}")
    return [p.decode("utf-8", "replace") for p in out.stdout.split(b"\0") if p]


def match_path(token: str, paths: List[str]) -> Optional[str]:
    """The tracked path the token names: itself, or the one tracked path that ends in `/<token>`; None when none or several do."""
    token = token.replace("\\", "/").removeprefix("./")
    if token in paths:
        return token
    ends = [p for p in paths if p.endswith("/" + token)]
    return ends[0] if len(ends) == 1 else None


def span(text: str, path: str, line: int) -> Tuple[int, int]:
    """(first, last) line of the definition that starts at `line`: the Python node's end, or the C or C++ function's; the line
    alone when neither is known."""
    if index_symbols.language_of(path) == "python":
        try:
            nodes = [n for n in ast.walk(ast.parse(text)) if getattr(n, "lineno", None) == line and hasattr(n, "end_lineno")
                     and isinstance(n, (ast.stmt,))]
        except (SyntaxError, ValueError):
            nodes = []
        return (line, max(n.end_lineno for n in nodes)) if nodes else (line, line)
    inside = [(a, b) for _, a, b in index_symbols.function_spans(text, path) if a <= line <= b]
    return min(inside, key=lambda s: s[1] - s[0]) if inside else (line, line)


def _refs(label: str, hits: List[where.Hit]) -> List[str]:
    if not hits:
        return []
    shown = ", ".join(f"{h.path}:{h.line}" for h in hits[:MAX_REFS])
    more = len(hits) - MAX_REFS
    files = len({h.path for h in hits})
    return [f"  {label}: {shown}" + (f" (+{more} more, {files} files)" if more > 0 else "")]


def _file_refs(label: str, files: List[str]) -> List[str]:
    if not files:
        return []
    more = len(files) - MAX_REFS
    return [f"  {label}: {', '.join(files[:MAX_REFS])}" + (f" (+{more} more)" if more > 0 else "")]


def _definitions(repo: str, sha: str, symbol: str, stems: dict) -> Tuple[where.Answer, List[where.Hit]]:
    """`where`'s answer for the symbol and its definitions; a `module.name` whose qualifier is a file's stem keeps the name's
    definitions in that file."""
    answer = where.find(repo, symbol, sha)
    if answer.definitions or answer.qualifier is None or answer.qualifier not in stems:
        return answer, answer.definitions
    bare = where.find(repo, answer.name, sha)
    return bare, [h for h in bare.definitions if PurePosixPath(h.path).stem == answer.qualifier]


def symbol_entry(repo: str, sha: str, symbol: str, stems: dict) -> List[str]:
    """The symbol's definitions (path, line range, the text when short), callers and tests; none when it has no definition."""
    answer, defs = _definitions(repo, sha, symbol, stems)
    if not defs:
        return []
    texts = where._blobs(repo, sha, sorted({h.path for h in defs[:MAX_DEFINITIONS]}))
    out = []
    for hit in defs[:MAX_DEFINITIONS]:
        first, last = span(texts[hit.path], hit.path, hit.line)
        out.append(f"- {symbol} ({hit.kind}{' in ' + hit.scope if hit.scope else ''}): {hit.path}:{first}-{last}")
        body = texts[hit.path].splitlines()[first - 1:last]
        if len(body) <= SHORT_LINES and sum(len(x) + 1 for x in body) <= SHORT_CHARS:
            out += [f"    {x}" for x in body]
    if len(defs) > MAX_DEFINITIONS:
        out.append(f"  {len(defs) - MAX_DEFINITIONS} more definitions: " + ", ".join(f"{h.path}:{h.line}" for h in defs[MAX_DEFINITIONS:][:MAX_REFS]))
    return out + _refs("callers", answer.callers) + _refs("tests", answer.tests)


def path_entry(repo: str, sha: str, name: Name, path: str, paths: List[str]) -> List[str]:
    """The file's line range (the text's, cut to the file, or the whole file), and for a Python module the files that use it
    and its tests."""
    size = len(where._blobs(repo, sha, [path])[path].splitlines())
    first = min(name.first or 1, max(size, 1))
    last = min(name.last or size, size) if name.first else size
    out = [f"- {path}:{first}-{max(last, first)} (of {size} lines)"]
    stem = PurePosixPath(path).stem
    if path.endswith(".py") and not index_symbols.is_test(path) and where.NAME.fullmatch(stem):
        uses = where.find(repo, stem, sha)
        callers = sorted({h.path for h in uses.callers} - {path})
        tests = sorted({h.path for h in uses.tests} | {p for p in paths if PurePosixPath(p).name == f"test_{stem}.py"})
        out += _file_refs("used in", callers) + _file_refs("tests", tests)
    return out


def build(repo: str, text: str, commit: str = "HEAD", max_lines: int = MAX_LINES, max_chars: int = MAX_CHARS) -> Pack:
    """The pack for the item text at the commit: each name that resolves becomes an entry, in the text's order, while the
    entries fit in `max_lines` lines and `max_chars` characters with the head line; a name that resolves to nothing is left out
    and counted, and so is an entry past the cap. Raises where.WhereError when the repository or commit cannot be read."""
    sha = where.resolve(repo, commit)
    paths = tracked(repo, sha)
    stems = Counter(PurePosixPath(p).stem for p in paths if index_symbols.language_of(p))
    listed = names(text)
    entries, unresolved, done = [], 0, set()
    for name in listed[:MAX_NAMES]:
        entry: List[str] = []
        if name.kind == "symbol":
            try:
                entry = symbol_entry(repo, sha, name.text, stems)
            except where.WhereError:
                pass
        if not entry:
            path = match_path(name.text, paths) if name.kind == "path" else by_stem(name.text, paths)
            if path in done and path is not None:
                continue
            entry = path_entry(repo, sha, Name("path", path or name.text, name.first, name.last), path, paths) if path else []
            done.add(path)
        if entry:
            entries.append(entry)
        elif name.kind != "word":
            unresolved += 1
    return fit(sha, entries, unresolved, max(len(listed) - MAX_NAMES, 0), max_lines, max_chars)


def head(sha: str, found: int, unresolved: int, cut: int, skipped: int) -> str:
    return (f"Looked up before you started, at {sha[:12]} with the `where` index (no model): what the item names. "
            f"{found} entries" + (f", {unresolved} names that resolved to nothing left out" if unresolved else "")
            + (f", {cut} entries cut to fit" if cut else "") + (f", {skipped} names past the first {MAX_NAMES} not looked up" if skipped else "")
            + ". Read a range before you change it; it may have moved.")


def fit(sha: str, entries: List[List[str]], unresolved: int, skipped: int, max_lines: int, max_chars: int) -> Pack:
    """The entries that fit the cap whole, in order, under the head line; an entry that does not fit is cut, not shortened.
    The head line counted for the cap carries the largest counts it can, so the final one is never longer."""
    widest = head(sha, len(entries), unresolved, len(entries), skipped)
    kept: List[List[str]] = []
    for entry in entries:
        trial = [widest] + [x for e in kept + [entry] for x in e]
        if len(trial) <= max_lines and len("\n".join(trial)) <= max_chars:
            kept.append(entry)
    cut = len(entries) - len(kept)
    lines = [head(sha, len(kept), unresolved, cut, skipped)] + [x for e in kept for x in e] if kept else []
    return Pack(sha, lines, len(kept), unresolved, cut)
