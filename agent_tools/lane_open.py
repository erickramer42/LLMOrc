"""lane open and lane close: a lane's session started in a terminal tab once the start gate passes, its row set and its pid recorded; closed only when its row reads idle and it holds nothing unpushed, stopping only the recorded pid, or for a lane with none the one live client process that names the lane (ADR-0180)."""

import json
import os
import re
import shutil
import signal
import subprocess
import sys
import time
from datetime import datetime, timezone
from pathlib import Path

from agent_tools import board_rows, lane_config, lane_gates, lane_status, owner, prune, reap_table, review, schedule_os
from tasks.board import records_dir
from tasks.projects import projects_path

REPO = Path(__file__).resolve().parents[1]
GATE = REPO / "plugin" / "hooks" / "start_gate.py"
SESSION = Path(__file__).resolve().with_name("lane_session.py")
TAB = SESSION.with_name("lane_tab.py")
DEFAULTS = json.loads(Path(__file__).with_name("lane_launch.json").read_text(encoding="utf-8"))
GATE_SECS = 120
PID_SECS = 20
IDLE = re.compile(r"\b(done|idle|clear-ready|cleared|blocked)\b", re.I)
BUSY = re.compile(r"\b(running|working|doing)\b", re.I)
TASK = re.compile(r"\bone task:\s*(.+)", re.I)
ERRORS = (lane_config.LaneConfigError, lane_status.LaneStatusError, owner.OwnerError, prune.PruneError,
          review.ReviewError, OSError, UnicodeDecodeError, ValueError)


class LaneOpenError(Exception):
    """The lane cannot be opened or closed; the message names why and the fix."""


def record_path(proj, lane: str) -> Path:
    """The lane's record under the records folder: its launch, start text copy and session pid."""
    return records_dir() / "lanes" / f"{schedule_os.slug(proj.name)}-{schedule_os.slug(lane)}.json"


def read_record(path: Path) -> dict:
    try:
        found = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return found if isinstance(found, dict) else {}


