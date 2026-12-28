"""ui-run --build's compiler environment per build tree, printed by the command lanes.json ui_run.env names for it."""

import os
import re
import shlex
import shutil
import subprocess
from typing import Callable, Optional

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
DEV_PATH_ROOTS =("VSINSTALLDIR", "WINDOWSSDKDIR", "UNIVERSALCRTSDKDIR", "FRAMEWORKDIR", "FRAMEWORKDIR32", "FRAMEWORKDIR64")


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


def windows_path(value: str, which: Callable = shutil.which, run: Callable = subprocess.run) -> str:
    """A PATH printed in Git Bash's /c/... form, back in Windows form: cygpath when there is one, else drive letters."""
    if not value.startswith("/"):
        return value
    cygpath = which("cygpath")
    if cygpath:
        done = run([cygpath, "-w", "-p", value], capture_output=True, text=True, check=False)
        if done.returncode == 0 and done.stdout.strip():
            return done.stdout.strip()
    return ";".join(DRIVE.sub(lambda m: m.group(1).upper() + ":/", p) for p in value.split(":") if p)


def tree_env(plan: Plan, tree: str, base: dict, run: Callable = subprocess.run, which: Optional[Callable] = None,
             windows: bool = os.name == "nt") -> Optional[dict]:
    """The tree's own environment, or None to inherit the caller's: its command runs in the worktree from `base` without
    a developer shell's variables, and what it prints goes on top. A command that fails or prints nothing stops the build."""
    command = plan.envs.get(tree)
    if not command or not windows or not generator(plan, tree).startswith("Ninja"):
        return None
    clean = scrub(base)
    label = f"{tree}'s environment command `{' '.join(command)}` (ui_run.env in lanes.json)"
    try:
        done = run(command, cwd=str(plan.repo), env=clean, capture_output=True, encoding="utf-8", errors="replace",
                   check=False)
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
            name, value = "PATH", windows_path(value, which or shutil.which, run)
        for key in [k for k in out if k.upper() == name.upper()]:
            del out[key]
        out[name] = value
    return out
