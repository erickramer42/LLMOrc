"""Dead C++ a no-model pass can remove: unreferenced static functions and unused includes, kept only when the touched translation unit still compiles."""

import json
import posixpath
import re
import shlex
from collections import Counter
from pathlib import Path
from typing import Callable, Dict, FrozenSet, List, NamedTuple, Optional, Set, Tuple

from agent_tools import precheck

SOURCE_EXT = (".cpp", ".cc", ".cxx")
HEADER_EXT = (".h", ".hh", ".hpp", ".hxx")
TEXT_EXT = SOURCE_EXT + HEADER_EXT + (".c", ".qml", ".js", ".mjs", ".ui", ".qrc", ".txt", ".cmake", ".in", ".py", ".json", ".mm", ".java", ".kt")
MAX_TEXT_BYTES = 1_500_000
HEAD_LINES = 12
TEST_PARTS = ("tests", "test", "testing")
INCLUDE = re.compile(r'#\s*include\s+(["<])([^">]+)[">]\s*$')
QT_CLASS = re.compile(r"Q[A-Z][A-Za-z0-9]*")
WORD = re.compile(r"\w+")
CALL = re.compile(r"\b([A-Za-z_]\w*)\s*\(")
DECLARED = re.compile(r"\b(?:class|struct|enum(?:\s+class)?|union|namespace|using|typedef)\s+(?:Q_\w+\s+|\w+_EXPORT\s+)?(\w+)"
                      r"|#\s*define\s+(\w+)|\b([A-Za-z_]\w*)\s*\(|\b(\w+)\s*(?:=[^=]|;|\[)")
ENUM_BODY = re.compile(r"\benum\b[^{;]*\{([^}]*)\}")
AVOID_IN_HEAD = ("template", "operator", "Q_", "__attribute__", "[[", "constexpr", "main(")
KEYWORDS = frozenset("if for while switch return sizeof catch else do case new delete throw defined static_cast dynamic_cast "
                     "reinterpret_cast const_cast decltype alignof noexcept typeid static const void int bool char auto".split())
DROPPED_FLAGS = {"-c": 0, "-MD": 0, "-MMD": 0, "-o": 1, "-MT": 1, "-MF": 1, "-MQ": 1}
MSVC_DRIVERS = ("cl", "cl.exe", "clang-cl", "clang-cl.exe")
MSVC_DROPPED = ("/Fo", "/Fd", "/Fe", "/FS", "/c", "-c", "/showIncludes")
Check = Callable[[str], Tuple[int, str]]


class Cand(NamedTuple):
    path: str
    line: int
    end: int
    kind: str
    name: str


class Dead(NamedTuple):
    path: str
    line: int
    kind: str
    name: str
    fixed: bool
    why: str = ""


def _directive_depth(stripped: str, depth: int) -> int:
    word = re.match(r"#\s*(\w+)", stripped)
    if not word:
        return depth
    if word.group(1) in ("if", "ifdef", "ifndef"):
        return depth + 1
    return max(0, depth - 1) if word.group(1) == "endif" else depth


def _closing_line(lines: List[str], start: int) -> Optional[int]:
    """The index of the line holding the brace that closes the first one at or after `start`; None when a raw string or odd literal makes it unsure."""
    depth, started, block = 0, False, False
    for idx in range(start, len(lines)):
        line, k = lines[idx], 0
        while k < len(line):
            ch = line[k]
            if block:
                block = not line.startswith("*/", k)
                k += 2 if not block else 1
                continue
            if line.startswith("//", k):
                break
            if line.startswith("/*", k):
                block, k = True, k + 2
                continue
            if ch in "\"'":
                if ch == "'" and k and line[k - 1].isalnum():
                    k += 1
                    continue
                if ch == '"' and k and line[k - 1] == "R":
                    return None
                end = k + 1
                while end < len(line) and line[end] != ch:
                    end += 2 if line[end] == "\\" else 1
                if end >= len(line):
                    return None
                k = end + 1
                continue
            if ch == "{":
                depth, started = depth + 1, True
            elif ch == "}":
                depth -= 1
                if started and depth == 0:
                    return idx
            k += 1
    return None


def _definition(path: str, lines: List[str], i: int) -> Optional[Cand]:
    head = ""
    for j in range(i, min(len(lines), i + HEAD_LINES)):
        text = re.sub(r"//.*", "", lines[j])
        if "{" in text or ";" in text:
            brace, semi = text.find("{"), text.find(";")
            if brace < 0 or (0 <= semi < brace):
                return None
            head += text[:brace]
            break
        head += text
    else:
        return None
    before = head.split("(", 1)[0]
    names = CALL.findall(head)
    if "(" not in head or ")" not in head or "=" in before or not names or any(w in head for w in AVOID_IN_HEAD) or "::" in before:
        return None
    prev = lines[i - 1].strip() if i else ""
    if prev.startswith(("template", "//", "Q_", "#")) or prev.endswith(("*/", "\\")):
        return None
    closed = _closing_line(lines, j)
    return Cand(path, i + 1, closed + 1, "function", names[0]) if closed is not None else None


