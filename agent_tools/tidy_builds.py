"""Build folders in tidy: the folders under a project's build root whose worktree is gone or is removed in the same pass (ADR-0176)."""

import os
import time
from pathlib import Path

from agent_tools import build_home, lane_config, owner, tree_links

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


class OldRootError(lane_config.LaneConfigError):
    """An old root cannot be judged; the message names the fix."""


def _norm(path) -> str:
    return os.path.normcase(os.path.realpath(path))


def _inside(inner: str, outer: str) -> bool:
    return inner == outer or inner.startswith(outer.rstrip(os.sep) + os.sep)


def _target(link: str) -> str:
    """Where a link points, read as the link itself; OSError when it cannot be read."""
    where = os.readlink(link)
    if where.startswith("\\\\?\\"):
        where = where[4:]
    return _norm(os.path.join(os.path.dirname(link), where))


def live_targets(root: Path, run) -> set[str]:
    """Where every link directly in a worktree git lists points (junctions read, never followed). OldRootError when git
    or a link cannot be read: no old folder is judged unused then."""
    try:
        done = run(["git", "--no-optional-locks", "-C", str(root), "worktree", "list", "--porcelain"],
                   capture_output=True, check=False)
    except OSError as exc:
        raise OldRootError(f"git worktree list could not run ({exc})") from None
    if done.returncode != 0:
        raise OldRootError("git worktree list failed")
    trees = owner.parse_trees((done.stdout or b"").decode("utf-8", "replace"))
    if not trees:
        raise OldRootError("git worktree list gave no worktree")
    found = set()
    for tree in trees:
        if not os.path.isdir(tree.path):
            continue
        try:
            with os.scandir(tree.path) as entries:
                links = [e.path for e in entries if tree_links.is_link(e.path)]
            found.update(_target(link) for link in links)
        except OSError as exc:
            raise OldRootError(f"a link in worktree {tree.path} cannot be read ({exc})") from None
    return found


def _last_write(folder: Path) -> float | None:
    """The newest modification time under a folder, links not followed; None when the folder is too large to read whole."""
    best = os.lstat(folder).st_mtime
    pending, seen = [str(folder)], 0
    while pending:
        with os.scandir(pending.pop()) as entries:
            for entry in entries:
                seen += 1
                if seen > tree_links.SIZE_CAP:
                    return None
                best = max(best, entry.stat(follow_symlinks=False).st_mtime)
                if entry.is_dir(follow_symlinks=False) and not tree_links.is_link(entry.path):
                    pending.append(entry.path)
    return best


def _stamp(when: float) -> str:
    return time.strftime("%Y-%m-%d %H:%M", time.localtime(when))


def _judge(folder: Path, home: build_home.Home, now: float, targets: set[str] | str) -> tuple[bool, str]:
    """(act, reason) for one folder of an old root."""
    if isinstance(targets, str):
        return False, f"{targets}: no old folder is removed"
    try:
        when = _last_write(folder)
    except OSError as exc:
        return False, f"its last write cannot be read ({exc})"
    if when is None:
        return False, "too many files to read its last write"
    days = (now - when) / 86400
    here = _norm(folder)
    held = next((t for t in targets if _inside(t, here) or _inside(here, t)), None)
    if held:
        return False, f"last written {_stamp(when)}; a live worktree's build link points to {held}"
    if days < home.idle_days:
        return False, f"last written {_stamp(when)} ({days:.1f} days ago), under {home.idle_days:g}"
    return True, f"last written {_stamp(when)} ({days:.0f} days ago), not a live worktree's build link"


def _check_roots(home: build_home.Home) -> None:
    live = _norm(home.root)
    for old in home.old_roots:
        if _inside(live, _norm(old)):
            raise OldRootError(f"build_home.old_roots names {old}, which is or holds the root {home.root}: fix lanes.json")


def old_rows(home: build_home.Home, repo: Path, now: float, run) -> list[Row]:
    """(name, path, act, reason, size) for each folder directly under an old root: removed when unwritten for the idle
    days and no live worktree's link points into it; a link is kept and never followed; unreadable git or links keep all."""
    _check_roots(home)
    found, targets = [], None
    for old in home.old_roots:
        if not old.is_dir():
            continue
        try:
            folders = sorted((f for f in old.iterdir() if f.is_dir() or tree_links.is_link(f)), key=lambda p: p.name)
        except OSError as exc:
            found.append((str(old), str(old), False, f"cannot be listed ({exc})", 0))
            continue
        for folder in folders:
            if tree_links.is_link(folder):
                found.append((folder.name, str(folder), False, "a link, never followed", 0))
                continue
            if targets is None:
                try:
                    targets = live_targets(repo, run)
                except OldRootError as exc:
                    targets = str(exc)
            act, reason = _judge(folder, home, now, targets)
            size = tree_links.tree_size(folder)
            found.append((folder.name, str(folder), act, f"{reason} ({gb(size)})" if act else reason, size))
    return found


def remove_old(path: str, home: build_home.Home, repo: Path, now: float, run) -> str:
    """An old-root folder removed when it is still idle and unused by now, never through a link."""
    folder = Path(path)
    if not folder.is_dir() or tree_links.is_link(folder):
        return f"skipped {path}: not a build folder now"
    if _norm(folder.parent) not in {_norm(o) for o in home.old_roots}:
        return f"skipped {path}: not directly in an old root"
    try:
        _check_roots(home)
        act, reason = _judge(folder, home, now, live_targets(repo, run))
    except OldRootError as exc:
        return f"skipped {path}: {exc}"
    if not act:
        return f"skipped {path}: {reason}"
    tree_links.remove_tree(folder)
    return f"removed old build folder {path}"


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
