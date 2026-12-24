"""A crashed holder's lock file broken with no window where two holders both hold it, one break at a time."""

import contextlib
import hashlib
import os
import tempfile
import time
from pathlib import Path

from tasks import pool_live

FOLDER = "llmorc-lock-breaks"


def breaker(lock: Path) -> Path:
    """The file whose OS lock a break of this lock holds: one per lock path, outside the lock's folder, so a repo's
    folder gains no file, and the OS drops the hold when its holder dies, so a crashed break never blocks the next."""
    key = hashlib.sha256(os.path.normcase(os.path.abspath(lock)).encode("utf-8")).hexdigest()[:24]
    folder = Path(tempfile.gettempdir()) / FOLDER
    os.makedirs(folder, exist_ok=True)
    return folder / f"{key}.break"


def _age(lock: Path) -> float:
    return time.time() - lock.stat().st_mtime


def break_stale(lock: Path, stale: float) -> bool:
    """True when the lock was older than stale seconds and this call deleted it; False when it is fresh, gone, or
    another break of it runs now (the caller looks again). A lock a rival took between the first look and the break
    is judged fresh under the hold and kept, and a second break never deletes the lock the first one's winner took."""
    try:
        if _age(lock) <= stale:
            return False
        handle = open(breaker(lock), "a+b")
    except OSError:
        return False
    with handle:
        try:
            pool_live.flock(handle, True)
        except OSError:
            return False
        try:
            if _age(lock) <= stale:
                return False
            lock.unlink()
            return True
        except OSError:
            return False
        finally:
            with contextlib.suppress(OSError):
                pool_live.flock(handle, False)