def functions(path: str, lines: List[str]) -> List[Cand]:
    """The file-scope static function definitions outside any #if, template, macro or operator."""
    found: List[Cand] = []
    depth, i = 0, 0
    while i < len(lines):
        stripped = lines[i].strip()
        if stripped.startswith("#"):
            depth = _directive_depth(stripped, depth)
            while lines[i].rstrip().endswith("\\") and i + 1 < len(lines):
                i += 1
            i += 1
            continue
        cand = _definition(path, lines, i) if depth == 0 and lines[i].startswith("static ") else None
        if cand:
            found.append(cand)
            i = cand.end
        else:
            i += 1
    return found


def declared(text: str) -> FrozenSet[str]:
    """Every name a header could give its includers: types, macros, functions, variables and enumerators."""
    names: Set[str] = set()
    for m in DECLARED.finditer(text):
        names.update(g for g in m.groups() if g)
    for body in ENUM_BODY.findall(text):
        names.update(WORD.findall(body))
    return frozenset(n for n in names if n not in KEYWORDS)


def includes(path: str, lines: List[str], tracked: Set[str], read: Callable[[str], str]) -> List[Cand]:
    """The Qt class includes and project header includes of one source whose names it never mentions."""
    own = Counter(w for line in lines if not INCLUDE.match(line.strip()) for w in WORD.findall(line))
    stem = posixpath.splitext(posixpath.basename(path))[0]
    found: List[Cand] = []
    depth = 0
    for i, line in enumerate(lines):
        stripped = line.strip()
        if stripped.startswith("#") and not INCLUDE.match(stripped):
            depth = _directive_depth(stripped, depth)
            continue
        m = INCLUDE.match(stripped)
        if not m or depth:
            continue
        quote, target = m.groups()
        base = posixpath.basename(target)
        if quote == "<":
            if "/" not in target and QT_CLASS.fullmatch(target) and target not in own:
                found.append(Cand(path, i + 1, i + 1, "include", target))
            continue
        if not base.endswith(HEADER_EXT) or posixpath.splitext(base)[0] == stem or base.startswith(("moc_", "ui_", "qrc_")):
            continue
        local = posixpath.normpath(posixpath.join(posixpath.dirname(path), target))
        header = local if local in tracked else next((t for t in sorted(tracked) if t == target or t.endswith("/" + target)), "")
        names = declared(read(header)) if header else frozenset()
        if names and not any(n in own for n in names):
            found.append(Cand(path, i + 1, i + 1, "include", target))
    return found


def _cut(lines: List[str], chosen: List[Cand]) -> List[str]:
    out = list(lines)
    for c in sorted(chosen, key=lambda c: c.line, reverse=True):
        first, last = c.line - 1, c.end
        if c.kind == "function" and last < len(out) and not out[last].strip() and (first == 0 or not out[first - 1].strip()):
            last += 1
        del out[first:last]
    return out


def _split(command: str) -> List[str]:
    if "\\" not in command:
        return shlex.split(command)
    return [t[1:-1] if len(t) > 1 and t[0] == t[-1] == '"' else t.replace('""', "") for t in shlex.split(command, posix=False)]


def _db_argv(entry: dict, rel: str, wt: Path) -> Optional[Tuple[List[str], str]]:
    directory = str(entry.get("directory", "")).replace("\\", "/")
    name = str(entry.get("file", "")).replace("\\", "/")
    if not (name.startswith("/") or re.match(r"[A-Za-z]:/", name)):
        name = posixpath.normpath(posixpath.join(directory, name))
    if not (name == rel or name.endswith("/" + rel)):
        return None
    prefix = name[: len(name) - len(rel)]
    root = wt.as_posix().rstrip("/") + "/"
    raw = entry.get("arguments") or _split(str(entry.get("command", "")))
    msvc = bool(raw) and posixpath.basename(str(raw[0]).replace("\\", "/")).lower() in MSVC_DRIVERS
    args: List[str] = []
    skip = 0

    def moved(text: str) -> str:
        return text.replace(prefix, root).replace(prefix.replace("/", "\\"), root.replace("/", "\\")) if prefix else text

    for arg in raw:
        if skip:
            skip -= 1
        elif msvc and arg.startswith(MSVC_DROPPED):
            continue
        elif not msvc and arg in DROPPED_FLAGS:
            skip = DROPPED_FLAGS[arg]
        elif arg[:2] in ("-I", "/I") and not Path(moved(arg[2:])).exists():
            args.append(arg)
        else:
            args.append(moved(arg))
    cwd = moved(directory)
    return args + ["/Zs" if msvc else "-fsyntax-only"], cwd if Path(cwd).is_dir() else str(wt)


