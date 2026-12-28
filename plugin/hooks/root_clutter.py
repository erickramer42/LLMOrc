"""PreToolUse hook on Write and shell redirects: refuses a new untracked, non-ignored log, draft or scratch file at a repository's root, naming the out folder it belongs in (ADR-0156)."""

import os
import re
import subprocess
import sys
from pathlib import Path
from typing import List, Optional, Tuple

_HERE = Path(__file__).resolve().parent
sys.path[:] = [p for p in sys.path if p and Path(p).resolve() != _HERE]
sys.path.insert(0, str(_HERE.parents[1]))

from plugin import coord_text  # noqa: E402
from plugin.hooks import common, shell_text  # noqa: E402
from tasks import root_files  # noqa: E402
from tasks.projects import ProjectError  # noqa: E402

SHELL_TOOLS = ("Bash", "PowerShell")
CLUTTER_EXT = {".log", ".md", ".txt", ".ps1", ".tmp", ".bak", ".out", ".err", ".diff", ".patch"}
CLUTTER_NAME = re.compile(r"^_?(tmp|temp|scratch)([-_.]|$)", re.I)
REDIRECT = re.compile(r"""(?<![<>&])\d?>>?\s*(?!&)(["']?)([^\s"'|;&<>()]+)\1""")
TEE = re.compile(r"""\btee\s+(?:-a\s+)?(["']?)([^\s"'|;&<>]+)\1""")
REQUIREMENTS = re.compile(r"^requirements[\w.-]*\.txt$", re.I)
SKIP = re.compile(r"[$`*?]|^/dev/|^nul$|^\$null$", re.I)


def clutter(name: str) -> bool:
    return not root_files.kept(name) and not REQUIREMENTS.match(name) and (Path(name).suffix.lower() in CLUTTER_EXT or bool(CLUTTER_NAME.match(name)))


def targets(data: dict) -> List[str]:
    """The paths the call writes: Write's file, or a shell command's redirect and tee targets."""
    tool, given = data.get("tool_name", ""), common.tool_input(data)
    if tool == "Write":
        return [common.text(given.get("file_path"))]
    if tool in SHELL_TOOLS:
        command = shell_text.live(common.text(given.get("command")), tool == "PowerShell", targets=True)
        return [m.group(2) for rx in (REDIRECT, TEE) for m in rx.finditer(command)]
    return []


CD = re.compile(r"""(?:^|[;&|(]\s*)cd\s+("[^"\n]+"|'[^'\n]+'|[^\s;&|()]+)(?=[ \t]*(?:&&|;|\|\|))""")


MSYS_DRIVE = re.compile(r"^/([A-Za-z])(?:/|$)")


def entered(base: str, folder: str) -> str:
    """The folder a cd to folder from base reaches; base when that is no folder, as the cd fails and the shell stays (on
    Windows a shell path `/x/dir` is the drive path `X:/dir`; an MSYS mount such as /tmp is no folder there)."""
    folder = os.path.expanduser(folder)
    if sys.platform == "win32":
        drive = MSYS_DRIVE.match(folder)
        if drive:
            folder = f"{drive.group(1).upper()}:/{folder[3:]}"
    reached = os.path.abspath(os.path.join(base, folder))
    return reached if os.path.isdir(reached) else base


def scope_end(command: str, at: int) -> int:
    """The index of the `)` that closes the group a cd ending at `at` runs in (a subshell or substitution, whose cd ends with
    it), the command's length when it runs in none."""
    depth = 0
    for i in range(at, len(command)):
        if command[i] == "(":
            depth += 1
        elif command[i] == ")":
            if not depth:
                return i
            depth -= 1
    return len(command)


def located(data: dict, cwd: str) -> List[Tuple[str, str]]:
    """Each path the call writes with the folder it is read from: the call's own, or for a shell command the folder the last cd
    before the redirect or tee names, of those whose group the redirect is still in (a cd inside parentheses gives no base after
    them). A cd to a path built from a variable gives none, so that write is left unread; a cd - is read as the call's cwd."""
    tool, given = data.get("tool_name", ""), common.tool_input(data)
    if tool not in SHELL_TOOLS:
        return [(path, cwd) for path in targets(data)]
    command = shell_text.live(common.text(given.get("command")), tool == "PowerShell", targets=True)
    moves = [(m.start(), scope_end(command, m.end()), m.group(1).strip("\"'")) for m in CD.finditer(command)]
    out = []
    for found in sorted((m for rx in (REDIRECT, TEE) for m in rx.finditer(command)), key=lambda m: m.start()):
        base = cwd
        for at, end, folder in moves:
            if at < found.start() < end:
                base = cwd if folder in ("-", "~-") else None if base is None or SKIP.search(folder) else entered(base, folder)
        if base is not None:
            out.append((found.group(2), base))
    return out


def _git(folder: str, *args: str) -> Optional[subprocess.CompletedProcess]:
    try:
        return subprocess.run(["git", "--no-optional-locks", "-C", folder, *args], capture_output=True, text=True, timeout=10)
    except (OSError, subprocess.SubprocessError):
        return None


def root_of(path: str, cwd: str) -> Optional[str]:
    """The repository root when path is a new, not ignored file directly in it, else None."""
    if not path or SKIP.search(path):
        return None
    full = os.path.abspath(os.path.join(cwd, os.path.expanduser(path)))
    folder = os.path.dirname(full)
    if os.path.lexists(full) or not os.path.isdir(folder):
        return None
    top = _git(folder, "rev-parse", "--show-toplevel")
    if top is None or top.returncode != 0 or os.path.normcase(os.path.realpath(top.stdout.strip())) != os.path.normcase(os.path.realpath(folder)):
        return None
    ignored = _git(folder, "check-ignore", "-q", "--", full)
    return None if ignored is None or ignored.returncode == 0 else top.stdout.strip()


def out_folder(ns, root: str) -> Optional[str]:
    try:
        return coord_text.scratch_folder(common.load(ns), Path(root))
    except (ProjectError, ValueError):
        return None


def main(argv=None) -> int:
    ns = common.parse(argv)
    data = common.stdin_json()
    cwd = common.text(data.get("cwd")) or os.getcwd()
    for path, base in located(data, cwd):
        root = root_of(path, base)
        if root is not None and clutter(os.path.basename(path)):
            where = out_folder(ns, root)
            fix = f"write it in `{where}`" if where else "write it in the project's out folder (coordination.scratch_dir)"
            print(f"denied: {os.path.basename(path)} would be a new untracked file at the repository root {root}; "
                  f"logs, PR bodies, scratch and drafts go only to the out folder, so {fix}", file=sys.stderr)
            return 2
    return 0


if __name__ == "__main__":
    sys.exit(main())
