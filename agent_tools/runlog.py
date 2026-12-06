"""A command run with its whole output in a log file, and its summary cut to a byte budget."""

import os
import re
import signal
import subprocess
import time
from dataclasses import dataclass
from pathlib import Path

from agent_tools.logtext import shorten

DEFAULT_DIR = Path(__file__).resolve().parent.parent / "logs" / "agent_tools_run"
KEEP = 50
SUMMARY_BYTES = 1024
LINE_CHARS = 160
TAIL_LINES = 8


@dataclass
class Ran:
    status: int | None
    secs: float
    log: Path


def kill_tree(proc: subprocess.Popen) -> None:
    if os.name == "nt":
        subprocess.run(["taskkill", "/T", "/F", "/PID", str(proc.pid)], capture_output=True)
    else:
        os.killpg(proc.pid, signal.SIGKILL)


def log_name(argv: list[str]) -> str:
    prog = re.sub(r"[^A-Za-z0-9_.-]", "_", Path(argv[0]).stem)[:40] or "cmd"
    return time.strftime("run_%Y%m%d_%H%M%S_") + f"{os.getpid()}_{prog}.log"


def prune(folder: Path) -> None:
    logs = sorted(folder.glob("run_*.log"), key=lambda p: p.stat().st_mtime, reverse=True)
    for old in logs[KEEP:]:
        old.unlink(missing_ok=True)


def run_to_file(argv: list[str], log: Path, cwd, timeout: float) -> Ran:
    """Exit status (None on timeout, after killing the whole process tree); stdin is closed."""
    log.parent.mkdir(parents=True, exist_ok=True)
    flags = subprocess.CREATE_NEW_PROCESS_GROUP if os.name == "nt" else 0
    started = time.monotonic()
    with open(log, "wb") as out:
        proc = subprocess.Popen(argv, cwd=cwd, stdin=subprocess.DEVNULL, stdout=out,
                                stderr=subprocess.STDOUT, creationflags=flags,
                                start_new_session=os.name != "nt")
        try:
            status = proc.wait(timeout=timeout or None)
        except subprocess.TimeoutExpired:
            kill_tree(proc)
            proc.wait()
            status = None
        except BaseException:
            kill_tree(proc)
            proc.wait()
            raise
    return Ran(status, time.monotonic() - started, log)


def tail(lines: list[str], count: int = TAIL_LINES) -> list[str]:
    return [line for line in lines if line.strip()][-count:]


def fit(head: list[str], body: list[str], budget: int = SUMMARY_BYTES) -> tuple[list[str], int]:
    """The head whole, then body lines cut to LINE_CHARS while the total stays within budget;
    how many body lines were left out."""
    out = list(head)
    used = sum(len(line.encode("utf-8")) + 1 for line in out)
    for index, line in enumerate(body):
        line = shorten(line, LINE_CHARS)
        size = len(line.encode("utf-8")) + 1
        if used + size > budget:
            return out, len(body) - index
        out.append(line)
        used += size
    return out, 0
