"""A step's command and every process it starts, stopped together: on Windows a job object that ends the tree when this process ends however it ends, elsewhere a session of its own, and a command run through wsl.exe in a Linux process group of its own that goes with it."""

import os
import re
import shlex
import signal
import subprocess
import threading
import uuid
from contextlib import contextmanager
from dataclasses import dataclass

WSL = re.compile(r"(?i)^(?:.*[\\/])?wsl(?:\.exe)?$")
SHELL = re.compile(r"(?:^|[\\/])(?:ba|da|z)?sh$")
COMMAND_FLAG = re.compile(r"^-[a-z]*c[a-z]*$")
EXEC_FLAGS = ("-e", "--exec")
KILL_ON_CLOSE = 0x2000
PDB_SERVER = "_MSPDBSRV_ENDPOINT_"
EXTENDED_LIMITS = 9
KILL_TIMEOUT_S = 15
DRAIN_S = 5
STOP_SIGNALS = ("SIGTERM", "SIGBREAK", "SIGHUP")


class Stopped(SystemExit):
    """This process got a stop signal while a step ran: the step's tree is stopped and the run exits with 128 plus the signal."""


def wsl_script(argv: list) -> bool:
    """Whether the argv runs one shell script through wsl.exe as given: `wsl.exe [options] -e|--exec <shell>
    -c|-lc|-ic|-lic <script>`. Without `-e` wsl.exe parses the line again in the default shell, so that form is not
    guarded."""
    return (len(argv) >= 5 and bool(WSL.match(argv[0])) and argv[-4] in EXEC_FLAGS and bool(SHELL.search(argv[-3]))
            and bool(COMMAND_FLAG.match(argv[-2])))


def guarded(script: str, pgid_file: str, shell: str = "bash", flags: str = "-c") -> str:
    """The script run by `<shell> <flags>` (a login or an interactive shell as the caller asked) under `setsid` in a
    Linux process group of its own, its group id written to `pgid_file`, its exit code the guard's; the whole group
    is killed when the guard's plain `-c` shell ends, a hangup from a wsl.exe that was stopped included."""
    file = shlex.quote(pgid_file)
    return (f"setsid {shlex.quote(shell)} {flags} {shlex.quote(script)} </dev/null & p=$!; echo $p > {file}; "
            f"trap 'kill -KILL -- -$p 2>/dev/null; rm -f {file}' EXIT; trap 'exit 143' HUP INT TERM; wait $p")


def wsl_kill(argv: list, pgid_file: str) -> list:
    """The argv that kills a guarded script's Linux process group, through the same wsl.exe options and shell."""
    file = shlex.quote(pgid_file)
    return [*argv[:-1], f"p=$(cat {file} 2>/dev/null) && kill -KILL -- -$p 2>/dev/null; rm -f {file}"]


def popen(argv: list, cwd=None, env=None, **kw):
    """subprocess.Popen with the child in a session of its own off Windows, so a stop reaches its whole tree."""
    return subprocess.Popen(argv, cwd=cwd, env=env, start_new_session=os.name != "nt", **kw)


def _kernel32():
    import ctypes
    from ctypes import wintypes
    k32 = ctypes.WinDLL("kernel32", use_last_error=True)
    k32.CreateJobObjectW.restype = wintypes.HANDLE
    k32.CreateJobObjectW.argtypes = (ctypes.c_void_p, ctypes.c_wchar_p)
    k32.SetInformationJobObject.argtypes = (wintypes.HANDLE, ctypes.c_int, ctypes.c_void_p, wintypes.DWORD)
    k32.AssignProcessToJobObject.argtypes = (wintypes.HANDLE, wintypes.HANDLE)
    k32.TerminateJobObject.argtypes = (wintypes.HANDLE, wintypes.UINT)
    k32.CloseHandle.argtypes = (wintypes.HANDLE,)
    return k32


def _limits():
    import ctypes
    from ctypes import wintypes

    class Basic(ctypes.Structure):
        _fields_ = [("user_time", ctypes.c_int64), ("job_time", ctypes.c_int64), ("flags", wintypes.DWORD),
                    ("min_set", ctypes.c_size_t), ("max_set", ctypes.c_size_t), ("processes", wintypes.DWORD),
                    ("affinity", ctypes.c_size_t), ("priority", wintypes.DWORD), ("scheduling", wintypes.DWORD)]

    class Extended(ctypes.Structure):
        _fields_ = [("basic", Basic), ("io", ctypes.c_uint64 * 6), ("process_memory", ctypes.c_size_t),
                    ("job_memory", ctypes.c_size_t), ("peak_process", ctypes.c_size_t), ("peak_job", ctypes.c_size_t)]

    return Extended()


