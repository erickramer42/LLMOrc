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
LOCATED = re.compile(r"^.+?:\d+(?::\d+)?: (?:fatal )?error:")
CL_KEEP = ("/I", "-I", "/D", "-D", "/U", "/FI", "/std:", "/EH", "/external:I")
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


def _words(entry: dict) -> List[str]:
    if isinstance(entry.get("arguments"), list):
        return [str(w) for w in entry["arguments"]]
    return shlex.split(str(entry.get("command", "")), posix=False if _is_cl(entry) else True)


def _is_cl(entry: dict) -> bool:
    """True when the entry's compiler is cl.exe or clang-cl, whose options are not clang's driver options."""
    if isinstance(entry.get("arguments"), list):
        first = str(entry["arguments"][0]) if entry["arguments"] else ""
    else:
        text = str(entry.get("command", "")).strip()
        first = text.split('"')[1] if text.startswith('"') and text.count('"') >= 2 else (text.split() or [""])[0]
    return Path(first.replace("\\", "/")).stem.lower() in ("cl", "clang-cl")


def _resolved(word: str, directory: str) -> str:
    path = word.strip('"').replace("\\", "/")
    if not Path(path).is_absolute():
        path = (Path(directory) / path).as_posix()
    return path.lower()


def flags(entry: dict) -> List[str]:
    """The entry's compile flags without its compiler, output, dependency options and source file. The source is
    dropped by its full resolved path, so another file of the same name stays. A cl.exe entry keeps only its /I /D
    style options, which clang-cl reads."""
    words = _words(entry)
    directory = str(entry.get("directory", ""))
    source = _absolute(entry).lower()
    cl = _is_cl(entry)
    kept: List[str] = []
    skip = False
    keep_next = False
    for word in words[1:]:
        if skip:
            skip = False
        elif keep_next:
            keep_next = False
            kept.append(word)
        elif cl:
            if word.lower() in ("/i", "-i", "/d", "-d", "/u", "/fi", "/external:i"):
                kept.append(word)
                keep_next = True
            elif word.startswith(CL_KEEP) and _resolved(word, directory) != source:
                kept.append(word)
        elif word in DROP_WITH_VALUE:
            skip = True
        elif word in DROP_ALONE or _resolved(word, directory) == source:
            continue
        else:
            kept.append(word)
    return kept


def _clang(env: dict, entry: dict) -> Optional[str]:
    if _is_cl(entry):
        return env.get("CLANG_CL") or shutil.which("clang-cl", path=env.get("PATH"))
    return env.get("CLANG") or shutil.which("clang", path=env.get("PATH"))


def _errors(out: str) -> List[str]:
    """Diagnostics located in a source (file:line:col: error:), which are the only lines that fail the check."""
    return list(dict.fromkeys(ln.strip().replace("\\", "/")[:LINE_CHARS] for ln in out.splitlines() if LOCATED.search(ln)))


def _driver_errors(out: str) -> List[str]:
    """Error lines about the command line itself (clang: error: unknown argument ...), which skip a file."""
    return list(dict.fromkeys(ln.strip().replace("\\", "/")[:LINE_CHARS] for ln in out.splitlines() if ERROR.search(ln)))


def check(repo: str, files: List[str], databases: List[Path], run: Runner, env: dict, result) -> Optional[object]:
    """None when the range changes no C or C++ source; a skip with its reason when clang or the compile database is
    missing; a failure naming each error clang reports; else a pass."""
    name = "clang-syntax"
    sources = [f for f in files if f.endswith(SOURCE_EXT) and (Path(repo) / f).is_file()]
    if not sources:
        return None
    if not (env.get("CLANG") or env.get("CLANG_CL") or shutil.which("clang", path=env.get("PATH"))
            or shutil.which("clang-cl", path=env.get("PATH"))):
        return result(name, "skipped", ["clang is not installed (set CLANG or put it on PATH)"])
    if not any(_entries(p) for p in databases):
        return result(name, "skipped", ["no usable compile_commands.json (the project's compile_db)"])
    found: List[str] = []
    notes: List[str] = []
    entries: Dict[str, dict] = {s: e for s in sources[:MAX_FILES] if (e := find_entry(repo, s, databases))}
    notes += [f"{s}: not in the compile database, not checked" for s in sources[:MAX_FILES] if s not in entries]
    if len(sources) > MAX_FILES:
        notes.append(f"{len(sources) - MAX_FILES} more changed sources not checked")
    checked = 0
    for rel, entry in entries.items():
        binary = _clang(env, entry)
        if not binary:
            notes.append(f"{rel}: its compile database entry needs {'clang-cl' if _is_cl(entry) else 'clang'}, "
                         "which is not installed, not checked")
            continue
        folder = str(entry.get("directory") or repo)
        mode = ["/Zs"] if _is_cl(entry) else ["-fsyntax-only"]
        code, out = run([binary, *mode, *flags(entry), str(Path(repo) / rel)],
                        folder if Path(folder).is_dir() else repo, None)
        lines = _errors(out)
        found += lines
        if lines or code == 0:
            checked += 1
        elif _driver_errors(out):
            notes.append(f"{rel}: skipped, the command line is not usable here: {_driver_errors(out)[0]}")
        else:
            checked += 1
            found.append(f"{rel}: clang exited {code}: {out.strip()[:120]}")
    if found:
        return result(name, "fail", list(dict.fromkeys(found))[:FIRST_LINES] + notes)
    if not checked:
        return result(name, "skipped", notes)
    return result(name, "pass", notes)
