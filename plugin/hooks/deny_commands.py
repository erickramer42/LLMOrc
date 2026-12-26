"""PreToolUse deny hook entry, tiny and standard library only: loads deny_hook.py in a try, so a break there refuses, not exits 1."""

import importlib.util
import json
import sys
import traceback
from pathlib import Path

_HERE = Path(__file__).resolve().parent
_ROOT = _HERE.parents[1]
CORE = _HERE / "deny_hook.py"


def __getattr__(name: str):
    """The hook's names by their older home (plain_read, load_rules, DenyFileError and the rest), read from deny_hook."""
    from plugin.hooks import deny_hook
    return getattr(deny_hook, name)


def _broken(error: BaseException) -> Path:
    """The file the import error points at: a syntax error's file, else the innermost traceback frame in the repository
    but this one, else deny_hook.py."""
    named = [getattr(error, "filename", None) if isinstance(error, SyntaxError) else None]
    named += [f.filename for f in reversed(traceback.extract_tb(error.__traceback__))]
    for name in named:
        try:
            path = Path(name).resolve()
            if path != Path(__file__).resolve() and path.is_relative_to(_ROOT) and path.is_file():
                return path
        except (TypeError, OSError, ValueError):
            continue
    return CORE


def _passes(raw: str, broken: Path) -> bool:
    """Whether the call is an edit of the broken file or a plain git merge --abort, the two ways to fix it."""
    try:
        data = json.loads(raw)
        tool, given = data["tool_name"], data["tool_input"]
        if tool in ("Bash", "PowerShell"):
            return given["command"].split() == ["git", "merge", "--abort"]
        path = given.get("file_path") or given.get("notebook_path")
        return tool in ("Edit", "Write", "NotebookEdit", "MultiEdit") and Path(path).resolve() == broken
    except Exception:  # trap: any shape of call this cannot follow is refused
        return False


def _refuse(error: BaseException) -> int:
    broken = _broken(error)
    try:
        raw = sys.stdin.read()
    except Exception:  # trap: a stdin that cannot be read is refused
        raw = ""
    if _passes(raw, broken):
        return 0
    said = " ".join(f"{type(error).__name__}: {error}".split())
    print(f"denied: the deny hook's own code in {broken} does not compile or import ({said}), so it refuses every call "
          f"but an edit of that file and git merge --abort: fix {broken}, or run git merge --abort", file=sys.stderr)
    return 2


def run() -> int:
    """Loads deny_hook.py by its path, not through the plugin packages, so a break in those reaches deny_hook's own
    fallback (which lets a plain read through), and runs it."""
    sys.path[:] = [p for p in sys.path if p and Path(p).resolve() != _HERE]
    sys.path.insert(0, str(_ROOT))
    try:
        spec = importlib.util.spec_from_file_location("deny_hook_entry", CORE)
        core = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(core)
    except Exception as exc:  # trap: a hook that does not compile or import would exit 1 and the call run unread
        return _refuse(exc)
    return core.main()


if __name__ == "__main__":
    sys.exit(run())
