"""The HTTP server's pid file, and `stop` and `restart`, which end it by that pid because `schtasks /End` leaves the python child running."""

import json
import os
import signal
import subprocess
import sys
from pathlib import Path
from typing import Callable, Optional

TASK = "llmorch mcp-http"
MARKER = "mcp_server"
ENV = "LLMORCH_MCP_PID_FILE"
WINDOWS = os.name == "nt"


def pid_path(records_dir: Optional[Path] = None) -> Path:
    """The pid file: $LLMORCH_MCP_PID_FILE, else mcp_http.pid in the records directory."""
    if os.environ.get(ENV):
        return Path(os.environ[ENV])
    if records_dir is None:
        from mcp_server.server import Settings
        records_dir = Settings.from_env().records_dir
    return Path(records_dir) / "mcp_http.pid"


def write(path: Path, port: int, pid: Optional[int] = None,
          cmdline: Callable[[int], Optional[str]] = lambda pid: command_line(pid)) -> bool:
    """Record this server's pid and port; False (and the server still runs) when the file cannot be written or
    names another running server, which a second start that fails to bind must not displace."""
    other = read(path)
    if other and other != (pid or os.getpid()) and MARKER in (cmdline(other) or ""):
        return False
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps({"pid": pid or os.getpid(), "port": port}), encoding="utf-8")
    except OSError as exc:
        print(f"warning: cannot write the pid file {path}: {exc}", file=sys.stderr)
        return False
    return True


def read(path: Path) -> Optional[int]:
    """The pid in the file; None when it is missing or unreadable."""
    try:
        pid = json.loads(path.read_text(encoding="utf-8"))["pid"]
    except (OSError, ValueError, KeyError, TypeError):
        return None
    return pid if isinstance(pid, int) and pid > 0 else None


def clear(path: Path, pid: Optional[int] = None) -> None:
    """Remove the file when it still names this process, so a newer server's file stays."""
    if read(path) == (pid or os.getpid()):
        path.unlink(missing_ok=True)


def command_line(pid: int) -> Optional[str]:
    """The command line of a running process; None when no such process or it cannot be read."""
    if WINDOWS:
        got = subprocess.run(["powershell.exe", "-NoProfile", "-Command",
                              f"(Get-CimInstance Win32_Process -Filter 'ProcessId={int(pid)}').CommandLine"],
                             capture_output=True, text=True)
        return got.stdout.strip() or None if got.returncode == 0 else None
    try:
        return Path(f"/proc/{int(pid)}/cmdline").read_text(encoding="utf-8").replace("\0", " ").strip() or None
    except OSError:
        return None


def kill(pid: int) -> bool:
    """End the process and its children; True when it was ended."""
    if WINDOWS:
        return subprocess.run(["taskkill", "/PID", str(pid), "/T", "/F"], capture_output=True, text=True).returncode == 0
    try:
        os.kill(pid, signal.SIGTERM)
    except OSError:
        return False
    return True


def stop(path: Path, cmdline: Callable[[int], Optional[str]] = lambda pid: command_line(pid),
         end: Callable[[int], bool] = lambda pid: kill(pid)) -> "tuple[int, str]":
    """End the server the pid file names: (0, why) when it was ended or none was running, (1, why) when it could
    not be ended. A pid that is gone or now belongs to another program is not touched; the stale file is removed."""
    pid = read(path)
    if pid is None:
        return 0, f"no server to stop (no pid file at {path})"
    line = cmdline(pid)
    if not line or MARKER not in line:
        path.unlink(missing_ok=True)
        return 0, f"no server to stop (pid {pid} is not running mcp_server); removed the stale pid file"
    if not end(pid):
        return 1, f"could not end pid {pid}"
    path.unlink(missing_ok=True)
    return 0, f"ended the server, pid {pid}"


def restart(path: Path, run: Callable = subprocess.run,
            cmdline: Callable[[int], Optional[str]] = lambda pid: command_line(pid),
            end: Callable[[int], bool] = lambda pid: kill(pid)) -> "tuple[int, str]":
    """`stop`, then start the scheduled task; (1, why) when either step failed."""
    code, said = stop(path, cmdline, end)
    if code:
        return code, said
    if not WINDOWS:
        return 1, f"{said}; start it again by hand (the scheduled task is Windows only)"
    got = run(["schtasks", "/Run", "/TN", TASK], capture_output=True, text=True)
    if got.returncode:
        return 1, f"{said}; schtasks /Run failed: {(got.stderr or got.stdout).strip()}"
    return 0, f"{said}; started the task '{TASK}'"
