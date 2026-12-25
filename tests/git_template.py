"""A git fixture built once per process and copied for each test, with the absolute paths git keeps in a few files rewritten."""

import atexit
import os
import shutil
import stat
import tempfile
from pathlib import Path
from typing import Callable, Dict, Tuple


def writable(func, path, _exc):
    os.chmod(path, stat.S_IWRITE)
    func(path)


def build_once(cache: Dict[str, Tuple[Path, object]], key: str, build: Callable[[Path], object]) -> Tuple[Path, object]:
    """The folder `build` filled and what it returned, built on the first call for the key."""
    if key not in cache:
        folder = Path(tempfile.mkdtemp(prefix="llmorc-fixture-")).resolve()
        atexit.register(shutil.rmtree, folder, onerror=writable)
        cache[key] = (folder, build(folder))
    return cache[key]


def snapshot(cache: Dict[str, Tuple[Path, object]], key: str, source: Path, value: object) -> None:
    """A copy of source kept under the key, with the value a later test needs beside it."""
    folder = Path(tempfile.mkdtemp(prefix="llmorc-fixture-")).resolve()
    atexit.register(shutil.rmtree, folder, onerror=writable)
    copy_into(source, folder)
    cache[key] = (folder, value)


def _holds_paths(path: Path) -> bool:
    parent = path.parent
    if path.name == "gitdir":
        return parent.parent.name == "worktrees"
    if path.name == ".git":
        return path.is_file()
    return path.name == "config" and (parent.name == ".git" or (parent / "objects").is_dir())


def _copy(src, dst):
    if os.path.lexists(dst):
        os.chmod(dst, stat.S_IWRITE)
        os.unlink(dst)
    return shutil.copy2(src, dst)


def copy_into(src: Path, dst: Path) -> None:
    """The tree at src copied to dst, which may exist, then every worktree link, remote URL and worktree gitdir under it
    pointed at dst."""
    shutil.copytree(src, dst, dirs_exist_ok=True, copy_function=_copy)
    pairs = [(src.as_posix(), dst.as_posix()), (str(src), str(dst)),
             (str(src).replace("\\", "\\\\"), str(dst).replace("\\", "\\\\"))]
    for folder, _, names in os.walk(dst):
        for name in names:
            path = Path(folder, name)
            if not _holds_paths(path):
                continue
            text = path.read_text(encoding="utf-8")
            fresh = text
            for old, new in pairs:
                fresh = fresh.replace(old, new)
            if fresh != text:
                path.chmod(stat.S_IWRITE)
                path.unlink()
                path.write_text(fresh, encoding="utf-8")
