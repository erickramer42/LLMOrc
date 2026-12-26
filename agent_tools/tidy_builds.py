"""Build folders in tidy: the build root's trees whose worktree is gone or removed, build trees left in unregistered worktree folders, and build roots nothing points to (ADR-0173)."""

import os
import time
from pathlib import Path

from agent_tools import build_home, tree_links
from tasks import stop_writes

Row = tuple[str, str, bool, str, int]


def is_build(name: str, path: str, trees: tuple) -> bool:
    """A folder named as one of the project's build trees, or holding a CMakeCache.txt."""
    return name in trees or os.path.isfile(os.path.join(path, "CMakeCache.txt"))


def gb(size: int) -> str:
    return f"{size / 1024 ** 3:.1f} GB"


def _same(a: str, b: str) -> bool:
    return os.path.normcase(os.path.realpath(a)) == os.path.normcase(os.path.realpath(b))


def _marker(folder: Path) -> str:
    try:
        return (folder / build_home.MARKER).read_text(encoding="utf-8").strip()
    except OSError:
        return ""


def home_rows(home: build_home.Home, listed: list[str], leaving: set[str], days: int, now: float) -> list[Row]:
    """(key, path, act, reason, size) for each folder under the build root: removed when its worktree is gone, or is removed by this pass."""
    base = home.root / build_home.TREES
    if not base.is_dir():
        return []
    rows = []
    for folder in sorted(base.iterdir(), key=lambda p: p.name):
        if not folder.is_dir() or tree_links.is_link(folder):
            continue
        where = _marker(folder)
        size = tree_links.tree_size(folder)
        if not where:
            rows.append((folder.name, str(folder), False, "no worktree marker in it", size))
        elif not os.path.exists(where):
            rows.append((folder.name, str(folder), True, f"its worktree {where} is gone ({gb(size)})", size))
        elif not any(_same(where, t) for t in listed):
            rows.append((folder.name, str(folder), False, f"{where} exists but git does not list it: the orphan rule decides", size))
        elif any(_same(where, t) for t in leaving):
            rows.append((folder.name, str(folder), True, f"its worktree {where} is removed in this pass ({gb(size)})", size))
        else:
            rows.append((folder.name, str(folder), False, f"its worktree {where} stays", size))
    return rows


def orphan_rows(folder: Path, trees: tuple, listed: list[str], days: int, now: float) -> list[Row]:
    """(name, path, act, reason, size) for each build tree directly in a folder of the worktrees folder that git does not list: removed when unchanged for `days`."""
    rows = []
    if not folder.is_dir():
        return rows
    for orphan in sorted(folder.iterdir(), key=lambda p: p.name):
        if not orphan.is_dir() or tree_links.is_link(orphan) or any(_same(str(orphan), t) for t in listed):
            continue
        for entry in sorted(orphan.iterdir(), key=lambda p: p.name):
            path = str(entry)
            if tree_links.is_link(path) or not entry.is_dir() or not is_build(entry.name, path, trees):
                continue
            size, age = tree_links.tree_size(path), (now - tree_links.newest(path)) / 86400
            label = f"{orphan.name}/{entry.name}"
            if age < days:
                rows.append((label, path, False, f"build tree changed {age:.1f} days ago, under {days} ({gb(size)})", size))
            else:
                rows.append((label, path, True, f"build tree of a folder git does not list, unchanged for {age:.0f} days ({gb(size)})", size))
    return rows


def unused_roots(home: build_home.Home, state: Path | None, listed: list[str]) -> list[Row]:
    """(root, path, act, reason, size) for each earlier build root nothing points to now; listed for the owner, never removed."""
    if state is None:
        return []
    book = state / build_home.ROOTS_FILE
    try:
        known = {line.strip() for line in book.read_text(encoding="utf-8").splitlines() if line.strip()}
    except OSError:
        known = set()
    rows = []
    for text in sorted(known):
        root = Path(text)
        if _same(text, str(home.root)) or not root.is_dir():
            continue
        if any(_points_into(t, home.trees, root) for t in listed):
            continue
        size = tree_links.tree_size(root)
        rows.append((root.name or text, text, False, f"an earlier build root that no worktree links into; remove it by hand when you are done with it ({gb(size)})", size))
    return rows


def _points_into(worktree: str, trees: tuple, root: Path) -> bool:
    for name in trees:
        link = os.path.join(worktree, name)
        if tree_links.is_link(link) and os.path.normcase(os.path.realpath(link)).startswith(os.path.normcase(os.path.realpath(root)) + os.sep):
            return True
    return False


def remove_home(path: str, root: Path) -> str:
    """A build root's tree folder removed: links in its worktree that point into it first (as links), then the folder, never through a link."""
    folder = Path(path)
    if not folder.is_dir() or tree_links.is_link(folder):
        return f"skipped {path}: not a build folder now"
    where = _marker(folder)
    if where and os.path.isdir(where):
        for entry in os.scandir(where):
            if tree_links.is_link(entry.path) and _same(entry.path, str(folder / entry.name)):
                tree_links.unlink_link(entry.path)
    tree_links.remove_tree(folder)
    return f"removed build folder {path}"


def remove_orphan_tree(path: str, trees: tuple, listed: list[str]) -> str:
    parent = os.path.dirname(path)
    if tree_links.is_link(path) or not os.path.isdir(path):
        return f"skipped {path}: not a real folder now"
    if any(_same(parent, t) for t in listed):
        return f"skipped {path}: git lists its worktree now"
    if not is_build(os.path.basename(path), path, trees):
        return f"skipped {path}: not a build tree"
    tree_links.remove_tree(path)
    return f"removed build tree {path}"


def stamp() -> float:
    return time.time()


def guard(project: str) -> None:
    stop_writes.check("tidy apply builds", project)
