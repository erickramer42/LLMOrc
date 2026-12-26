"""Links to folders and their safe removal: a directory junction on Windows, a symlink elsewhere, and a removal that never follows one."""

import os
import stat
import subprocess
from pathlib import Path

SIZE_CAP = 2_000_000


def is_junction(path: str) -> bool:
    if hasattr(os.path, "isjunction"):
        return os.path.isjunction(path)
    try:
        return bool(getattr(os.lstat(path), "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT)
    except OSError:
        return False


def is_link(path) -> bool:
    return os.path.islink(path) or is_junction(str(path))


def make_link(link: Path, target: Path) -> None:
    """A junction (no admin rights) on Windows, a symlink elsewhere; `target` is an existing folder."""
    if os.name != "nt":
        os.symlink(target, link, target_is_directory=True)
        return
    try:
        import _winapi
        _winapi.CreateJunction(str(target), str(link))
    except (ImportError, AttributeError, OSError):
        done = subprocess.run(["cmd", "/c", "mklink", "/J", str(link), str(target)], capture_output=True, check=False)
        if done.returncode != 0:
            said = done.stdout.decode("utf-8", "replace").strip()[:200]
            raise OSError(f"mklink /J failed: {said}") from None


def points_to(link, target) -> bool:
    return os.path.normcase(os.path.realpath(link)) == os.path.normcase(os.path.realpath(target))


def unlink_link(path) -> None:
    """Removes a link as itself, never its target's content."""
    path = str(path)
    if is_junction(path):
        os.rmdir(path)
        return
    try:
        os.unlink(path)
    except PermissionError:
        os.chmod(path, stat.S_IWRITE)
        os.unlink(path)
    except IsADirectoryError:
        os.rmdir(path)


def _remove_file(path: str) -> None:
    try:
        os.unlink(path)
    except PermissionError:
        os.chmod(path, stat.S_IWRITE)
        os.unlink(path)


def remove_tree(path) -> None:
    """Removes a folder and what it holds; a link inside it, or the path itself, is removed as a link and never followed."""
    path = str(path)
    if is_link(path):
        unlink_link(path)
        return
    with os.scandir(path) as found:
        entries = list(found)
    for entry in entries:
        if is_link(entry.path):
            unlink_link(entry.path)
        elif entry.is_dir(follow_symlinks=False):
            remove_tree(entry.path)
        else:
            _remove_file(entry.path)
    os.rmdir(path)


def _entries(path: str) -> list:
    try:
        with os.scandir(path) as found:
            return list(found)
    except OSError:
        return []


def tree_size(path, cap: int = SIZE_CAP) -> int:
    """Bytes in the files under a folder, links not followed; stops counting after `cap` entries."""
    total, seen, pending = 0, 0, [str(path)]
    while pending and seen <= cap:
        for entry in _entries(pending.pop()):
            seen += 1
            if is_link(entry.path):
                continue
            try:
                if entry.is_dir(follow_symlinks=False):
                    pending.append(entry.path)
                else:
                    total += entry.stat(follow_symlinks=False).st_size
            except OSError:
                continue
    return total


def newest(path) -> float:
    """The newest modification time in a folder, links not followed."""
    best = os.lstat(str(path)).st_mtime
    pending, seen = [str(path)], 0
    while pending and seen <= SIZE_CAP:
        for entry in _entries(pending.pop()):
            seen += 1
            try:
                best = max(best, entry.stat(follow_symlinks=False).st_mtime)
                if entry.is_dir(follow_symlinks=False) and not is_link(entry.path):
                    pending.append(entry.path)
            except OSError:
                continue
    return best
