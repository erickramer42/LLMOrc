"""The never-while checks of a coordinator's restart (ADR-0206), read with no model; a condition that cannot be read refuses."""

import ctypes
import json
import os
import re
import shutil
import subprocess
import time
from datetime import datetime
from pathlib import Path
from typing import Callable, NamedTuple, Optional

from agent_tools import coord_save, gpu_level, lane_status, push_notice, schedule_os
from tasks import dispatch_detach

HELPERS = ("Task", "Agent")
# trap: no \b before agentId; the result is matched as JSON text, where the line break before it reads \n.
BACKGROUND_ID = re.compile(r"(?:agentId|\bID):?\s*([\w-]+)")
NOTICE = re.compile(r"(task|bash)-notification")
IDLE_NS = re.compile(r'"HIDIdleTime"\s*=\s*(\d+)')
READ_S = 10
CONSOLE_HOSTS = ("conhost.exe", "openconsole.exe")


class Unread(Exception):
    """A condition that cannot be read; the restart refuses and names it."""


class Readers(NamedTuple):
    """What the checks read beyond the transcript, each replaceable by a fake."""
    table: Callable = push_notice.process_table
    start_of: Callable = lane_status.start_time
    is_alive: Callable = lane_status.alive
    input_idle: Callable = None
    markers: Optional[Path] = None
    clock: Callable = time.time
    foreground: Callable = None


def _stamp(row: dict) -> float:
    try:
        return datetime.fromisoformat(str(row["timestamp"]).replace("Z", "+00:00")).timestamp()
    except (KeyError, ValueError, TypeError):
        raise Unread(f"the entry {row.get('uuid')} has no time that can be read") from None


def _text(row: dict) -> str:
    content = (row.get("message") or {}).get("content") if isinstance(row.get("message"), dict) else None
    return content if isinstance(content, str) else json.dumps(content)


def _queued(row: dict) -> str:
    """The text of a notice that arrived while a turn ran: an attachment row of type queued_command, in attachment.prompt."""
    att = row.get("attachment") if row.get("type") == "attachment" else None
    if not isinstance(att, dict) or att.get("type") != "queued_command":
        return ""
    prompt = att.get("prompt")
    return prompt if isinstance(prompt, str) else json.dumps(prompt)


def open_calls(rows: list) -> list:
    """The tool_use blocks of the main thread with no tool_result after them."""
    rows = [r for r in rows if not r.get("isSidechain")]
    answered = {b.get("tool_use_id") for r in rows for b in coord_save._blocks(r) if b.get("type") == "tool_result"}
    return [c for r in rows if r.get("type") == "assistant" for c in coord_save._calls(r) if c.get("id") not in answered]


def tool_call(rows, ctx) -> Optional[str]:
    names = [c.get("name") or "?" for c in open_calls(rows)]
    return f"a tool call is open ({', '.join(names)})" if names else None


def helper(rows, ctx) -> Optional[str]:
    if any(c.get("name") in HELPERS for c in open_calls(rows)):
        return "a helper runs: its call has no result"
    folder = ctx.transcript.parent / str(ctx.record.get("session_id"))
    try:
        found = [p for p in folder.rglob("*.jsonl") if ctx.readers.clock() - p.stat().st_mtime < ctx.cfg.idle_s] \
            if folder.is_dir() else []
    except OSError as exc:
        raise Unread(f"the helpers' folder {folder} cannot be read: {exc}") from None
    return f"a helper runs: {found[0].name} was written within {ctx.cfg.idle_s} s" if found else None


def _tree(table: dict, root: int) -> list:
    return [pid for pid in table if pid != root and root in dispatch_detach.ancestors(
        {k: v[0] for k, v in table.items()}, pid)]


LIVE = Readers()


def tree_now(root, me: int, readers: Readers = LIVE) -> list:
    """The client's tree at the confirm, its MCP servers and hooks the restart's tree check leaves out: each process
    under the recorded pid with its start time, the confirm's own process left out."""
    table = readers.table() if isinstance(root, int) else {}
    return [[pid, readers.start_of(pid)] for pid in _tree(table, root) if pid != me]


