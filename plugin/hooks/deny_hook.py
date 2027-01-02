"""PreToolUse deny hook, standard library only, loaded by deny_commands: runs deny_rules, refusing all but a plain read or hook edit when it does not import."""

import json
import re
import signal
import sys
import traceback
from pathlib import Path
from typing import Callable, List, Optional

_HERE = Path(__file__).resolve().parent

PLAIN_TOKEN = re.compile(r"[A-Za-z0-9_.,/:@^~=-]+")
NUMBER = re.compile(r"[0-9]+")
GIT_READ_FLAGS = {"status": {"-s", "--short", "-b"}, "diff": {"--stat", "--name-only", "--cached"},
                  "log": {"--oneline", "-n"}, "show": {"--stat", "--name-only"}}


def _plain_path(word: str) -> bool:
    return not any(part.startswith("-") for part in word.split(","))


def _git_reads(args: List[str]) -> bool:
    if args == ["merge", "--abort"]:
        return True
    if not args or args[0] not in GIT_READ_FLAGS:
        return False
    flags, i = GIT_READ_FLAGS[args[0]], 1
    while i < len(args):
        word = args[i]
        if args[0] == "log" and word == "-n":
            if i + 1 >= len(args) or not NUMBER.fullmatch(args[i + 1]):
                return False
            i += 2
            continue
        counted = args[0] == "log" and word.startswith("-") and NUMBER.fullmatch(word[1:]) is not None
        if not (word in flags or counted or _plain_path(word)):
            return False
        i += 1
    return True


def _head_reads(args: List[str]) -> bool:
    i = 0
    while i < len(args):
        if args[i] == "-n":
            if i + 1 >= len(args) or not NUMBER.fullmatch(args[i + 1]):
                return False
            i += 2
        elif _plain_path(args[i]):
            i += 1
        else:
            return False
    return True


def plain_read(command: str, powershell: bool = False) -> bool:
    """Whether a shell command only reads, by a whitelist: one command, its name a bare cat, ls, head or git, every word a
    plain token (letters, digits and _.,/:@^~=-, so no variable, brace, quote, redirect, separator or escape), no path
    starting with -, and for git only status (-s, --short, -b), diff (--stat, --name-only, --cached), log (--oneline,
    -n N, -N), show (--stat, --name-only) or merge --abort; head also takes -n N."""
    words = [w for w in re.split(r"[ \t]+", command) if w]
    if not words or not all(PLAIN_TOKEN.fullmatch(w) for w in words):
        return False
    if powershell and any(w.startswith("@") for w in words):
        return False
    name, args = words[0], words[1:]
    if name in ("cat", "ls"):
        return all(_plain_path(a) for a in args)
    if name == "head":
        return _head_reads(args)
    return name == "git" and _git_reads(args)


HOOK_MODULES = ("plugin/__init__.py", "plugin/hooks/__init__.py", "plugin/hooks/common.py", "plugin/hooks/deny_hook.py",
                "plugin/hooks/deny_rules.py", "plugin/hooks/dispatch_live.py", "plugin/hooks/last_good.py", "plugin/hooks/notice_cmd.py", "plugin/hooks/pr_text_ok.py", "plugin/hooks/shell_code.py", "plugin/hooks/shell_commands.py", "plugin/hooks/shell_scan.py", "plugin/hooks/shell_text.py", "plugin/hooks/web_mark.py", "tasks/__init__.py", "tasks/code_host.py", "tasks/coord_restart_config.py", "tasks/github_host.py", "tasks/lane_docs.py",
                "tasks/profile_pin.py", "tasks/projects.py", "tasks/projects_ask.py", "tasks/projects_coordination.py", "tasks/projects_local.py",
                "tasks/route_rules.py", "tasks/router.py", "tasks/skills_config.py", "tasks/sweeps_rule.py")


def _module_paths() -> List[Path]:
    return [(_HERE.parents[1] / m).resolve() for m in HOOK_MODULES]


def _in_repo(name: str) -> bool:
    try:
        return Path(name).resolve().is_relative_to(_HERE.parents[1].resolve())
    except (OSError, ValueError):
        return False


def _imported_file(error: ImportError) -> Optional[str]:
    """The file an ImportError names: for a name a package lacks, the module of that name beside the package's
    __init__.py, the name read from name_from or, before Python 3.12, from the message."""
    named_from = getattr(error, "name_from", None)
    if named_from is None:
        said = re.match(r"cannot import name '([\w.]+)' from '", str(error))
        named_from = said.group(1) if said else None
    if isinstance(error.path, str) and error.path:
        package = Path(error.path).name == "__init__.py" and isinstance(named_from, str) and bool(named_from)
        return str(Path(error.path).with_name(f"{named_from}.py")) if package else error.path
    if isinstance(error.name, str) and error.name:
        return str(_HERE.parents[1].joinpath(*error.name.split(".")).with_suffix(".py"))
    return None


def _named_file(error: BaseException) -> Optional[Path]:
    """The hook module an import error points at: the first of its filename, a hook module holding a NUL byte for a
    syntax error, the module an ImportError names, and the frames of its traceback from the innermost out, that is one of
    HOOK_MODULES inside the repository; None when none is."""
    candidates = [getattr(error, "filename", None)]
    if isinstance(error, (SyntaxError, ValueError)):
        for path in _module_paths():
            try:
                candidates += [str(path)] if b"\0" in path.read_bytes() else []
            except OSError:
                continue
    candidates += [_imported_file(error)] if isinstance(error, ImportError) else []
    candidates += [f.filename for f in reversed(traceback.extract_tb(error.__traceback__))]
    modules = _module_paths()
    for name in candidates:
        if isinstance(name, str) and name and _in_repo(name) and Path(name).resolve() in modules:
            return Path(name).resolve()
    return None


