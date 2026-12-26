"""Build folders in tidy: the folders under a project's build root whose worktree is gone or is removed in the same pass (ADR-0176)."""

import os
from pathlib import Path

from agent_tools import build_home, tree_links

Row = tuple[str, str, bool, str, int]


def gb(size: int) -> str:
    return f"{size / 1024 ** 3:.1f} GB"


def _same(a: str, b: str) -> bool:
    return os.path.normcase(os.path.realpath(a)) == os.path.normcase(os.path.realpath(b))


def _marker(folder: Path) -> str:
    try:
        return (folder / build_home.MARKER).read_text(encoding="utf-8").strip()
    except OSError:
        return ""


def rows(home: build_home.Home, leaving: set[str]) -> list[Row]:
    """(name, path, act, reason, size) for each folder under the build root: removed when its worktree (the path in its
    .worktree marker) is gone or is one of `leaving`; kept when the worktree stays or the folder has no marker."""
    base = home.root / build_home.TREES
    if not base.is_dir():
        return []
    found = []
    for folder in sorted(base.iterdir(), key=lambda p: p.name):
        if not folder.is_dir() or tree_links.is_link(folder):
            continue
        where = _marker(folder)
        size = tree_links.tree_size(folder)
        if not where:
            found.append((folder.name, str(folder), False, "no worktree marker in it", size))
        elif not os.path.exists(where):
            found.append((folder.name, str(folder), True, f"its worktree {where} is gone ({gb(size)})", size))
        elif any(_same(where, t) for t in leaving):
            found.append((folder.name, str(folder), True, f"its worktree {where} is removed in this pass ({gb(size)})", size))
        else:
            found.append((folder.name, str(folder), False, f"its worktree {where} stays", size))
    return found


def remove(path: str) -> str:
    """A build folder removed when its worktree is gone by now, never through a link."""
    folder = Path(path)
    if not folder.is_dir() or tree_links.is_link(folder):
        return f"skipped {path}: not a build folder now"
    where = _marker(folder)
    if not where:
        return f"skipped {path}: no worktree marker now"
    if os.path.exists(where):
        return f"skipped {path}: its worktree {where} exists now"
    tree_links.remove_tree(folder)
    return f"removed build folder {path}"