def chain_of(root, me: int, readers: Readers = LIVE) -> list:
    """This process and its ancestors under the recorded pid, each with its start time: the Stop hook's own chain in
    the client's tree, which the restart on the owner's word waits out before it reads the tree."""
    table = readers.table() if isinstance(root, int) else {}
    inside = set(_tree(table, root))
    mine = [me, *dispatch_detach.ancestors({k: v[0] for k, v in table.items()}, me)]
    return [[pid, readers.start_of(pid)] for pid in mine if pid in inside]


def still_running(rows) -> Optional[str]:
    """A helper or a background command of the session that still runs, read from the transcript alone: an open helper
    call, or a run_in_background call with no completion notice. The Stop hook reads it before it asks for a save; the
    client's tree, which holds the hook itself, is left to the restart's check. Unread when a background call names no
    id to match."""
    if any(c.get("name") in HELPERS for c in open_calls(rows)):
        return "a helper runs: its call has no result"
    return _background_calls(rows)


def _background_calls(rows) -> Optional[str]:
    rows = [r for r in rows if not r.get("isSidechain")]
    results = {b.get("tool_use_id"): json.dumps(b.get("content")) for r in rows for b in coord_save._blocks(r)
               if b.get("type") == "tool_result"}
    failed = {b.get("tool_use_id") for r in rows for b in coord_save._blocks(r)
              if b.get("type") == "tool_result" and b.get("is_error")}
    notices = [_text(r) for r in rows if r.get("type") == "user" and NOTICE.search(_text(r))]
    notices += [t for t in map(_queued, rows) if NOTICE.search(t)]
    notices += [results[c["id"]] for r in rows for c in coord_save._calls(r)
                if c.get("name") == "TaskStop" and c.get("id") in results and c["id"] not in failed]
    for call in (c for r in rows if r.get("type") == "assistant" for c in coord_save._calls(r)):
        if not (isinstance(call.get("input"), dict) and call["input"].get("run_in_background")) or call.get("id") not in results:
            continue
        found = BACKGROUND_ID.search(results[call["id"]])
        if not found:
            raise Unread(f"the background call {call.get('id')} names no id to match its completion notice")
        if not any(found.group(1) in n for n in notices):
            return f"a background command runs: {found.group(1)} has no completion notice"
    return None


def background(rows, ctx) -> Optional[str]:
    why = _background_calls(rows)
    if why:
        return why
    table = ctx.readers.table()
    if not table:
        raise Unread("the client's process tree cannot be listed")
    known = {(p, s) for p, s in ctx.save.get("tree") or []}
    pid = ctx.record.get("pid")
    extra = [p for p in _tree(table, pid) if (p, ctx.readers.start_of(p)) not in known] if isinstance(pid, int) else []
    return f"a background command runs: pid {extra[0]} ({table[extra[0]][1]}) is in the client's tree" if extra else None


def _live_runs(readers: Readers) -> list:
    """The runs the markers name while their process runs, as `<label> (pid <n>)`."""
    where = gpu_level.folder() if readers.markers is None else readers.markers
    try:
        live = [gpu_level._marker_run(p, readers.is_alive, readers.start_of) for p in gpu_level._markers(where)]
    except gpu_level.GpuUnread as exc:
        raise Unread(str(exc)) from None
    return list(filter(None, live))


def _pid_of(run: str) -> int:
    return int(re.search(r"\(pid (\d+)\)$", run).group(1))


def _is_listed(run: str, running: list) -> bool:
    listed = " ".join(running or [])
    # trap: the pid and the label each count as a whole token: pid 9 is not named by "m92-gpu-run", nor M-9 by "M-92"
    label = run.rsplit(" (pid", 1)[0]
    return any(re.search(rf"(?<![\w-]){re.escape(str(w))}(?![\w-])", listed) for w in (_pid_of(run), label))


