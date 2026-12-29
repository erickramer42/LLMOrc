"""ui-run --build's compiler environment per build tree, printed by the command lanes.json ui_run.env names for it."""

import os
import re
import shlex
import shutil
import subprocess
from pathlib import Path
from typing import Callable, Optional

from agent_tools import mutants
from agent_tools.ui_run import Plan, UiRunError

NAME = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")
GENERATOR = re.compile(r"^CMAKE_GENERATOR:INTERNAL=(.*)$", re.MULTILINE)
DRIVE = re.compile(r"^/([A-Za-z])(?:/|$)")
DEV_SHELL = frozenset({
    "INCLUDE", "LIB", "LIBPATH", "EXTERNAL_INCLUDE", "PLATFORM", "PREFERREDTOOLARCHITECTURE", "DEVENVDIR",
    "VSINSTALLDIR", "VCINSTALLDIR", "VCIDEINSTALLDIR", "VCTOOLSINSTALLDIR", "VCTOOLSREDISTDIR", "VCTOOLSVERSION",
    "VISUALSTUDIOVERSION", "UCRTVERSION", "UNIVERSALCRTSDKDIR", "WINDOWSSDKDIR", "WINDOWSLIBPATH",
    "WINDOWSSDKLIBVERSION", "WINDOWSSDKVERSION", "WINDOWSSDKBINPATH", "WINDOWSSDKVERBINPATH", "EXTENSIONSDKDIR",
    "NETFXSDKDIR", "COMMANDPROMPTTYPE", "FRAMEWORKDIR", "FRAMEWORKDIR32", "FRAMEWORKDIR64", "FRAMEWORKVERSION",
    "FRAMEWORKVERSION32", "FRAMEWORKVERSION64", "FRAMEWORK40VERSION", "IFCPATH", "CL", "_CL_", "LINK", "_LINK_"})
DEV_PREFIXES = ("VSCMD_", "__VSCMD", "__DOTNET_")
DEV_PATH_ROOTS = ("VSINSTALLDIR", "WINDOWSSDKDIR", "UNIVERSALCRTSDKDIR", "FRAMEWORKDIR", "FRAMEWORKDIR32", "FRAMEWORKDIR64")


def _norm(path: str) -> str:
    return path.replace(chr(92), "/").rstrip("/").lower() + "/"


def scrub(env: dict) -> dict:
    """The environment without a Visual Studio developer shell's variables (CL, _CL_, LINK and _LINK_ flags included)
    and without the PATH entries under its install folders (a Windows PATH, ;-separated), so that a shell opened for
    one architecture does not leak into the other's build."""
    roots = [_norm(v) for k, v in env.items() if k.upper() in DEV_PATH_ROOTS and v.strip()]
    out = {}
    for key, value in env.items():
        up = key.upper()
        if up in DEV_SHELL or up.startswith(DEV_PREFIXES):
            continue
        if up == "PATH" and roots:
            value = ";".join(p for p in value.split(";") if not any(_norm(p).startswith(r) for r in roots))
        out[key] = value
    return out


def environment_block() -> str:
    """The process's environment block as Windows holds it (GetEnvironmentStringsW): NAME=value entries split by NUL,
    each name in its own case; empty off Windows or when the call gives nothing."""
    if os.name != "nt":
        return ""
    import ctypes
    kernel32 = ctypes.WinDLL("kernel32")
    kernel32.GetEnvironmentStringsW.restype = ctypes.c_void_p
    kernel32.FreeEnvironmentStringsW.argtypes = [ctypes.c_void_p]
    start = kernel32.GetEnvironmentStringsW()
    if not start:
        return ""
    try:
        units = ctypes.cast(start, ctypes.POINTER(ctypes.c_uint16))
        if not units[0]:
            return ""
        end = 0
        while units[end] or units[end + 1]:
            end += 1
        return ctypes.string_at(start, (end + 1) * 2).decode("utf-16-le", errors="replace")
    finally:
        kernel32.FreeEnvironmentStringsW(start)


def own_case(env: dict, block: str) -> dict:
    """`env` with each name in the case the environment block gives it. Python upper-cases os.environ's names on
    Windows, and a Git Bash script looks a name up by its exact case (printenv 'ProgramFiles(x86)'). A name the block
    does not hold stays as it is; a drive's =C:=... entry names no variable."""
    case: dict = {}
    for entry in block.split("\0"):
        name, eq, _ = entry.partition("=")
        if name and eq:
            case.setdefault(name.upper(), name)
    return {case.get(key.upper(), key): value for key, value in env.items()}


def generator(plan: Plan, tree: str) -> str:
    """The tree's CMake generator: a -G among the options for the main tree, else its CMakeCache.txt; empty when unknown."""
    opts = plan.options if tree == plan.build_dir else []
    for i, opt in enumerate(opts):
        if opt == "-G" and i + 1 < len(opts):
            return opts[i + 1]
        if opt.startswith("-G") and len(opt) > 2:
            return opt[2:].strip()
    cache = plan.repo / tree / "CMakeCache.txt"
    text = cache.read_text(encoding="utf-8", errors="replace") if cache.is_file() else ""
    found = GENERATOR.search(text)
    return found.group(1).strip() if found else ""


