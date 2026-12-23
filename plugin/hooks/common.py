"""What the coordination hooks share: their arguments, the project's coordination rule and stdin."""

import argparse
import json
import os
import re
import subprocess
import sys
from pathlib import Path
from typing import Callable, Dict, List, Optional

from tasks import projects
from tasks.projects import CoordinationRule, ProjectError


def parse(argv: Optional[List[str]], flags: Optional[List[str]] = None) -> argparse.Namespace:
    p = argparse.ArgumentParser(description="An LLM Orchestrator coordination hook; the harness runs it")
    p.add_argument("--project", required=True, help="the project's name in projects.json")
    p.add_argument("--projects-file", type=Path, help="the projects.json to read (default: the checkout's)")
    for flag in flags or []:
        p.add_argument(flag, action="store_true")
    return p.parse_args(argv)


def projects_file(ns: argparse.Namespace) -> Path:
    return Path(ns.projects_file or projects.projects_path())


def load(ns: argparse.Namespace) -> CoordinationRule:
    """The project's coordination rule; raises ProjectError naming the fix."""
    try:
        project = projects.load_project(ns.project, projects_file(ns))
    except (OSError, ValueError) as exc:
        raise ProjectError(f"cannot read {projects_file(ns)}: {exc}") from None
    if project.coordination is None:
        raise ProjectError(f"project {ns.project!r} has no coordination block: add one to "
                           f"{projects_file(ns).name} (lane_prefix, coordinator, state_dir) or uninstall "
                           "the hooks with python plugin hooks <repo> --uninstall --apply")
    return project.coordination


def start_name(message: str, rule: CoordinationRule) -> Optional[str]:
    """The lane a message starts ("You are lane2 ..."), or None for any other message."""
    found = re.match(rf"\s*You are ({re.escape(rule.lane_prefix)}-?\d+)\b", message)
    return found.group(1).replace("-", "") if found else None


def tool_input(data: dict) -> dict:
    """The call's tool_input when it is an object, else an empty one."""
    found = data.get("tool_input")
    return found if isinstance(found, dict) else {}


def text(value) -> str:
    return value if isinstance(value, str) else ""


TOAST = ("[void][Windows.UI.Notifications.ToastNotificationManager,Windows.UI.Notifications,ContentType=WindowsRuntime];"
         "$x=[Windows.UI.Notifications.ToastNotificationManager]::GetTemplateContent('ToastText02');"
         "$n=$x.GetElementsByTagName('text');"
         "[void]$n.Item(0).AppendChild($x.CreateTextNode($env:LLMORC_NOTICE_TITLE));"
         "[void]$n.Item(1).AppendChild($x.CreateTextNode($env:LLMORC_NOTICE_TEXT));"
         "[Windows.UI.Notifications.ToastNotificationManager]::CreateToastNotifier("
         "'{1AC14E77-02E7-4E5D-B744-2EB1AE5198B7}\\WindowsPowerShell\\v1.0\\powershell.exe')"
         ".Show([Windows.UI.Notifications.ToastNotification]::new($x))")


NOTICE_SECONDS = 10
FLASH_DEPTH = 32
FLASH_TRAY_UNTIL_FOCUS = 0x2 | 0xC


def terminal_window(pid: int, parents: Dict[int, int], window_of: Callable[[int], int]) -> int:
    """The first visible top-level window owned by pid or an ancestor of it, 0 when none: a ConPTY console window is hidden, so the terminal hosting the session is found by walking up the parent processes."""
    seen = set()
    while pid and pid not in seen and len(seen) < FLASH_DEPTH:
        seen.add(pid)
        found = window_of(pid)
        if found:
            return found
        pid = parents.get(pid, 0)
    return 0


