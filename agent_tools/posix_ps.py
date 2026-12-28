"""Process and memory facts on a POSIX machine with no /proc (macOS, the BSDs), read from ps, vm_stat, sysctl and lsof."""

import os
import re
import subprocess
from datetime import datetime
from pathlib import Path
from typing import Callable, Dict, List, Optional, Tuple

TIMEOUT_S = 10
PAGE_SIZE = re.compile(r"page size of (\d+) bytes")
PAGES = re.compile(r"^Pages ([a-z ]+):\s+(\d+)\.?\s*$", re.M)
DETAIL_ROW = re.compile(r"^\s*(\d+)\s+(\d+)\s+(\d+)\s+(\w{3} \w{3}\s+\d+ [\d:]{8} \d{4})\s+(\d+)\s+(.*)$")
GIB = 2 ** 30
HOST_CPU_LOAD_INFO = 3


def has_proc(proc: Path = Path("/proc")) -> bool:
    """Whether this machine has a /proc to read."""
    return proc.is_dir()


def _ran(run: Callable, argv: List[str]) -> Optional[subprocess.CompletedProcess]:
    """The finished tool in the C locale, None when it is missing or timed out."""
    try:
        return run(argv, capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=TIMEOUT_S, check=False,
                   stdin=subprocess.DEVNULL, env={**os.environ, "LC_ALL": "C"})
    except (OSError, subprocess.SubprocessError):
        return None


def _read(run: Callable, argv: List[str]) -> Optional[str]:
    """What the tool printed, None when it is missing, timed out or exited non-zero."""
    out = _ran(run, argv)
    return None if out is None or out.returncode else out.stdout or ""


def parent_of(pid: int, run: Callable = subprocess.run) -> Optional[int]:
    """The parent pid of a running process, from `ps -o ppid= -p`; None when there is no such process."""
    text = (_read(run, ["ps", "-o", "ppid=", "-p", str(int(pid))]) or "").strip()
    return int(text) if text.isdigit() else None


def args_of(pid: int, run: Callable = subprocess.run) -> Optional[str]:
    """The command line of a running process, from `ps -o args= -p`; None when there is no such process."""
    text = (_read(run, ["ps", "-o", "args=", "-p", str(int(pid))]) or "").strip()
    return text or None


def table(run: Callable = subprocess.run) -> Dict[int, Tuple[int, str]]:
    """{pid: (parent pid, program)} of every process, from `ps -axo pid=,ppid=,comm=`; empty when it cannot be read."""
    rows: Dict[int, Tuple[int, str]] = {}
    for line in (_read(run, ["ps", "-axo", "pid=,ppid=,comm="]) or "").splitlines():
        fields = line.split(None, 2)
        if len(fields) == 3 and fields[0].isdigit() and fields[1].isdigit():
            rows[int(fields[0])] = (int(fields[1]), fields[2].strip())
    return rows


def detail(run: Callable = subprocess.run) -> List[dict]:
    """One row per process from `ps -axo pid=,ppid=,pgid=,lstart=,rss=,args=`, keyed as the reap table is (ProcessId,
    ParentProcessId, Name, CommandLine, CreationDate as an ISO time, WorkingSetSize in bytes); empty when ps cannot be read."""
    rows: List[dict] = []
    for line in (_read(run, ["ps", "-axo", "pid=,ppid=,pgid=,lstart=,rss=,args="]) or "").splitlines():
        found = DETAIL_ROW.match(line)
        if not found:
            continue
        try:
            started = datetime.strptime(found.group(4), "%a %b %d %H:%M:%S %Y").isoformat()
        except ValueError:
            started = None
        args = found.group(6).strip()
        rows.append({"ProcessId": int(found.group(1)), "ParentProcessId": int(found.group(2)),
                     "Name": os.path.basename(args.split(None, 1)[0]) if args else "", "CommandLine": args or None,
                     "CreationDate": started, "WorkingSetSize": int(found.group(5)) * 1024})
    return rows


def pids_matching(match: str, run: Callable = subprocess.run) -> Optional[List[int]]:
    """The pids whose command line holds match, never this process; None when ps cannot be read."""
    rows = detail(run)
    if not rows:
        return None
    return [r["ProcessId"] for r in rows if match in (r["CommandLine"] or "") and r["ProcessId"] != os.getpid()]


def users(path: str, run: Callable = subprocess.run) -> Optional[bool]:
    """Whether a process has its working directory at path or below it, from `lsof -d cwd`; None (cannot tell) when lsof
    is missing, times out, exits above 1, or exits 1 with no output. lsof exits 1 when it could not read some processes, so
    what it printed then is still read."""
    out = _ran(run, ["lsof", "-d", "cwd", "-Fn"])
    text = (out.stdout or "") if out is not None else ""
    if out is None or out.returncode not in (0, 1) or (out.returncode == 1 and not text.strip()):
        return None
    prefix = os.path.realpath(path)
    for line in text.splitlines():
        if line.startswith("n") and (line[1:] == prefix or line[1:].startswith(prefix + os.sep)):
            return True
    return False


def free_gb(run: Callable = subprocess.run) -> Optional[float]:
    """Memory a process could take on macOS in GB: free, inactive, speculative and purgeable pages from vm_stat, never over
    the `sysctl -n hw.memsize` total; None when vm_stat cannot be read."""
    text = _read(run, ["vm_stat"])
    size = PAGE_SIZE.search(text or "")
    if not text or not size:
        return None
    pages = {m.group(1): int(m.group(2)) for m in PAGES.finditer(text)}
    got = sum(pages.get(k, 0) for k in ("free", "inactive", "speculative", "purgeable")) * int(size.group(1))
    total = (_read(run, ["sysctl", "-n", "hw.memsize"]) or "").strip()
    if total.isdigit() and int(total):
        got = min(got, int(total))
    return got / GIB


def available_gb(meminfo: Path = Path("/proc/meminfo"), run: Callable = subprocess.run) -> Optional[float]:
    """Available memory in GB from MemAvailable in meminfo where /proc exists, else from vm_stat; None when it cannot be read."""
    if not has_proc(meminfo.parent):
        return free_gb(run)
    try:
        for line in meminfo.read_text(encoding="utf-8").splitlines():
            if line.startswith("MemAvailable:"):
                return int(line.split()[1]) / 2 ** 20
    except (OSError, ValueError, IndexError):
        pass
    return None


def host_cpu_ticks() -> Optional[Tuple[int, int, int, int]]:
    """(user, system, idle, nice) CPU ticks since boot from the Mach host_statistics call; None where it is not there."""
    try:
        import ctypes
        lib = ctypes.CDLL("/usr/lib/libSystem.B.dylib")
        lib.mach_host_self.restype = ctypes.c_uint
        buf = (ctypes.c_uint * 4)()
        count = ctypes.c_uint(4)
        if lib.host_statistics(lib.mach_host_self(), HOST_CPU_LOAD_INFO, buf, ctypes.byref(count)):
            return None
        return buf[0], buf[1], buf[2], buf[3]
    except (OSError, AttributeError, ValueError):
        return None


def cpu_times(ticks: Optional[Callable[[], Optional[Tuple[int, int, int, int]]]] = None) -> Optional[Tuple[int, int]]:
    """(idle, total) CPU ticks since boot on macOS, None when they cannot be read."""
    got = (ticks or host_cpu_ticks)()
    return None if got is None else (got[2], sum(got))