def parse(text: str) -> list:
    """The NAME, value pairs of `export NAME='value'` or `NAME=value` lines (shell quoting); ValueError names a bad line."""
    pairs = []
    for number, line in enumerate(text.splitlines(), 1):
        if not line.strip() or line.lstrip().startswith("#"):
            continue
        try:
            words = shlex.split(line, posix=True)
        except ValueError:
            words = []
        words = words[1:] if words[:1] == ["export"] else words
        name, eq, value = words[0].partition("=") if len(words) == 1 else ("", "", "")
        if not eq or not NAME.match(name):
            raise ValueError(f"line {number}, {line[:80]!r}")
        pairs.append((name, value))
    return pairs


def git_root(shell: str) -> Optional[Path]:
    """The Git for Windows folder that holds a Git Bash at <root>/bin/bash.exe or <root>/usr/bin/bash.exe; None for another
    shell."""
    path = Path(shell)
    if path.name.lower() not in ("bash.exe", "bash") or path.parent.name.lower() != "bin":
        return None
    root = path.parent.parent
    return root.parent if root.name.lower() == "usr" else root


def windows_path(value: str, which: Callable = shutil.which, run: Callable = subprocess.run,
                 root: Optional[Path] = None) -> str:
    """A PATH printed in Git Bash's /c/... form, back in Windows form: cygpath when there is one on PATH or beside the
    Git Bash (`root`), else drive letters, the Git folder's own /usr/bin, /mingw64/bin and such under `root`, and an
    entry that maps to no drive left out."""
    if not value.startswith("/"):
        return value
    beside = root / "usr" / "bin" / "cygpath.exe" if root else None
    cygpath = which("cygpath") or (str(beside) if beside and beside.is_file() else None)
    if cygpath:
        done = run([cygpath, "-w", "-p", value], capture_output=True, text=True, check=False)
        if done.returncode == 0 and done.stdout.strip():
            return done.stdout.strip()
    out = []
    for entry in (p for p in value.split(":") if p):
        if DRIVE.match(entry):
            out.append(DRIVE.sub(lambda m: m.group(1).upper() + ":/", entry))
        elif entry.startswith("/") and root:
            out.append(root.as_posix().rstrip("/") + entry)
    return ";".join(out)


def tree_key(tree: str) -> str:
    """A build folder as ui_run.env names it: no leading ./, no trailing separator, / for a backslash."""
    key = tree.replace(chr(92), "/").rstrip("/")
    while key.startswith("./"):
        key = key[2:].lstrip("/")
    return key


def command_for(plan: Plan, tree: str) -> Optional[list]:
    """The tree's ui_run.env command, its folder named as --build-dir or --x86-dir gave it (./build and build/ too)."""
    return plan.envs.get(tree_key(tree))


def tree_env(plan: Plan, tree: str, base: dict, run: Callable = subprocess.run, which: Optional[Callable] = None,
             windows: bool = os.name == "nt", bash: Optional[Callable] = None,
             block: Optional[Callable] = None) -> Optional[dict]:
    """The tree's own environment, or None to inherit the caller's: its command runs in the worktree from `base` without
    a developer shell's variables, each name in its own case (`block`, default environment_block), and what it prints
    goes on top. A command that fails or prints nothing stops the build. A bare `bash` runs as Git Bash by its full path
    (`bash`, default mutants.git_bash), never the System32 one (WSL)."""
    command = command_for(plan, tree)
    if not command or not windows or not generator(plan, tree).startswith("Ninja"):
        return None
    clean = scrub(base)
    label = f"{tree}'s environment command `{' '.join(command)}` (ui_run.env in lanes.json)"
    argv, root = list(command), None
    if argv[0] == "bash":
        try:
            argv[0] = (bash or mutants.git_bash)()
        except mutants.PlanError as exc:
            raise UiRunError(f"{label} cannot start: {exc}; the build stops") from None
        root = git_root(argv[0])
    try:
        done = run(argv, cwd=str(plan.repo), env=own_case(clean, (block or environment_block)()), capture_output=True,
                   encoding="utf-8", errors="replace", check=False)
    except OSError as exc:
        raise UiRunError(f"{label} cannot start: {exc}; the build stops") from None
    if done.returncode:
        tail = (done.stderr or "").strip().splitlines()[-1:]
        raise UiRunError(f"{label} exited {done.returncode}{': ' + tail[0] if tail else ''}; the build stops")
    try:
        pairs = parse(done.stdout or "")
    except ValueError as exc:
        raise UiRunError(f"{label} printed {exc}, not an export line; the build stops") from None
    if not pairs:
        raise UiRunError(f"{label} printed no environment; the build stops")
    out = dict(clean)
    for name, value in pairs:
        if name.upper() == "PATH":
            name, value = "PATH", windows_path(value, which or shutil.which, run, root)
        for key in [k for k in out if k.upper() == name.upper()]:
            del out[key]
        out[name] = value
    return out
