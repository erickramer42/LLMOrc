"""A process started outside the caller's process tree, through a middle process that exits at once."""

import ctypes
import json
import os
import subprocess
import sys
from pathlib import Path
from typing import Callable, Dict, List, Optional

WAIT_S = 60.0
SAID_CHARS = 200
RELAY = "--relay"
DEPTH = "DISPATCH_DETACH_DEPTH"


def start(argv: List[str], log: Path, cwd: str, env: dict, flags: int, fallback: int,
          popen: Callable = subprocess.Popen) -> int:
    """The pid of argv, started by a middle process with flags and its output appended to log; OSError when the middle
    process gives no pid. When Windows refuses flags (a job that refuses breakaway) the middle process starts argv through
    a second middle process under an ancestor outside that job (`outside`), and with fallback, in the job, only when none
    can take it or that start fails. Each middle process exits at once, so a walk of the caller's tree, as a session's end
    runs, does not reach argv; run by its path, it imports only the standard library."""
    middle = popen([sys.executable, "-I", str(Path(__file__).resolve()), str(log), cwd, str(flags), str(fallback), *argv],
                   cwd=cwd, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                   creationflags=fallback, close_fds=True, env=env)
    try:
        out, err = middle.communicate(timeout=WAIT_S)
    except subprocess.TimeoutExpired:
        middle.kill()
        raise OSError(f"the start gave no pid in {WAIT_S:g} s") from None
    try:
        return int(json.loads(out.decode("utf-8", "replace").strip().splitlines()[-1])["pid"])
    except (ValueError, KeyError, TypeError, IndexError):
        said = " ".join((err or b"").decode("utf-8", "replace").split())[-SAID_CHARS:]
        raise OSError(f"the start gave no pid (exit {middle.returncode}){': ' + said if said else ''}") from None


def session_keywords(name: str = os.name) -> dict:
    """Popen keywords for a start outside the caller's session: a new session off Windows, so a signal to the caller's
    process group, as a terminal's hangup is, does not reach it; nothing on Windows, where the creation flags do it."""
    return {} if name == "nt" else {"start_new_session": True}


def relay_argv(log: str, cwd: str, flags: int, fallback: int, argv: List[str]) -> List[str]:
    """The command line of the second middle process `outside` starts: this file run again, RELAY first."""
    return [sys.executable, "-I", str(Path(__file__).resolve()), RELAY, log, cwd, str(flags), str(fallback), *argv]


def relay_env(env: dict) -> dict:
    """env with DEPTH counted up, the environment block of the second middle process `outside` starts."""
    return {**env, DEPTH: str(int(env.get(DEPTH) or 0) + 1)}


def main(args: List[str], name: str = os.name, environ=os.environ) -> int:
    """Start argv (args: log, cwd, flags, fallback, argv) and print its pid. As the second middle process `outside`
    starts (RELAY first in args, or DEPTH in environ: either one alone is enough), a refused flags start goes straight to
    fallback and never to `outside` again, so no middle process starts another: this one already holds the job its parent
    ancestor gives, and its child takes that job as a child of the ancestor would. argv gets environ without DEPTH."""
    relay = args[:1] == [RELAY]
    args = args[1:] if relay else args
    env = dict(environ)
    nested = env.pop(DEPTH, None) is not None
    log, cwd, flags, fallback, argv = args[0], args[1], int(args[2]), int(args[3]), args[4:]
    with open(log, "ab") as out:
        def run(creation: int):
            return subprocess.Popen(argv, cwd=cwd, stdin=subprocess.DEVNULL, stdout=out, stderr=subprocess.STDOUT,
                                    creationflags=creation, close_fds=True, env=env, **session_keywords()).pid
        try:
            pid = run(flags)
        except PermissionError:
            pid = None
            if name == "nt" and not relay and not nested:
                try:
                    pid = outside(argv, log, cwd, flags, fallback, env)
                except Exception as exc:
                    print(f"the start outside the job failed: {exc!r}", file=sys.stderr, flush=True)
            pid = pid or run(fallback)
    print(json.dumps({"pid": pid}), flush=True)
    return 0


