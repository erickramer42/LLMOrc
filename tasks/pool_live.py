"""Whether the pool's pass is running: its operating-system lock on the project's lock file, which the system frees when the process ends."""

import os
from pathlib import Path

if os.name == "nt":
    import msvcrt
else:
    import fcntl


def flock(handle, take: bool) -> None:
    if os.name == "nt":
        handle.seek(0)
        msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK if take else msvcrt.LK_UNLCK, 1)
    else:
        fcntl.flock(handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB if take else fcntl.LOCK_UN)


def lock_path(board_dir: Path, project: str) -> Path:
    return board_dir.parent / "worker_pool" / f"{project}.lock"


def dead(path: Path) -> bool:
    """True when a pass ran here once and none runs now; a project that never ran a pass has no file and no answer."""
    if not path.is_file():
        return False
    try:
        with open(path, "a+b") as handle:
            try:
                flock(handle, True)
            except OSError:
                return False
            flock(handle, False)
    except OSError:
        return False
    return True