def process_parents() -> Dict[int, int]:
    import ctypes
    from ctypes import wintypes

    class Entry(ctypes.Structure):
        _fields_ = [("dwSize", wintypes.DWORD), ("cntUsage", wintypes.DWORD), ("th32ProcessID", wintypes.DWORD),
                    ("th32DefaultHeapID", ctypes.c_size_t), ("th32ModuleID", wintypes.DWORD), ("cntThreads", wintypes.DWORD),
                    ("th32ParentProcessID", wintypes.DWORD), ("pcPriClassBase", ctypes.c_long), ("dwFlags", wintypes.DWORD),
                    ("szExeFile", ctypes.c_wchar * 260)]

    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel.CreateToolhelp32Snapshot.restype = wintypes.HANDLE
    kernel.CreateToolhelp32Snapshot.argtypes = [wintypes.DWORD, wintypes.DWORD]
    kernel.Process32FirstW.argtypes = kernel.Process32NextW.argtypes = [wintypes.HANDLE, ctypes.POINTER(Entry)]
    kernel.CloseHandle.argtypes = [wintypes.HANDLE]
    snap = kernel.CreateToolhelp32Snapshot(0x2, 0)
    if not snap or snap == wintypes.HANDLE(-1).value:
        return {}
    parents: Dict[int, int] = {}
    try:
        entry = Entry()
        entry.dwSize = ctypes.sizeof(Entry)
        more = kernel.Process32FirstW(snap, ctypes.byref(entry))
        while more:
            parents[entry.th32ProcessID] = entry.th32ParentProcessID
            more = kernel.Process32NextW(snap, ctypes.byref(entry))
    finally:
        kernel.CloseHandle(snap)
    return parents


def visible_windows() -> Dict[int, int]:
    import ctypes
    from ctypes import wintypes

    user = ctypes.WinDLL("user32", use_last_error=True)
    user.GetWindow.restype = wintypes.HWND
    user.GetWindow.argtypes = [wintypes.HWND, wintypes.UINT]
    user.IsWindowVisible.argtypes = [wintypes.HWND]
    user.GetWindowThreadProcessId.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.DWORD)]
    enum_proc = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)
    user.EnumWindows.argtypes = [enum_proc, wintypes.LPARAM]
    found: Dict[int, int] = {}

    def visit(hwnd, _):
        if user.IsWindowVisible(hwnd) and not user.GetWindow(hwnd, 4):
            owner = wintypes.DWORD()
            user.GetWindowThreadProcessId(hwnd, ctypes.byref(owner))
            found.setdefault(owner.value, hwnd)
        return True

    user.EnumWindows(enum_proc(visit), 0)
    return found


def flash_taskbar() -> None:
    """Flashes the taskbar button of the terminal hosting this session until it gets focus; Windows only, never raises, and a failure is one stderr line."""
    import ctypes
    from ctypes import wintypes

    class Flash(ctypes.Structure):
        _fields_ = [("cbSize", wintypes.UINT), ("hwnd", wintypes.HWND), ("dwFlags", wintypes.DWORD),
                    ("uCount", wintypes.UINT), ("dwTimeout", wintypes.DWORD)]

    try:
        windows = visible_windows()
        hwnd = terminal_window(os.getpid(), process_parents(), lambda pid: windows.get(pid, 0))
        if hwnd:
            user = ctypes.WinDLL("user32", use_last_error=True)
            user.FlashWindowEx.argtypes = [ctypes.POINTER(Flash)]
            user.FlashWindowEx(ctypes.byref(Flash(ctypes.sizeof(Flash), hwnd, FLASH_TRAY_UNTIL_FOCUS, 0, 0)))
            return
        why = "no terminal window above this process"
    except Exception as exc:
        why = str(exc)
    print(f"taskbar flash: not shown: {why}"[:160], file=sys.stderr)


def desktop_notice(title: str, message: str) -> None:
    """Raises a desktop toast and flashes the session's terminal taskbar button so the owner sees a waiting session without the coordinator; Windows only, a no-op elsewhere or when LLMORCH_NO_DESKTOP_NOTICE is set, the toast bounded to NOTICE_SECONDS, and it never raises: a failure is one stderr line."""
    if sys.platform != "win32" or os.environ.get("LLMORCH_NO_DESKTOP_NOTICE"):
        return
    flash_taskbar()
    env = {**os.environ, "LLMORC_NOTICE_TITLE": title, "LLMORC_NOTICE_TEXT": message}
    try:
        done = subprocess.run(["powershell", "-NoProfile", "-NonInteractive", "-WindowStyle", "Hidden", "-Command", TOAST],
                              env=env, stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=NOTICE_SECONDS,
                              creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    except subprocess.TimeoutExpired:
        why = f"no answer in {NOTICE_SECONDS} seconds"
    except (OSError, ValueError) as exc:
        why = str(exc)
    else:
        if done.returncode == 0:
            return
        why = " ".join((done.stderr or "").split())[:120] or f"powershell exited {done.returncode}"
    print(f"desktop notice: not shown: {why}", file=sys.stderr)


def stdin_json() -> dict:
    try:
        data = json.load(sys.stdin)
    except ValueError:
        return {}
    return data if isinstance(data, dict) else {}