def write_record(path: Path, data: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    spare = path.with_name(path.name + ".tmp")
    spare.write_text(json.dumps(data, indent=1), encoding="utf-8")
    os.replace(spare, path)


def same_session(record: dict, is_alive=lane_status.alive, start_of=lane_status.start_time) -> bool:
    """Whether the record's pid still runs and is the process it recorded (its start time matches, so a reused pid is not)."""
    pid, start = record.get("pid"), record.get("start")
    return isinstance(pid, int) and start is not None and is_alive(pid) and start_of(pid) == start


def gate(proj, lane: str, text: str, run=subprocess.run, quiet: bool = False) -> str | None:
    """The start gate's refusal, None when it passes: the start_gate hook run on the start as a SendMessage to the lane."""
    if not re.match(rf"\s*You are {re.escape(lane)}\b", text):
        return f"denied: the start file does not open 'You are {lane}', the line the start gate reads: add it at the top"
    call = json.dumps({"tool_name": "SendMessage", "tool_input": {"to": lane, "message": text}})
    env = {**os.environ, **({"LLMORCH_NO_AUTOPRUNE": "1"} if quiet else {})}
    argv = [sys.executable, str(GATE), "--project", proj.name, "--projects-file", str(projects_path())]
    try:
        done = run(argv, input=call, capture_output=True, text=True, timeout=GATE_SECS, cwd=REPO, env=env)
    except (OSError, subprocess.TimeoutExpired) as exc:
        return f"denied: the start gate did not answer: {exc}"
    if done.returncode == 0:
        return None
    return (done.stderr or "").strip() or f"denied: the start gate exited {done.returncode}"


def task_of(text: str) -> str:
    """The task the start names after 'one task:', else its second non-empty line, else its first."""
    found = TASK.search(text)
    lines = [x.strip() for x in text.splitlines() if x.strip()]
    return (found.group(1).strip() if found else (lines[1:] or lines or [""])[0]).replace("|", "/")


def _fit(text: str, room: int) -> str:
    if len(text) <= room:
        return text
    kept = text[:max(room - 3, 0)]
    cut = kept.rfind(" ")
    return (kept[:cut] if cut > len(kept) // 2 else kept).rstrip(" ;,") + "..."


def cells_edit(proj, key: str, values: dict) -> board_rows.Edit:
    """The row edit setting each named cell the board's header has (case-insensitive); a value whose column is missing
    goes into the last cell, ahead of what another value put there. The task cell is cut to fit the line cap."""
    config = lane_config.board(lane_config.load(proj))
    probe = board_rows.plan(proj.root, config, key, "-")
    names = [h.lower() for h in board_rows.header_of(probe.before.splitlines(), config["section"])]
    parts = board_rows.cells(probe.old)
    parts += [""] * (len(names) - len(parts))
    spare = []
    for name, value in values.items():
        if name in names[1:]:
            parts[names.index(name)] = value
        else:
            spare.append(value)
    last = len(parts) - 1
    if spare:
        held = parts[last] if any(names.index(n) == last for n in values if n in names[1:]) else ""
        parts[last] = ": ".join([*spare, held] if held else spare)
    if "task" in names[1:] and "task" in values:
        at = names.index("task")
        text = parts[at]
        parts[at] = ""
        room = config["max_line_chars"] - len("| " + " | ".join(parts) + " |")
        parts[at] = _fit(text, room)
    return board_rows.plan(proj.root, config, key, "| " + " | ".join(parts) + " |")


def installed_terminal(which=shutil.which, environ=os.environ) -> list | None:
    """The first Linux terminal on this machine, tried in lane_launch.json's order ($TERMINAL, gnome-terminal, konsole,
    xterm, tmux), with $TERMINAL read from the environment; None when none is there."""
    for words in DEFAULTS.get("linux_terminals", []):
        head = environ.get(words[0][1:], "") if words[0].startswith("$") else words[0]
        if head and which(head.split()[0]):
            return [*head.split(), *words[1:]]
    return None


def launch_argv(proj, lane: str, cwd: Path, command: list, os_name: str | None = None, which=shutil.which,
                environ=os.environ) -> list:
    """The terminal command for this OS from lanes.json launch, else the default (wt.exe on Windows, one named window per
    project; on Linux the first installed terminal, else x-terminal-emulator); {project}, {lane} and {cwd} filled, {pos}
    the configured --pos x,y or nothing, {command} the session's words."""
    section = lane_config.launch(proj)
    os_name = os_name or schedule_os.current_os()
    words = section.get(os_name) or (os_name == "linux" and installed_terminal(which, environ)) or DEFAULTS.get(os_name)
    if not words:
        raise LaneOpenError(f"no launcher for {os_name}: add launch.{os_name} to lanes.json, the terminal command "
                            "as a list of words with one {command}")
    out = []
    for word in words:
        if word == "{command}":
            out += command
        elif word == "{pos}":
            out += ["--pos", section["pos"]] if "pos" in section else []
        else:
            out.append(word.replace("{project}", proj.name).replace("{lane}", lane).replace("{cwd}", str(cwd)))
    return out


def session_argv(proj, lane: str, record: Path, model: str, effort: str, coord: bool = False) -> list:
    client = lane_config.launch(proj).get("client", DEFAULTS["client"])
    return [sys.executable, *([str(TAB)] if os.name == "nt" else []), str(SESSION), "--record", str(record), *(["--coord"] if coord else []), "--",
            *(w.replace("{lane}", lane).replace("{model}", model).replace("{effort}", effort) for w in client)]


def wait_pid(path: Path, secs: float, start_of=lane_status.start_time, sleep=time.sleep) -> int | None:
    """The pid the session writes into its record, its start time added; None when none comes in secs."""
    end = time.monotonic() + secs
    while True:
        record = read_record(path)
        pid = record.get("pid")
        if isinstance(pid, int):
            record["start"] = start_of(pid)
            write_record(path, record)
            return pid
        if time.monotonic() >= end:
            return None
        sleep(0.25)


def open_lane(proj, lane: str, model: str, effort: str, start_file: str, task: str | None = None,
              cwd: str | None = None, dry_run: bool = False, run=subprocess.run, popen=subprocess.Popen,
              wait: float = PID_SECS, coord: bool = False) -> list[str]:
    """Runs the start gate, sets the row, launches the session's terminal and records its pid; the lines to print.
    coord (`coord open`) launches the session with LLMORCH_COORD_RECORD naming its record (ADR-0206)."""
    text = Path(start_file).read_text(encoding="utf-8")
    key, _ = lane_status.lane_row(proj, lane)
    path = record_path(proj, key)
    if same_session(read_record(path)):
        raise LaneOpenError(f"{key} already has an open session (pid {read_record(path)['pid']}): close it first")
    why = gate(proj, key, text, run, quiet=dry_run)
    if why:
        raise LaneOpenError(why)
    edit = cells_edit(proj, key, {"model": f"{model} {effort}", "task": task or task_of(text), "status": "running"})
    where = Path(cwd) if cwd else proj.root
    argv = launch_argv(proj, key, where, session_argv(proj, key, path, model, effort, coord))
    if dry_run:
        return ["start gate: passes", *board_rows.diff(edit), "launch: " + subprocess.list2cmdline(argv),
                "dry run: nothing written or launched"]
    start_copy = path.with_name(path.stem + ".start.txt")
    path.parent.mkdir(parents=True, exist_ok=True)
    from agent_tools import coord_save

    coord_save.session_path(path).unlink(missing_ok=True)
    start_copy.write_text(text, encoding="utf-8")
    write_record(path, {"project": proj.name, "lane": key, "model": model, "effort": effort, "cwd": str(where),
                        "start_file": str(start_copy), "launch": argv,
                        "opened_utc": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")})
    board_rows.write(edit)
    try:
        popen(argv, cwd=where, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
              start_new_session=os.name != "nt")
    except OSError as exc:
        board_rows.write(board_rows.plan(proj.root, lane_config.board(lane_config.load(proj)), key, edit.old))
        path.unlink(missing_ok=True)
        start_copy.unlink(missing_ok=True)
        raise LaneOpenError(f"the launcher did not start ({exc}): fix launch.{schedule_os.current_os()} in lanes.json; "
                            "the row is back as it was") from None
    pid = wait_pid(path, wait)
    head = f"{key}: start gate passed, row set, launched with {argv[0]}"
    if pid is None:
        return [head, f"no pid in {path} after {wait:g} s: close stops nothing until the session writes it"]
    return [head, f"session pid {pid}, recorded in {path}"]


def status_text(proj, key: str, row: str) -> str:
    """The row's Status cell when the board has one, else the whole row after its key."""
    config = lane_config.board(lane_config.load(proj))
    probe = board_rows.plan(proj.root, config, key, "-")
    names = [h.lower() for h in board_rows.header_of(probe.before.splitlines(), config["section"])]
    parts = board_rows.cells(probe.old)
    return parts[names.index("status")] if "status" in names[1:] and names.index("status") < len(parts) else row


def stop(pid: int, run=subprocess.run) -> None:
    if os.name == "nt":
        run(["taskkill", "/F", "/T", "/PID", str(pid)], capture_output=True, check=False)
    else:
        os.kill(pid, signal.SIGTERM)


def _program(command: str) -> str:
    first = re.match(r'\s*(?:"([^"]*)"|(\S+))', command)
    base = ((first.group(1) or first.group(2)) if first else "").replace("\\", "/").rsplit("/", 1)[-1].lower()
    return base[:-4] if base.endswith(".exe") else base


def find_session(proj, key: str, read=reap_table.read_table) -> int:
    """The pid of the one live client process of a lane lane open did not start: its program is the launch client's and its
    words name the lane (`-n <lane>` or `--name <lane>`, by the row's key or its name before ' [') ; a client under another
    client of the same lane is the same session. Refuses when none or more than one matches, naming the pids."""
    client = _program(lane_config.launch(proj).get("client", DEFAULTS["client"])[0])
    names = {key, key.split(" [")[0]}
    word = "|".join(re.escape(n) for n in sorted(names, key=len, reverse=True))
    named = re.compile(rf"""(?:^|\s)(?:-n|--name)(?:\s+|=)["']?(?:{word})["']?(?=\s|$)""")
    try:
        table = read()
    except reap_table.ReapError as exc:
        raise LaneOpenError(f"denied: no session pid recorded for {key} and the process table cannot be read: {exc}") from None
    def words(r) -> str:
        return re.sub(r'"[^"]*\s[^"]*"|\'[^\']*\s[^\']*\'', " ", r.get("CommandLine") or "")

    found = {int(r["ProcessId"]): r.get("ParentProcessId") for r in table
             if _program(r.get("CommandLine") or "") == client and named.search(words(r)) and r["ProcessId"] != os.getpid()}
    top = sorted(pid for pid, parent in found.items() if parent not in found)
    mine, up = set(), os.getpid()
    parents = {int(r["ProcessId"]): r.get("ParentProcessId") for r in table}
    while isinstance(up, int) and up not in mine:
        mine.add(up)
        up = parents.get(up)
    top = [pid for pid in top if pid not in mine]
    if len(top) != 1:
        why = (f"{len(top)} {client} processes name it ({', '.join(map(str, top))})" if top
               else f"no live {client} process is named {key}")
        raise LaneOpenError(f"denied: no session pid recorded for {key} ({why}): nothing stopped; end the session by hand, "
                            "then mark the row cleared")
    return top[0]


def close_lane(proj, lane: str, dry_run: bool = False, run=None, kill=stop, is_alive=lane_status.alive,
               start_of=lane_status.start_time, read=reap_table.read_table) -> list[str]:
    """Refuses unless the row reads idle and the lane holds nothing unpushed or uncommitted; then stops only the recorded
    pid (when it is still the session), marks the row cleared and drops the record; the lines to print. A lane with no
    recorded pid (lane open did not start it) is closed through its one live client process found by the lane's name."""
    key, row = lane_status.lane_row(proj, lane)
    status = status_text(proj, key, row)
    if BUSY.search(status) or not IDLE.search(status):
        raise LaneOpenError(f"denied: {key} is not idle: its row reads {status!r}. Close a lane once its row says done, "
                            "idle, blocked or clear-ready")
    why = lane_gates.clear_problem(proj, key, run)
    if why:
        raise LaneOpenError(why)
    path = record_path(proj, key)
    record = read_record(path)
    pid = record.get("pid")
    found = not isinstance(pid, int)
    if found:
        pid = find_session(proj, key, read)
    live = is_alive(pid)
    if live and not found and not same_session(record, is_alive, start_of):
        raise LaneOpenError(f"denied: pid {pid} is not the session {key} recorded (no start time, or another one): "
                            "nothing stopped; end the session by hand, then mark the row cleared")
    edit = cells_edit(proj, key, {"status": "cleared"})
    done = f"stopped pid {pid}" if live else f"pid {pid} had already ended"
    done += " (found by the lane's name)" if found else ""
    if dry_run:
        return [f"{key}: would {'stop pid ' + str(pid) if live else 'stop nothing (pid ' + str(pid) + ' ended)'}",
                *board_rows.diff(edit), "dry run: nothing stopped or written"]
    if live:
        kill(pid)
    board_rows.write(edit)
    path.unlink(missing_ok=True)
    Path(str(record.get("start_file") or path.with_name(path.stem + ".start.txt"))).unlink(missing_ok=True)
    return [f"{key}: {done}, row cleared"]


def main(args, load=review.project) -> int:
    """lane open|close: 0 done, 2 refused or not read, with the reason on stderr."""
    try:
        proj = load(args.project)
        if args.action == "open":
            missing = [f"--{n.replace('_', '-')}" for n in ("model", "effort", "start_file") if not getattr(args, n)]
            if missing:
                raise LaneOpenError(f"lane open takes {', '.join(missing)}")
            lines = open_lane(proj, args.lane, args.model, args.effort, args.start_file, args.task, args.cwd,
                              args.dry_run)
        else:
            lines = close_lane(proj, args.lane, args.dry_run)
    except (LaneOpenError, *ERRORS) as exc:
        print(f"cannot {args.action} the lane: {exc}", file=sys.stderr)
        return 2
    print(chr(10).join(lines))
    return 0