MAX_DEPTH = 64
SNAPSHOT_PROCESSES = 0x2
CREATE_CHILD, DUPLICATE_INTO, READ_TIMES = 0x0080, 0x0040, 0x1000
OPEN_ACCESS = CREATE_CHILD | DUPLICATE_INTO | READ_TIMES
PARENT_PROCESS = 0x00020000
HANDLE_LIST = 0x00020002
EXTENDED_STARTUPINFO = 0x00080000
UNICODE_ENVIRONMENT = 0x00000400
USE_STD_HANDLES = 0x00000100
SAME_ACCESS, CLOSE_SOURCE = 0x2, 0x1
RELAY_WAIT_S = 30.0
PIPE_BYTES = 65536


def ancestors(table: Dict[int, int], pid: int) -> List[int]:
    """The pids from pid's parent up its parent chain, nearest first, as table ({pid: parent pid}) has it; a loop or a pid
    of 0 ends it."""
    out: List[int] = []
    start = pid
    while len(out) < MAX_DEPTH:
        pid = table.get(pid, 0)
        if pid <= 0 or pid == start or pid in out:
            break
        out.append(pid)
    return out


def outside(argv: List[str], log: str, cwd: str, flags: int, fallback: int, env: dict) -> Optional[int]:
    """Windows: the pid of argv, its output appended to log, started outside the job this process is in, which refuses
    breakaway (a turn step's: the step's stop or a hard kill then spares it). A second middle process (this file run
    again) starts as the child of the nearest ancestor of this process whose job lets it leave or that is in no job; it
    starts argv and exits, so argv's parent is gone and a walk of that ancestor's tree, as `taskkill /T` or a session's
    end runs, does not reach argv either. env is its whole environment, passed as a block and never written anywhere;
    the second middle process gets it with DEPTH counted up beside RELAY in its arguments, two guards that each alone
    keep it from starting another (`main`), and argv gets it without DEPTH. None when no ancestor can take it; OSError
    when the second middle process starts and gives no pid. A process's job
    comes from its parent, which the parent-process attribute names, so the job's own limits stay as they are."""
    from ctypes import wintypes as w
    k32 = ctypes.WinDLL("kernel32", use_last_error=True)
    k32.OpenProcess.restype = w.HANDLE
    k32.OpenProcess.argtypes = [w.DWORD, w.BOOL, w.DWORD]
    k32.GetCurrentProcess.restype = w.HANDLE
    k32.DuplicateHandle.argtypes = [w.HANDLE, w.HANDLE, w.HANDLE, ctypes.POINTER(w.HANDLE), w.DWORD, w.BOOL, w.DWORD]
    k32.CloseHandle.argtypes = [w.HANDLE]
    k32.GetProcessTimes.argtypes = [w.HANDLE, *([ctypes.POINTER(ctypes.c_ulonglong)] * 4)]
    k32.InitializeProcThreadAttributeList.restype = k32.UpdateProcThreadAttribute.restype = w.BOOL
    k32.InitializeProcThreadAttributeList.argtypes = [w.LPVOID, w.DWORD, w.DWORD, ctypes.POINTER(ctypes.c_size_t)]
    k32.UpdateProcThreadAttribute.argtypes = [w.LPVOID, w.DWORD, ctypes.c_size_t, w.LPVOID, ctypes.c_size_t, w.LPVOID, w.LPVOID]
    k32.DeleteProcThreadAttributeList.argtypes = [w.LPVOID]
    k32.CreateProcessW.argtypes = [w.LPCWSTR, w.LPWSTR, w.LPVOID, w.LPVOID, w.BOOL, w.DWORD, w.LPVOID, w.LPCWSTR,
                                   w.LPVOID, w.LPVOID]

    def started(handle) -> Optional[int]:
        stamps = [ctypes.c_ulonglong() for _ in range(4)]
        ok = k32.GetProcessTimes(handle, *(ctypes.byref(s) for s in stamps)) if handle else False
        return int(stamps[0].value) if ok else None

    me = k32.GetCurrentProcess()
    child_start = started(me)
    middle, block = relay_argv(log, cwd, flags, fallback, argv), relay_env(env)
    with open(os.devnull, "rb") as null:
        for pid in ancestors(_parents(k32), os.getpid()):
            handle = k32.OpenProcess(OPEN_ACCESS, False, pid)
            if not handle:
                continue
            try:
                born = started(handle)
                if born is None or child_start is None or born > child_start:
                    return None
                new = _create(k32, w, handle, me, middle, cwd, null, flags, block)
                if new is not None:
                    return new
                child_start = born
            finally:
                k32.CloseHandle(handle)
    return None


