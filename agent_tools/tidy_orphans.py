"""Orphan folders and loose files under a repository's agent worktrees folder, with the build trees their links point to (ADR-0156)."""

import os
import stat
import subprocess
from pathlib import Path

from agent_tools import owner, prune, tidy_builds, tree_links
from tasks import stop_writes

FOLDER = Path(".claude") / "worktrees"


def _junction(path: str) -> bool:
    if hasattr(os.path, "isjunction"):
        return os.path.isjunction(path)
    try:
        return bool(getattr(os.lstat(path), "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT)
    except OSError:
        return False


def _is_link(path: str) -> bool:
    return os.path.islink(path) or _junction(path)


def _entries(path) -> list[os.DirEntry]:
    with os.scandir(path) as found:
        return list(found)


def _same(a: str, b: str) -> bool:
    return os.path.normcase(os.path.realpath(a)) == os.path.normcase(os.path.realpath(b))


def registered(root: Path, run) -> list[str]:
    return [t.path for t in owner.parse_trees(prune._git(root, ["worktree", "list", "--porcelain"], run))]


def _listed(path: str, trees: list[str]) -> bool:
    return any(_same(path, t) for t in trees)


def _target(link: str, name: str, root: Path) -> str | None:
    """The build tree a link points at when it is a real folder named for the orphan (or holding one by that name) and outside the repository."""
    try:
        target = os.path.realpath(link, strict=True)
    except OSError:
        return None
    if not os.path.isdir(target) or _is_link(target):
        return None
    here = os.path.normcase(os.path.realpath(root))
    low = os.path.normcase(target)
    if low == here or here.startswith(low + os.sep) or low.startswith(here + os.sep):
        return None
    names = {os.path.normcase(os.path.basename(target)), os.path.normcase(os.path.basename(os.path.dirname(target)))}
    return target if os.path.normcase(name) in names else None


def _real(entry: os.DirEntry, now: float) -> str:
    size = tree_links.tree_size(entry.path)
    age = (now - tree_links.newest(entry.path)) / 86400
    return f"holds the real folder {entry.name} ({tidy_builds.gb(size)}, changed {age:.0f} days ago)"


def _inspect(path: Path, root: Path, trees: tuple | None = None, now: float = 0.0) -> tuple[str, float, list[str]]:
    """Why the folder stays (empty when it holds only links and files), its newest time, the build trees its links name;
    with `trees`, a real build tree there is no source and is left to its own rule, the folder staying."""
    newest, builds, kept = path.lstat().st_mtime, [], 0
    for entry in _entries(path):
        full = entry.path
        newest = max(newest, os.lstat(full).st_mtime)
        if _is_link(full):
            found = _target(full, path.name, root)
            if found and found not in builds:
                builds.append(found)
                newest = max(newest, os.lstat(found).st_mtime)
        elif entry.is_dir(follow_symlinks=False):
            if trees is not None and tidy_builds.is_build(entry.name, full, trees):
                kept += 1
                continue
            return _real(entry, now), newest, builds
    if kept:
        return f"holds {kept} build tree{'s' * (kept != 1)} (listed apart) and files that stay", newest, builds
    return "", newest, builds


def scan(root: Path, days: int, now: float, run, trees: tuple | None = None) -> list[tuple[str, str, str, bool, str, list[str]]]:
    """(kind, name, path, act, reason, builds) for each folder and loose file directly in the agent worktrees folder that git does not list."""
    folder = root / FOLDER
    if not folder.is_dir():
        return []
    trees = registered(root, run)
    found = []
    for entry in sorted(_entries(folder), key=lambda e: e.name):
        path = Path(entry.path)
        if _listed(entry.path, trees):
            continue
        folded = entry.is_dir(follow_symlinks=False) and not _is_link(entry.path)
        kind = "orphan" if folded else "loose"
        try:
            why, newest, builds = _inspect(path, root, trees, now) if folded else ("", path.lstat().st_mtime, [])
        except OSError as exc:
            found.append((kind, entry.name, entry.path, False, f"cannot read it: {exc}", []))
            continue
        age = (now - newest) / 86400
        if why:
            found.append((kind, entry.name, entry.path, False, why, []))
        elif age < days:
            found.append((kind, entry.name, entry.path, False, f"changed {age:.1f} days ago, under {days}", []))
        elif folded:
            more = f", with {len(builds)} build tree{'s' * (len(builds) != 1)}" if builds else ""
            found.append((kind, entry.name, entry.path, True, f"no git worktree, only links and files, unchanged for {age:.0f} days{more}", builds))
        else:
            found.append((kind, entry.name, entry.path, True, f"a loose file unchanged for {age:.0f} days", []))
    return found


def _unlink(path: str) -> None:
    """Removes a file or a link as itself, never its target."""
    if _junction(path):
        os.rmdir(path)
        return
    try:
        os.unlink(path)
    except PermissionError:
        os.chmod(path, stat.S_IWRITE)
        os.unlink(path)
    except IsADirectoryError:
        os.rmdir(path)


def _remove(item, root: Path, run) -> str:
    path = item.path
    if _listed(path, registered(root, run)):
        return f"skipped {item.kind} {item.name}: git lists it as a worktree now"
    if item.kind == "loose":
        _unlink(path)
        return f"removed loose file {item.name}"
    builds = []
    for entry in _entries(path):
        if _is_link(entry.path):
            found = _target(entry.path, item.name, root)
            if found and found not in builds:
                builds.append(found)
        elif entry.is_dir(follow_symlinks=False):
            return f"skipped orphan {item.name}: it holds the real folder {entry.name} now"
    for entry in _entries(path):
        _unlink(entry.path)
    os.rmdir(path)
    for found in builds:
        tree_links.remove_tree(found)
    return f"removed orphan {item.name} and {len(builds)} build tree{'s' * (len(builds) != 1)}"


def apply(answer, run=None) -> tuple[list[str], int]:
    """Removes each marked orphan folder (links as links, then the build trees they named) and loose file that git still does not list."""
    stop_writes.check("tidy apply orphans", answer.project)
    run = run or subprocess.run
    done, failed = [], 0
    for item in (i for i in answer.items if i.act and i.source == "orphan"):
        try:
            done.append(_remove(item, answer.root, run))
        except (OSError, prune.PruneError) as exc:
            done.append(f"failed {item.kind} {item.name}: {exc}")
            failed += 1
    return done, failed
