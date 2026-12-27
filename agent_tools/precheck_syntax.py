"""precheck's syntax check: clang -fsyntax-only on each changed C and C++ source with its compile database's flags."""

import json
import re
import shlex
import shutil
from pathlib import Path
from typing import Callable, Dict, List, Optional, Tuple

SOURCE_EXT = (".c", ".cc", ".cpp", ".cxx")
MAX_FILES = 40
FIRST_LINES = 6
LINE_CHARS = 160
ERROR = re.compile(r"\berror\b[:,]|fatal error:")
DROP_WITH_VALUE = ("-o", "-MF", "-MT", "-MQ")
DROP_ALONE = ("-c", "-MD", "-MMD", "-MP", "-M", "-MM")
Runner = Callable[[List[str], str, Optional[dict]], Tuple[int, str]]


def _entries(path: Path) -> List[dict]:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return []
    return [e for e in data if isinstance(e, dict)] if isinstance(data, list) else []


def _absolute(entry: dict) -> str:
    name = str(entry.get("file", "")).replace("\\", "/")
    if not Path(name).is_absolute():
        name = (Path(str(entry.get("directory", ""))) / name).as_posix()
    return name


def find_entry(repo: str, rel: str, databases: List[Path]) -> Optional[dict]:
    """The first compile database entry for the repo-relative file: by its absolute path here, or by its tail when the
    database was written elsewhere (a WSL build)."""
    here = (Path(repo).resolve() / rel).as_posix().lower()
    for path in databases:
        for entry in _entries(path):
            name = _absolute(entry).lower()
            if name == here or name.endswith("/" + rel.lower()):
                return entry
    return None


def flags(entry: dict) -> List[str]:
    """The entry's compile flags without its compiler, output, dependency options and source file."""
    if isinstance(entry.get("arguments"), list):
        words = [str(w) for w in entry["arguments"]]
    else:
        words = shlex.split(str(entry.get("command", "")), posix=True)
    source = Path(_absolute(entry)).name
    kept: List[str] = []
    skip = False
    for word in words[1:]:
        if skip:
            skip = False
        elif word in DROP_WITH_VALUE:
            skip = True
        elif word in DROP_ALONE or Path(word.replace("\\", "/")).name == source:
            continue
        else:
            kept.append(word)
    return kept


def _clang(env: dict) -> Optional[str]:
    return env.get("CLANG") or shutil.which("clang", path=env.get("PATH"))


def _errors(out: str) -> List[str]:
    return list(dict.fromkeys(ln.strip().replace("\\", "/")[:LINE_CHARS] for ln in out.splitlines() if ERROR.search(ln)))


def check(repo: str, files: List[str], databases: List[Path], run: Runner, env: dict, result) -> Optional[object]:
    """None when the range changes no C or C++ source; a skip with its reason when clang or the compile database is
    missing; a failure naming each error clang reports; else a pass."""
    name = "clang-syntax"
    sources = [f for f in files if f.endswith(SOURCE_EXT) and (Path(repo) / f).is_file()]
    if not sources:
        return None
    binary = _clang(env)
    if not binary:
        return result(name, "skipped", ["clang is not installed (set CLANG or put it on PATH)"])
    if not any(_entries(p) for p in databases):
        return result(name, "skipped", ["no usable compile_commands.json (the project's compile_db)"])
    found: List[str] = []
    notes: List[str] = []
    entries: Dict[str, dict] = {s: e for s in sources[:MAX_FILES] if (e := find_entry(repo, s, databases))}
    notes += [f"{s}: not in the compile database, not checked" for s in sources[:MAX_FILES] if s not in entries]
    if len(sources) > MAX_FILES:
        notes.append(f"{len(sources) - MAX_FILES} more changed sources not checked")
    for rel, entry in entries.items():
        folder = str(entry.get("directory") or repo)
        code, out = run([binary, "-fsyntax-only", *flags(entry), str(Path(repo) / rel)],
                        folder if Path(folder).is_dir() else repo, None)
        lines = _errors(out)
        found += lines
        if code != 0 and not lines:
            found.append(f"{rel}: clang exited {code}: {out.strip()[:120]}")
    if found:
        return result(name, "fail", list(dict.fromkeys(found))[:FIRST_LINES] + notes)
    if not entries:
        return result(name, "skipped", notes)
    return result(name, "pass", notes)