def _parents(k32) -> Dict[int, int]:
    """{pid: parent pid} of the running processes, from a Toolhelp snapshot; empty when it cannot be taken."""
    class Entry(ctypes.Structure):
        _fields_ = [("size", ctypes.c_ulong), ("usage", ctypes.c_ulong), ("pid", ctypes.c_ulong),
                    ("heap", ctypes.c_size_t), ("module", ctypes.c_ulong), ("threads", ctypes.c_ulong),
                    ("ppid", ctypes.c_ulong), ("priority", ctypes.c_long), ("flags", ctypes.c_ulong),
                    ("exe", ctypes.c_wchar * 260)]
    k32.CreateToolhelp32Snapshot.restype = ctypes.c_void_p
    k32.CreateToolhelp32Snapshot.argtypes = [ctypes.c_ulong, ctypes.c_ulong]
    k32.Process32FirstW.argtypes = k32.Process32NextW.argtypes = [ctypes.c_void_p, ctypes.POINTER(Entry)]
    snap = k32.CreateToolhelp32Snapshot(SNAPSHOT_PROCESSES, 0)
    if snap in (None, ctypes.c_void_p(-1).value):
        return {}
    table: Dict[int, int] = {}
    try:
        entry = Entry()
        entry.size = ctypes.sizeof(Entry)
        more = k32.Process32FirstW(snap, ctypes.byref(entry))
        while more:
            table[entry.pid] = entry.ppid
            more = k32.Process32NextW(snap, ctypes.byref(entry))
    finally:
        k32.CloseHandle(snap)
    return table