def _set_flags(k32, job: int, flags: int) -> bool:
    import ctypes
    info = _limits()
    info.basic.flags = flags
    return bool(k32.SetInformationJobObject(job, EXTENDED_LIMITS, ctypes.byref(info), ctypes.sizeof(info)))


def job_for(child) -> int:
    """A job object that holds the child and every process it starts after this, and kills them all when its last
    handle closes, this process's end however it ends included; 0 where there is none (off Windows, a fake child)."""
    handle = getattr(child, "_handle", None)
    if os.name != "nt" or not isinstance(handle, int) or not handle:
        return 0
    try:
        k32 = _kernel32()
        job = k32.CreateJobObjectW(None, None)
    except (OSError, AttributeError):
        return 0
    if not job:
        return 0
    if _set_flags(k32, job, KILL_ON_CLOSE) and k32.AssignProcessToJobObject(job, handle):
        return job
    k32.CloseHandle(job)
    return 0


@dataclass
class Tree:
    """One step's child with what stops its tree: its job object on Windows and, for a wsl.exe script, the argv that
    kills its Linux process group."""
    child: object
    job: int = 0
    kill_argv: list | None = None

    def stop(self) -> None:
        """The Linux process group first while wsl.exe still runs, then the job's processes, then the tree by
        `taskkill /T` (or the session's group off Windows), then the child itself."""
        if self.kill_argv:
            try:
                subprocess.run(self.kill_argv, capture_output=True, check=False, timeout=KILL_TIMEOUT_S)
            except (OSError, subprocess.SubprocessError):
                pass
        if self.job:
            try:
                _kernel32().TerminateJobObject(self.job, 1)
            except OSError:
                pass
        _kill_tree(self.child)
        self.close(keep=False)

    def close(self, keep: bool = True) -> None:
        """The job object let go; with `keep`, a process the step left running goes on as it did before job objects."""
        if not self.job:
            return
        job, self.job = self.job, 0
        try:
            k32 = _kernel32()
            if keep:
                _set_flags(k32, job, 0)
            k32.CloseHandle(job)
        except OSError:
            pass


def _kill_tree(child) -> None:
    pid = getattr(child, "pid", None)
    if os.name == "nt" and pid:
        subprocess.run(["taskkill", "/F", "/T", "/PID", str(pid)], capture_output=True, check=False)
    elif pid:
        try:
            if os.getpgid(pid) == pid:
                os.killpg(pid, signal.SIGKILL)
        except OSError:
            pass
    try:
        child.kill()
    except (OSError, AttributeError):
        pass


def start(argv: list, cwd, env, popen=popen, **kw) -> Tree:
    """The command started with its tree held: a wsl.exe script guarded in a Linux process group, the child in a job
    object on Windows with an MSVC PDB server endpoint of its own, so the mspdbsrv.exe the job ends with it is one
    no other build uses."""
    kill_argv = None
    if wsl_script(argv):
        pgid_file = f"/tmp/agent-tools-{uuid.uuid4().hex}.pgid"
        argv = [*argv[:-2], "-c", guarded(argv[-1], pgid_file, argv[-3], argv[-2])]
        kill_argv = wsl_kill(argv, pgid_file)
    if os.name == "nt":
        env = {**(os.environ if env is None else env), PDB_SERVER: f"agent-tools-{uuid.uuid4().hex}"}
    child = popen(argv, cwd=cwd, env=env, **kw)
    return Tree(child, job_for(child), kill_argv)


def run(argv: list, cwd, env, timeout: float) -> subprocess.CompletedProcess:
    """subprocess.run with no stdin and its output captured, the whole tree stopped on a timeout (TimeoutExpired
    raised after), an interrupt or a stop signal."""
    tree = start(argv, cwd, env, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    try:
        with stop_signals():
            out, err = tree.child.communicate(timeout=timeout)
    except BaseException:
        tree.stop()
        try:
            tree.child.communicate(timeout=DRAIN_S)
        except subprocess.TimeoutExpired:
            pass
        raise
    finally:
        tree.close()
    return subprocess.CompletedProcess(argv, tree.child.returncode, out, err)


def _raise(signum, _frame) -> None:
    raise Stopped(128 + signum)


@contextmanager
def stop_signals():
    """A stop signal (SIGTERM, SIGBREAK, SIGHUP) raised as Stopped while the block runs, so the step's tree is stopped
    before this process ends; off the main thread nothing changes."""
    if threading.current_thread() is not threading.main_thread():
        yield
        return
    saved = {}
    for name in STOP_SIGNALS:
        number = getattr(signal, name, None)
        if number is not None:
            try:
                saved[number] = signal.signal(number, _raise)
            except (OSError, ValueError):
                pass
    try:
        yield
    finally:
        for number, handler in saved.items():
            signal.signal(number, handler)
