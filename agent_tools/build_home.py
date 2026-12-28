"""Build folders kept off a worktree's own drive: each named tree in a worktree is a link to a folder under the project's build root, and the build's compiler cache sits beside them (ADR-0176)."""

import hashlib
import os
import subprocess
from dataclasses import dataclass
from pathlib import Path
from typing import Callable

from agent_tools import lane_config, posix_ps, tree_links

MARKER = ".worktree"
TREES = "trees"
CACHE = "sccache"
CACHE_ENV = "SCCACHE_DIR"


@dataclass(frozen=True)
class Home:
    root: Path
    trees: tuple
    old_roots: tuple = ()
    idle_days: float = 1.0

    def env(self) -> dict:
        return {CACHE_ENV: (self.root / CACHE).as_posix()}

    def folder(self, worktree) -> Path:
        return self.root / TREES / key(worktree)


def of(proj, environ=None) -> Home | None:
    """The project's build_home setting, None when lanes.json has none. Its old roots are the listed ones and the folders the
    variable old_roots_env names holds (none when it is unset)."""
    section = lane_config.build_home(proj)
    if not section:
        return None
    environ = os.environ if environ is None else environ
    named = (environ.get(section.get("old_roots_env", "")) or "").split(os.pathsep)
    olds = [*section.get("old_roots", []), *(r.strip() for r in named if r.strip())]
    return Home(Path(section["root"]).expanduser(), tuple(section["trees"]),
                tuple(Path(r).expanduser() for r in olds), float(section.get("idle_days", 1)))


def key(worktree) -> str:
    """The worktree's folder name and a short hash of its full path."""
    full = os.path.normcase(os.path.realpath(worktree)).replace("\\", "/")
    return f"{Path(worktree).name}-{hashlib.sha1(full.encode('utf-8')).hexdigest()[:8]}"


def _users(path: Path, proc: str = "/proc", run: Callable = subprocess.run) -> bool | None:
    """Whether a process has its working directory in path: read from /proc, else (macOS, the BSDs) from lsof, None when
    lsof cannot tell. Windows answers False: its rename of a folder in use fails, and _swap says so."""
    if not Path(proc).is_dir():
        return posix_ps.users(path, run) if os.name != "nt" else False
    prefix = os.path.realpath(path)
    for entry in os.scandir(proc):
        if not entry.name.isdigit():
            continue
        try:
            cwd = os.readlink(f"{proc}/{entry.name}/cwd")
        except OSError:
            continue
        if cwd == prefix or cwd.startswith(prefix + os.sep):
            return True
    return False


def _swap(link: Path, target: Path, busy: Callable[[Path], bool | None]) -> str:
    moved = link.with_name(f"{link.name}.moving-{os.getpid()}")
    using = busy(link)
    if using is None:
        return f"left {link}: cannot tell whether a process uses it (lsof gave no answer)"
    if using:
        return f"left {link}: a process uses it"
    try:
        link.rename(moved)
    except OSError as exc:
        return f"left {link}: in use ({exc})"
    try:
        tree_links.make_link(link, target)
    except OSError as exc:
        moved.rename(link)
        return f"left {link}: the link failed ({exc})"
    tree_links.remove_tree(moved)
    return f"moved {link} to {target} (the old folder is removed)"


def _one(link: Path, target: Path, held: bool, busy: Callable[[Path], bool | None]) -> str:
    if tree_links.is_link(link):
        if tree_links.points_to(link, target):
            return ""
        tree_links.unlink_link(link)
    elif os.path.lexists(link):
        if not link.is_dir():
            return f"left {link}: not a folder"
        if not held:
            return f"left {link}: a real build folder, and the build slot is not held"
        target.mkdir(parents=True, exist_ok=True)
        return _swap(link, target, busy)
    target.mkdir(parents=True, exist_ok=True)
    tree_links.make_link(link, target)
    return f"linked {link} to {target}"


def ensure(home: Home, worktree: Path, held: bool, busy: Callable[[Path], bool | None] = _users) -> list[str]:
    """Each named tree of the worktree is a link to its folder under the build root; a real build folder is replaced
    only while the build slot is held and nothing is known to use it, else (in use, or busy cannot tell) it is left and
    said. The lines say what changed."""
    folder = home.folder(worktree)
    said = []
    try:
        folder.mkdir(parents=True, exist_ok=True)
        (folder / MARKER).write_text(f"{worktree}\n", encoding="utf-8")
    except OSError as exc:
        return [f"build home {folder} cannot be written: {exc}"]
    for name in home.trees:
        try:
            line = _one(worktree / name, folder / name, held, busy)
        except OSError as exc:
            line = f"left {worktree / name}: {exc}"
        if line:
            said.append(line)
    return said


def attach(lock, proj, tree, say: Callable[[str], None]) -> None:
    """Gives a build lock the project's build home: the tree links made as the place is claimed, and the compiler cache
    folder in the environment of what the lock runs and of this process. A project without a setting changes nothing."""
    home = of(proj) if lock is not None else None
    if home is None:
        return
    lock.env_extra = home.env()
    worktree = Path(tree)

    def prepare() -> None:
        os.environ.update(home.env())
        for line in ensure(home, worktree, True):
            say(f"build-home: {line}")

    lock.prepare = prepare