def _create(k32, w, parent, me, middle: List[str], cwd: str, null, flags: int, env: dict) -> Optional[int]:
    """The pid the second middle process (middle, this file's command line) reports once it has started argv and exited,
    middle started with parent as its parent, its stdin from null and its output into a pipe this process reads, through
    copies of those two handles made in parent (a child inherits handles from the parent the attribute names). The
    copies are inheritable, as the handle list needs, from just before the start to just after it: a child parent starts
    with handle inheritance in that window gets them too, and they stay in parent if this process is killed there. The
    runner's log is not among them: middle opens it by path. None when Windows refuses the start, as it does when parent's
    job refuses breakaway; OSError when middle starts and gives no pid (it is ended after RELAY_WAIT_S)."""
    import msvcrt

    class StartupInfo(ctypes.Structure):
        _fields_ = [("cb", w.DWORD), ("lpReserved", w.LPWSTR), ("lpDesktop", w.LPWSTR), ("lpTitle", w.LPWSTR),
                    *((name, w.DWORD) for name in ("dwX", "dwY", "dwXSize", "dwYSize", "dwXCountChars", "dwYCountChars",
                                                   "dwFillAttribute", "dwFlags")),
                    ("wShowWindow", w.WORD), ("cbReserved2", w.WORD), ("lpReserved2", w.LPVOID),
                    ("hStdInput", w.HANDLE), ("hStdOutput", w.HANDLE), ("hStdError", w.HANDLE)]

    class StartupInfoEx(ctypes.Structure):
        _fields_ = [("StartupInfo", StartupInfo), ("lpAttributeList", w.LPVOID)]

    class ProcessInfo(ctypes.Structure):
        _fields_ = [("hProcess", w.HANDLE), ("hThread", w.HANDLE), ("dwProcessId", w.DWORD), ("dwThreadId", w.DWORD)]

    k32.CreatePipe.argtypes = [ctypes.POINTER(w.HANDLE), ctypes.POINTER(w.HANDLE), w.LPVOID, w.DWORD]
    k32.WaitForSingleObject.restype = w.DWORD
    k32.WaitForSingleObject.argtypes = [w.HANDLE, w.DWORD]
    k32.TerminateProcess.argtypes = [w.HANDLE, w.UINT]
    k32.PeekNamedPipe.argtypes = [w.HANDLE, w.LPVOID, w.DWORD, w.LPVOID, ctypes.POINTER(w.DWORD), w.LPVOID]
    k32.ReadFile.argtypes = [w.HANDLE, w.LPVOID, w.DWORD, ctypes.POINTER(w.DWORD), w.LPVOID]

    text = "".join(f"{k}={v}\0" for k, v in sorted(env.items(), key=lambda kv: kv[0].upper())) + "\0"
    block = (ctypes.c_wchar * len(text))(*text)
    line = ctypes.create_unicode_buffer(subprocess.list2cmdline(middle))
    size = ctypes.c_size_t()
    k32.InitializeProcThreadAttributeList(None, 2, 0, ctypes.byref(size))
    attrs = (ctypes.c_char * size.value)()
    read, write = w.HANDLE(), w.HANDLE()
    if not k32.CreatePipe(ctypes.byref(read), ctypes.byref(write), None, PIPE_BYTES):
        return None
    listed, writing, proc = False, True, ProcessInfo()
    try:
        if not k32.InitializeProcThreadAttributeList(attrs, 2, 0, ctypes.byref(size)):
            return None
        listed = True
        owner = w.HANDLE(parent)
        if not k32.UpdateProcThreadAttribute(attrs, 0, PARENT_PROCESS, ctypes.byref(owner), ctypes.sizeof(owner), None, None):
            return None
        info = StartupInfoEx()
        info.StartupInfo.cb = ctypes.sizeof(info)
        info.StartupInfo.dwFlags = USE_STD_HANDLES
        info.lpAttributeList = ctypes.cast(attrs, w.LPVOID)
        copies: List = []
        try:
            for source in (msvcrt.get_osfhandle(null.fileno()), write):
                copy = w.HANDLE()
                if not k32.DuplicateHandle(me, source, parent, ctypes.byref(copy), 0, True, SAME_ACCESS):
                    return None
                copies.append(copy)
            inherit = (w.HANDLE * 2)(*copies)
            info.StartupInfo.hStdInput, info.StartupInfo.hStdOutput, info.StartupInfo.hStdError = copies[0], copies[1], copies[1]
            if not (k32.UpdateProcThreadAttribute(attrs, 0, HANDLE_LIST, inherit, ctypes.sizeof(inherit), None, None)
                    and k32.CreateProcessW(None, line, None, None, True, flags | EXTENDED_STARTUPINFO | UNICODE_ENVIRONMENT,
                                           block, cwd, ctypes.byref(info), ctypes.byref(proc))):
                return None
        finally:
            for copy in copies:
                k32.DuplicateHandle(parent, copy, None, None, 0, False, CLOSE_SOURCE)
        k32.CloseHandle(proc.hThread)
        k32.CloseHandle(write)
        writing = False
        if k32.WaitForSingleObject(proc.hProcess, int(RELAY_WAIT_S * 1000)) != 0:
            k32.TerminateProcess(proc.hProcess, 1)
            k32.WaitForSingleObject(proc.hProcess, 5000)
        return _reported(k32, w, read)
    finally:
        if proc.hProcess:
            k32.CloseHandle(proc.hProcess)
        if writing:
            k32.CloseHandle(write)
        k32.CloseHandle(read)
        if listed:
            k32.DeleteProcThreadAttributeList(attrs)


def _reported(k32, w, read) -> int:
    """The pid in the last line of JSON the exited second middle process left in the pipe read reads; OSError when none
    is there. It reads only what the pipe holds, so a copy of its write end that another child took keeps nothing waiting."""
    held = w.DWORD()
    said = b""
    if k32.PeekNamedPipe(read, None, 0, None, ctypes.byref(held), None) and held.value:
        buf, got = ctypes.create_string_buffer(held.value), w.DWORD()
        if k32.ReadFile(read, buf, held.value, ctypes.byref(got), None):
            said = buf.raw[:got.value]
    lines = said.decode("utf-8", "replace").splitlines()
    for text in reversed(lines):
        try:
            return int(json.loads(text)["pid"])
        except (ValueError, KeyError, TypeError):
            continue
    tail = " ".join(" ".join(lines).split())[-SAID_CHARS:]
    raise OSError(f"the middle process outside the job gave no pid{': ' + tail if tail else ''}")


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