def unlisted(running: list, readers: Readers = LIVE) -> Optional[str]:
    """The first live measurement the `running` items leave out, else None; what `coord saved` refuses with, so the
    session adds it in the same turn instead of the restart refusing 600 s later. Unread when the markers cannot be read."""
    return next((run for run in _live_runs(readers) if not _is_listed(run, running)), None)


def measurement(rows, ctx) -> Optional[str]:
    live = _live_runs(ctx.readers)
    parents = {k: v[0] for k, v in ctx.readers.table().items()}
    for run in live:
        if ctx.record.get("pid") in dispatch_detach.ancestors(parents, _pid_of(run)):
            return f"a measurement runs in the client's tree: {run}"
        if not _is_listed(run, ctx.save.get("running")):
            return f"a measurement runs that the save does not list: {run}"
    return None


def window(record: dict, readers: Readers = LIVE) -> str:
    """"focused" when the foreground window's process is the session's terminal host: the recorded pid or one of its
    parents, or a console host (CONSOLE_HOSTS) whose parent is one; else "not focused". A terminal that holds several
    tabs in one process counts as focused whichever tab shows. Unread where the foreground window or the session's
    process cannot be read (macOS, Linux, a failed call)."""
    fg = (readers.foreground or foreground_pid)()
    table = readers.table()
    pid = record.get("pid")
    if not isinstance(pid, int) or pid not in table:
        raise Unread(f"the session's terminal cannot be found: pid {pid} is not in the process table")
    chain = {pid, *dispatch_detach.ancestors({k: v[0] for k, v in table.items()}, pid)}
    parent, name = table.get(fg, (None, ""))
    host = str(name).replace("\\", "/").rsplit("/", 1)[-1].lower() in CONSOLE_HOSTS and parent in chain
    return "focused" if fg in chain or host else "not focused"


def first_wait(cfg, record: dict, readers: Readers = LIVE) -> int:
    """The seconds the first try waits since the confirm: idle_s and focus_idle_s when the focused window and the
    session's terminal can be read, else idle_s and input_idle_s, the longer of each pair."""
    try:
        window(record, readers)
    except Unread:
        return max(cfg.idle_s, cfg.input_idle_s)
    return max(cfg.idle_s, cfg.focus_idle_s)


def typing(rows, ctx) -> Optional[str]:
    """A message of the owner's, or one whose origin cannot be read, within input_idle_s, or input idle under the wait
    of the window rule: focus_idle_s while the coordinator's own terminal window has the focus, none while another
    window has it, and machine-wide input_idle_s where the window cannot be read; the rule and the idle seconds go to
    ctx.seen for the log. An agent's line (coord_save.from_agent) is not a person typing. A save on the owner's word
    skips it: that person asked for the restart, and a message after the confirm still makes the save stale."""
    if ctx.save.get("owner"):
        return None
    said = [r for r in coord_save.messages(rows) if not coord_save.from_agent(r)]
    wait = ctx.cfg.input_idle_s
    if said and ctx.readers.clock() - _stamp(said[-1]) < wait:
        return f"a person is typing: a user entry within {wait} s"
    idle = (ctx.readers.input_idle or input_idle)()
    try:
        rule = window(ctx.record, ctx.readers)
    except Unread:
        rule = "unread"
    if ctx.seen is not None:
        ctx.seen.update(window=rule, input_idle=round(idle))
    if rule == "not focused":
        return None
    if rule == "focused":
        wait, whose = ctx.cfg.focus_idle_s, "the coordinator's window has the focus and its"
    else:
        whose = "the machine's"
    return f"a person is typing: {whose} input has been idle {idle:.0f} s, under {wait} s" if idle < wait else None


def busy(rows, ctx) -> Optional[str]:
    talk = coord_save._talk(rows)
    last = talk[-1] if talk else {}
    stop = (last.get("message") or {}).get("stop_reason") if isinstance(last.get("message"), dict) else None
    if last.get("type") != "assistant" or coord_save._calls(last) or stop not in (None, "end_turn", "stop_sequence"):
        return "the session is busy: its last entry is not a reply that ended its turn"
    if ctx.save.get("owner"):
        return None
    try:
        age = ctx.readers.clock() - ctx.transcript.stat().st_mtime
    except OSError as exc:
        raise Unread(f"the transcript's time cannot be read: {exc}") from None
    return f"the session is busy: the transcript changed within {ctx.cfg.idle_s} s" if age < ctx.cfg.idle_s else None


