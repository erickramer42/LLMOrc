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
FLAG = "--http"
ENV = "LLMORCH_MCP_PID_FILE"
WINDOWS = os.name == "nt"
PROC = Path("/proc")


class Unreadable(Exception):
    """A process's command line could not be read, which is not the same as there being no such process."""


def pid_path(records_dir: Optional[Path] = None) -> Path:
    """The pid file: $LLMORCH_MCP_PID_FILE, else mcp_http.pid in the records directory."""
    if os.environ.get(ENV):
        return Path(os.environ[ENV])
    if records_dir is None:
        from mcp_server.server import Settings
        records_dir = Settings.from_env().records_dir
    return Path(records_dir) / "mcp_http.pid"


def is_server(line: Optional[str]) -> bool:
    """Whether a command line is the HTTP server's: mcp_server with --http, so a stdio server (also mcp_server)
    that reuses the pid is not taken for it."""
    tokens = [t.strip("\"'") for t in (line or "").split()]
    # trap: argparse takes --ht and --htt for --http, and a quoted token is still the flag
    return MARKER in (line or "") and any(len(t) >= len("--ht") and FLAG.startswith(t) for t in tokens)


def write(path: Path, port: int, pid: Optional[int] = None,
          cmdline: Callable[[int], Optional[str]] = lambda pid: command_line(pid)) -> bool:
    """Record this server's pid and port; False (and the server still runs) when the file cannot be written or
    names another running server, which a second start that fails to bind must not displace."""
    other = read(path)
    if other and other != (pid or os.getpid()):
        try:
            line = cmdline(other)
        except Unreadable:
            return False
        if is_server(line):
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
    """The command line of a running process; None when there is no such process; raises Unreadable when the
    read itself failed (PowerShell missing, failed or timed out, /proc unreadable) or Windows withholds the command line
    of a process that runs."""
    if WINDOWS:
        try:
            got = subprocess.run(["powershell.exe", "-NoProfile", "-Command",
                                  f"$p = Get-CimInstance Win32_Process -Filter 'ProcessId={int(pid)}'; "
                                  "if ($p -and -not $p.CommandLine) { exit 3 }; $p.CommandLine"],
                                 capture_output=True, text=True, timeout=30)
        except (OSError, subprocess.SubprocessError) as exc:
            raise Unreadable(f"cannot read the command line of pid {pid}: {exc}") from exc
        if got.returncode:
            raise Unreadable(f"cannot read the command line of pid {pid}: powershell exit {got.returncode}")
        return got.stdout.strip() or None
    if not PROC.is_dir():
        text = _ps(["ps", "-o", "args=", "-p", str(int(pid))], f"cannot read the command line of pid {pid}", none_ok=True)
        return (text or "").strip() or None
    try:
        return (PROC / str(int(pid)) / "cmdline").read_text(encoding="utf-8").replace("\0", " ").strip() or None
    except FileNotFoundError:
        return None
    except OSError as exc:
        raise Unreadable(f"cannot read the command line of pid {pid}: {exc}") from exc


def _ps(argv: "list[str]", why: str, none_ok: bool = False) -> Optional[str]:
    """What ps printed, read in the C locale, for a machine with no /proc (macOS, the BSDs); raises Unreadable when ps is
    missing, times out or fails. With none_ok, ps's bare exit 1 (no such process) gives None."""
    try:
        got = subprocess.run(argv, capture_output=True, text=True, timeout=30, stdin=subprocess.DEVNULL,
                             env={**os.environ, "LC_ALL": "C"})
    except (OSError, subprocess.SubprocessError) as exc:
        raise Unreadable(f"{why}: {exc}") from exc
    if got.returncode == 1 and none_ok and not (got.stderr or "").strip():
        return None
    if got.returncode:
        raise Unreadable(f"{why}: ps exit {got.returncode}")
    return got.stdout or ""