def compiler(wt: Path, db: str, cmd: Tuple[str, ...], run=precheck.run_process) -> Tuple[Optional[Check], str]:
    """(check, why): check(rel) runs the compiler's syntax check on one source and returns (status, output); none with the reason when no compile command is configured."""
    if cmd:
        return (lambda rel: run([a.replace("{file}", rel) for a in cmd], str(wt))), ""
    if not db:
        return None, "no compile_db or compile_cmd is configured for the project"
    try:
        entries = json.loads(Path(db).expanduser().read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None, f"no readable compile_commands.json at {db}"

    def check(rel: str) -> Tuple[int, str]:
        for entry in entries:
            built = _db_argv(entry, rel, wt)
            if built:
                return run(built[0], built[1])
        return 127, f"{rel} is not in the compile database"

    return check, ""


def _tracked(wt: Path) -> List[str]:
    code, out = precheck.run_process(["git", "--no-optional-locks", "-C", str(wt), "ls-files"], str(wt), None)
    return [p for p in out.splitlines() if code == 0 and p]


def _reader(wt: Path) -> Callable[[str], str]:
    def read(path: str) -> str:
        try:
            return (wt / path).read_text(encoding="utf-8", errors="replace") if path else ""
        except OSError:
            return ""
    return read


def find(wt: Path) -> List[Cand]:
    """Each unreferenced static function and unused include in the tracked sources, referenced nowhere in any tracked text file."""
    tracked = _tracked(wt)
    read = _reader(wt)
    counts: Counter = Counter()
    for path in tracked:
        if path.endswith(TEXT_EXT):
            try:
                if (wt / path).stat().st_size <= MAX_TEXT_BYTES:
                    counts.update(WORD.findall(read(path)))
            except OSError:
                continue
    known = set(tracked)
    found: List[Cand] = []
    for path in tracked:
        parts = path.split("/")
        if not path.endswith(SOURCE_EXT) or any(p in TEST_PARTS for p in parts[:-1]) or parts[-1].startswith("test_") or "_test." in parts[-1]:
            continue
        lines = read(path).splitlines()
        found += [c for c in functions(path, lines) if counts[c.name] == 1]
        found += includes(path, lines, known, read)
    return sorted(found)


def _try(wt: Path, path: str, original: str, check: Check, chosen: List[Cand]) -> bool:
    lines = original.splitlines(keepends=True)
    with open(wt / path, "w", encoding="utf-8", newline="") as handle:
        handle.write("".join(_cut(lines, chosen)))
    return check(path)[0] == 0


def fix_file(wt: Path, path: str, cands: List[Cand], check: Check, apply: bool) -> Tuple[List[Cand], str]:
    """(removed, reason): the removals that leave the unit compiling, written to the file when `apply`; the reason is why none was tried."""
    with open(wt / path, encoding="utf-8", newline="") as handle:
        original = handle.read()
    code, out = check(path)
    if code:
        why = "the compile check cannot run" if code == 127 else "the unit does not compile before the change"
        lines = [ln.strip() for ln in out.splitlines() if ln.strip()]
        shown = next((ln for ln in lines if "error" in ln.lower()), lines[0] if lines else str(code))
        return [], f"{why}: {shown[-110:]}"
    chosen: List[Cand] = []
    try:
        if _try(wt, path, original, check, cands):
            chosen = list(cands)
        else:
            for cand in sorted(cands, key=lambda c: c.line, reverse=True):
                if _try(wt, path, original, check, chosen + [cand]):
                    chosen.append(cand)
        return chosen, ""
    finally:
        with open(wt / path, "w", encoding="utf-8", newline="") as handle:
            handle.write("".join(_cut(original.splitlines(keepends=True), chosen)) if apply else original)


def fix(wt: Path, db: str, cmd: Tuple[str, ...], screen: Callable[[List[str]], Tuple[List[str], Dict[str, str]]], apply: bool,
        run=precheck.run_process) -> Tuple[Dict[str, int], Dict[str, str], List[Dead]]:
    """(fixed per file, files left alone with the reason, every finding): without a working compile check nothing is fixed."""
    cands = find(wt)
    by_file: Dict[str, List[Cand]] = {}
    for c in cands:
        by_file.setdefault(c.path, []).append(c)
    check, why = compiler(wt, db, cmd, run)
    if check is None:
        return {}, {}, [Dead(c.path, c.line, c.kind, c.name, False, why) for c in cands]
    kept, dropped = screen(sorted(by_file))
    fixed: Dict[str, int] = {}
    dead: List[Dead] = []
    for path, group in sorted(by_file.items()):
        if path not in kept:
            dead += [Dead(c.path, c.line, c.kind, c.name, False, dropped[path]) for c in group]
            continue
        removed, reason = fix_file(wt, path, group, check, apply)
        if removed:
            fixed[path] = len(removed)
        dead += [Dead(c.path, c.line, c.kind, c.name, c in removed, "" if c in removed else reason or "the unit stopped compiling without it")
                 for c in group]
    return fixed, dropped, dead
