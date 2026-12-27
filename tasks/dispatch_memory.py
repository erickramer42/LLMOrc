"""The machine's free memory, read before a job starts (moved from tasks/dispatch_job.py)."""

import subprocess
import sys
from pathlib import Path
from typing import Callable, Optional

from agent_tools import posix_ps


def free_gb(proc: Path = Path("/proc/meminfo"), run: Callable = subprocess.run) -> Optional[float]:
    """The machine's free memory in GB (/proc/meminfo, else vm_stat on macOS), or None when it cannot be read."""
    if sys.platform == "win32":
        import ctypes

        class Status(ctypes.Structure):
            _fields_ = [("length", ctypes.c_ulong), ("load", ctypes.c_ulong)] + [
                (n, ctypes.c_ulonglong) for n in ("total", "avail", "ptotal", "pavail", "vtotal", "vavail", "ext")]

        status = Status()
        status.length = ctypes.sizeof(Status)
        if not ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(status)):
            return None
        return status.avail / 2 ** 30
    return posix_ps.available_gb(proc, run)