def _passes_unimported(error: BaseException, raw: str) -> bool:
    """Whether a call may run while the hook's own code does not import: an edit of one of the modules the hook imports,
    or a shell command plain_read passes."""
    try:
        data = json.loads(raw)
        tool, given = data["tool_name"], data["tool_input"]
        if tool in ("Bash", "PowerShell"):
            return isinstance(given["command"], str) and plain_read(given["command"], tool == "PowerShell")
        path = given.get("file_path") or given.get("notebook_path")
        if tool not in ("Edit", "Write", "NotebookEdit", "MultiEdit") or not isinstance(path, str) or not path:
            return False
        return _in_repo(path) and Path(path).resolve() in _module_paths()
    except Exception:  # trap: any shape of call the plain reading cannot follow is refused
        return False


def _unimported(error: BaseException) -> None:
    try:
        raw = sys.stdin.read()
    except Exception:  # trap: a stdin that cannot be read is refused
        raw = ""
    if _passes_unimported(error, raw):
        sys.exit(0)
    named = _named_file(error)
    fix = f"edit {named}" if named is not None else "edit the hook module the error names"
    print(f"denied: the deny hook cannot import its code ({type(error).__name__}: {error}), so nothing runs until it is "
          f"fixed but a plain git status, diff, log or show, git merge --abort, cat, ls or head and an edit of a "
          f"module the hook imports: {fix}, or run git "
          "merge --abort in a terminal outside the agent", file=sys.stderr)
    sys.exit(2)


def __getattr__(name: str):
    """The rules API by its older home (load_rules, DenyFileError), read from deny_rules, so a config-check child from an
    older checkout still loads a deny file."""
    if name in ("load_rules", "DenyFileError"):
        from plugin.hooks import deny_rules
        return getattr(deny_rules, name)
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")


DEADLINE = 3.0
LATE = (f"denied: the deny hook did not finish reading this command within {DEADLINE:g} seconds, so it refuses it: split "
        "it into smaller calls, or write the text to a file and pass the file")
SLOW_STATUS = ("denied: git status in {tree} did not finish within {seconds:g} seconds, so the deny hook cannot show this "
               "checkout or restore loses no uncommitted work and refuses it (splitting the command does not help): run "
               "git status there first so the next one is quicker, then retry, or name only the paths to restore")


def _late() -> str:
    """The deadline refusal: the slow git status the discard check was reading when it was one, else LATE."""
    reading = getattr(sys.modules.get("plugin.hooks.deny_rules"), "STATUS_READING", None)
    return SLOW_STATUS.format(tree=reading[0], seconds=DEADLINE) if reading else LATE


def _interrupt(signum, frame) -> None:
    raise KeyboardInterrupt


def _arm(seconds: float) -> Callable[[], None]:
    """A timer that raises KeyboardInterrupt in the hook after seconds, inside a regular expression search too, and the
    call that disarms it, after which an interrupt is ignored: SIGALRM where the platform has it, else a Windows
    timer-queue timer that calls PyErr_SetInterrupt (64-bit only); none elsewhere, which leaves the size limits."""
    if hasattr(signal, "setitimer"):
        signal.signal(signal.SIGALRM, _interrupt)
        signal.setitimer(signal.ITIMER_REAL, seconds)
        return lambda: (signal.setitimer(signal.ITIMER_REAL, 0), signal.signal(signal.SIGALRM, signal.SIG_IGN))
    if sys.platform != "win32" or sys.maxsize <= 2 ** 32:
        return lambda: None
    import ctypes
    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel.CreateTimerQueueTimer.argtypes = [ctypes.POINTER(ctypes.c_void_p), ctypes.c_void_p, ctypes.c_void_p,
                                             ctypes.c_void_p, ctypes.c_ulong, ctypes.c_ulong, ctypes.c_ulong]
    kernel.DeleteTimerQueueTimer.argtypes = [ctypes.c_void_p, ctypes.c_void_p, ctypes.c_void_p]
    handle = ctypes.c_void_p()
    target = ctypes.cast(ctypes.pythonapi.PyErr_SetInterrupt, ctypes.c_void_p)
    signal.signal(signal.SIGINT, signal.default_int_handler)
    if not kernel.CreateTimerQueueTimer(ctypes.byref(handle), None, target, None, int(seconds * 1000), 0, 0):
        return lambda: None
    return lambda: (signal.signal(signal.SIGINT, signal.SIG_IGN), kernel.DeleteTimerQueueTimer(None, handle, None))


def main() -> int:
    """The hook, refusing the call when it runs past DEADLINE seconds (a slow rule, a long command or a slow git status
    of a tree a restore lands in, which the refusal names)."""
    disarm = _arm(DEADLINE)
    try:
        code = _decide()
        disarm()
    except KeyboardInterrupt:
        disarm()
        print(_late(), file=sys.stderr)
        return 2
    return code


def _decide() -> int:
    sys.path[:] = [p for p in sys.path if p and Path(p).resolve() != _HERE]
    sys.path.insert(0, str(_HERE.parents[1]))
    try:
        from plugin.hooks import deny_rules
    except Exception as exc:  # trap: rules that do not compile or import would exit 1 and the call run unread
        _unimported(exc)
    return deny_rules.main()


if __name__ == "__main__":
    sys.exit(main())