def servers() -> "list[int]":
    """The pids of the running HTTP servers, found by their command lines (this process excluded); raises Unreadable when
    the process list cannot be read. It finds a server that has no pid file."""
    if WINDOWS:
        try:
            got = subprocess.run(["powershell.exe", "-NoProfile", "-Command",
                                  "Get-CimInstance Win32_Process | Where-Object { $_.CommandLine -like '*mcp_server*' } | "
                                  "ForEach-Object { \"$($_.ProcessId) $($_.CommandLine)\" }"],
                                 capture_output=True, text=True, timeout=30)
        except (OSError, subprocess.SubprocessError) as exc:
            raise Unreadable(f"cannot list the processes: {exc}") from exc
        if got.returncode:
            raise Unreadable(f"cannot list the processes: powershell exit {got.returncode}")
        rows = [r.strip().split(None, 1) for r in got.stdout.splitlines() if r.strip()]
    elif not PROC.is_dir():
        rows = [r.strip().split(None, 1) for r in (_ps(["ps", "-eo", "pid=,args="], "cannot list the processes") or "").splitlines()
                if r.strip()]
    else:
        rows = []
        try:
            for entry in PROC.iterdir():
                if entry.name.isdigit():
                    try:
                        rows.append([entry.name, (entry / "cmdline").read_text(encoding="utf-8").replace("\0", " ").strip()])
                    except OSError:
                        continue
        except OSError as exc:
            raise Unreadable(f"cannot list the processes: {exc}") from exc
    return [int(r[0]) for r in rows if len(r) == 2 and r[0].isdigit() and is_server(r[1]) and int(r[0]) != os.getpid()]


def kill(pid: int) -> bool:
    """End the process and its children; True when it was ended. Off Windows SIGTERM goes to its process group when it
    leads one of its own (a service started in its own session), so its children end with it, else to the process alone;
    never to this process's group."""
    if WINDOWS:
        return subprocess.run(["taskkill", "/PID", str(pid), "/T", "/F"], capture_output=True, text=True).returncode == 0
    try:
        if os.getpgid(pid) == pid != os.getpgrp():
            os.killpg(pid, signal.SIGTERM)
        else:
            os.kill(pid, signal.SIGTERM)
    except OSError:
        return False
    return True


def stop(path: Path, cmdline: Callable[[int], Optional[str]] = lambda pid: command_line(pid),
         end: Callable[[int], bool] = lambda pid: kill(pid),
         scan: Callable[[], "list[int]"] = lambda: servers()) -> "tuple[int, str]":
    """End the server the pid file names: (0, why) when it was ended or none was running, (1, why) when it could
    not be ended. A pid that is gone or now belongs to another program is not touched; the stale file is removed. With no
    pid file the process list is read: a server running without one is named and left running (1), since it is not
    known to be the one meant."""
    pid = read(path)
    if pid is None:
        try:
            loose = scan()
        except Unreadable as exc:
            return 1, f"no pid file at {path}, and {exc}: a server may still be running"
        if loose:
            ids = ", ".join(str(p) for p in loose)
            return 1, (f"no pid file at {path}, but the HTTP server runs as pid {ids}: end it by hand "
                       f"(taskkill /PID {loose[0]} /T /F), then start it again")
        return 0, f"no server to stop (no pid file at {path}, and no HTTP server runs)"
    try:
        line = cmdline(pid)
    except Unreadable as exc:
        return 1, f"{exc}; kept the pid file, the server may still be running"
    if not is_server(line):
        path.unlink(missing_ok=True)
        return 0, f"no server to stop (pid {pid} is not running the mcp_server HTTP server); removed the stale pid file"
    if not end(pid):
        return 1, f"could not end pid {pid}"
    path.unlink(missing_ok=True)
    return 0, f"ended the server, pid {pid}"


def restart(path: Path, run: Callable = subprocess.run,
            cmdline: Callable[[int], Optional[str]] = lambda pid: command_line(pid),
            end: Callable[[int], bool] = lambda pid: kill(pid),
            scan: Callable[[], "list[int]"] = lambda: servers(), scheduler=None) -> "tuple[int, str]":
    """`stop`, then start the scheduled task (off Windows the OS scheduler's run now); (1, why) when either step failed."""
    code, said = stop(path, cmdline, end, scan)
    if code:
        return code, said
    if not WINDOWS:
        from agent_tools import schedule_os
        try:
            (scheduler or schedule_os.default_scheduler(run=run)).rerun(TASK)
        except schedule_os.ScheduleError as exc:
            return 1, f"{said}; could not start the job '{TASK}' ({exc}): start it by hand"
        return 0, f"{said}; started the job '{TASK}'"
    got = run(["schtasks", "/Run", "/TN", TASK], capture_output=True, text=True)
    if got.returncode:
        return 1, f"{said}; schtasks /Run failed: {(got.stderr or got.stdout).strip()}"
    return 0, f"{said}; started the task '{TASK}'"