CONDITIONS = (("a helper runs", helper), ("a tool call is open", tool_call), ("a background command runs", background),
              ("a measurement runs", measurement), ("a person is typing", typing), ("the session is busy", busy))


class Context(NamedTuple):
    cfg: object
    record: dict
    save: dict
    transcript: Path
    readers: Readers
    seen: Optional[dict] = None


def never_while(cfg, record: dict, save: dict, readers: Readers = LIVE, seen: Optional[dict] = None) -> Optional[str]:
    """None when no condition holds the restart back, else the first that does, or that cannot be read; seen, when
    given, takes what a check read for the log (the typing check's window rule and input idle seconds)."""
    try:
        transcript = coord_save.session_of(record)
        rows = coord_save.entries(transcript)
    except coord_save.SaveError as exc:
        return f"a tool call is open cannot be read: {exc}"
    ctx = Context(cfg, record, save, transcript, readers, {} if seen is None else seen)
    for name, check in CONDITIONS:
        try:
            why = check(rows, ctx)
        except Unread as exc:
            return f"{name} cannot be read: {exc}"
        if why:
            return why
    return None


def input_idle(os_name: Optional[str] = None, run: Callable = subprocess.run, environ=os.environ,
               which: Callable = shutil.which) -> float:
    """Seconds since the machine's last keyboard or mouse input; Unread on Wayland, with no display or a missing tool."""
    os_name = os_name or schedule_os.current_os()
    if os_name == "windows":
        return _windows_idle()
    if os_name == "macos":
        words = ["ioreg", "-c", "IOHIDSystem"]
        pick = lambda out: int(IDLE_NS.search(out).group(1)) / 1e9  # noqa: E731
    elif environ.get("WAYLAND_DISPLAY") or environ.get("XDG_SESSION_TYPE") == "wayland":
        raise Unread("input idle is not readable under Wayland")
    elif not environ.get("DISPLAY"):
        raise Unread("this machine has no display whose input idle can be read")
    else:
        words = ["xprintidle"]
        pick = lambda out: int(out.strip()) / 1000  # noqa: E731
    if not which(words[0]):
        raise Unread(f"{words[0]} is not installed")
    try:
        done = run(words, capture_output=True, text=True, timeout=READ_S)
        return pick(done.stdout or "")
    except (OSError, subprocess.SubprocessError, ValueError, AttributeError) as exc:
        raise Unread(f"{words[0]} gave no idle time: {exc}") from None


def foreground_pid(os_name: Optional[str] = None) -> int:
    """The pid of the process whose window has the keyboard focus; Unread off Windows or when no window has it."""
    os_name = os_name or schedule_os.current_os()
    if os_name != "windows":
        raise Unread(f"the focused window is not read on {os_name}")
    return _windows_foreground()


def _windows_foreground() -> int:
    user32 = ctypes.WinDLL("user32")
    user32.GetForegroundWindow.restype = ctypes.c_void_p
    user32.GetWindowThreadProcessId.argtypes = (ctypes.c_void_p, ctypes.POINTER(ctypes.c_ulong))
    hwnd = user32.GetForegroundWindow()
    if not hwnd:
        raise Unread("no window has the focus")
    pid = ctypes.c_ulong(0)
    if not user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid)) or not pid.value:
        raise Unread("GetWindowThreadProcessId failed")
    return pid.value


def _windows_idle() -> float:
    class Info(ctypes.Structure):
        _fields_ = [("size", ctypes.c_uint), ("time", ctypes.c_uint)]

    info = Info(ctypes.sizeof(Info), 0)
    if not ctypes.windll.user32.GetLastInputInfo(ctypes.byref(info)):
        raise Unread("GetLastInputInfo failed")
    return ((ctypes.windll.kernel32.GetTickCount() - info.time) & 0xFFFFFFFF) / 1000
