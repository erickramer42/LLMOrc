"""A per-machine queue and lock, one pair for the tests and one for the machine-wide build slot, shared with the shell turn scripts through one state folder."""

import os
import re
import shutil
import subprocess
import sys
import time
import uuid
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path

from agent_tools import build_slots, lane_status

POLL_S = 5.0
WINDOWS = os.name == "nt"
WINPID = re.compile(r"-w(\d+)-")
TICKET = re.compile(r"^(0?)(\d+)-(?:[rf]-)?(?:w\d+-)?(\d+)$")
RANKED = re.compile(r"^(0?)(\d+)-([rf]-)?")
RELEASE_MARK = "r-"
FIX_MARK = "f-"
RELEASE_ENV = "AGENT_TOOLS_TURN_RELEASE"
FIX_ENV = "AGENT_TOOLS_TURN_FIX"
RELEASE_AGE_S = 30 * 60.0
PS_ROW = re.compile(r"^\s*[A-Za-z]?\s*(\d+)\s+\d+\s+\d+\s+(\d+)\s")
PS_PROGRAMS = ("ps", "C:/Program Files/Git/usr/bin/ps.exe")
TABLE_TTL_S = 2.0
REMOVE_TRIES = 50
REMOVE_PAUSE_S = 0.02
WRITE_S = 2.0
TICKET_GRACE_S = 2.0
# trap: Windows reads a start and an mtime off one clock; Linux's boot time is re-estimated, so it gets a wider grace
REUSE_GRACE_S = TICKET_GRACE_S if os.name == "nt" else 60.0
FILETIME_EPOCH = 116444736000000000
LAST = ("nonce", "turnpid")
MARKER = "AGENT_TOOLS_TEST_LOCK"
WAIT_DIR = "AGENT_TOOLS_WAIT_DIR"
WAIT_FRESH_S = 3 * POLL_S
WAIT_KINDS = ("slot", "memory", "test", "quiet")
_memo: list = [0.0, None]
_program: list = []


def report_wait(kind: str, environ: dict | None = None) -> None:
    """The wait this run is in (`slot`, `memory` or `test`) written at each poll of its wait to `$AGENT_TOOLS_WAIT_DIR/<pid>`
    when the environment given sets that folder, so the dispatcher that started the agent above this run counts the time as
    a wait and not as the call's work; a run that stops polling stops counting once the file is older than WAIT_FRESH_S.
    With no environment nothing is written, never the process's own: a queue of a test, which carries none, would then
    count its wait for the job that runs the test and a hung test run would never reach `max_tool_min`."""
    folder = (environ or {}).get(WAIT_DIR)
    if not folder or kind not in WAIT_KINDS:
        return
    try:
        Path(folder).mkdir(parents=True, exist_ok=True)
        (Path(folder) / str(os.getpid())).write_text(f"{kind}\n", encoding="utf-8")
    except OSError:
        pass


def reported_wait(folder: Path | None, now: float) -> str | None:
    """The kind of wait a run under the folder reported within WAIT_FRESH_S of `now`, a slot wait first; None when none did."""
    try:
        found = [p for p in Path(folder).iterdir() if p.is_file()] if folder else []
    except OSError:
        return None
    kinds = set()
    for path in found:
        try:
            if now - path.stat().st_mtime <= WAIT_FRESH_S:
                kinds.add(path.read_text(encoding="utf-8").strip())
        except OSError:
            continue
    return next((k for k in WAIT_KINDS if k in kinds), None)


def release_of(env: dict) -> bool:
    """Whether a run works for its project's current release: the dispatcher sets `AGENT_TOOLS_TURN_RELEASE` to the
    release's name on a job whose roadmap item carries the tag `release:<name>` of the release `dispatch.release`
    names, and every command of the job inherits it."""
    return bool(str(env.get(RELEASE_ENV, "")).strip())


def line_of(env: dict) -> dict:
    """The Queue fields of a run's class in line: `for_release` (`release_of`) and `for_fix`, set when the dispatcher
    gave a fix round of a project with `dispatch.fix_first` on `AGENT_TOOLS_TURN_FIX`; a run with neither is new work."""
    return {"for_release": release_of(env), "for_fix": bool(str(env.get(FIX_ENV, "")).strip())}


def _rank(name: str, now: float, aged_s: float) -> tuple:
    found = RANKED.match(name)
    if found is None:
        return 4, 0, name
    stamp = int(found.group(2))
    if found.group(1):
        return 0, stamp, name
    if found.group(3) == RELEASE_MARK or now - stamp / 1e9 >= aged_s:
        return 1, stamp, name
    return (2 if found.group(3) == FIX_MARK else 3), stamp, name


def in_line(names: list[str], now: float, aged_s: float = RELEASE_AGE_S) -> list[str]:
    """Tickets in the order a line serves them. With no ranked ticket (`r-` for a release run or `f-` for a fix round
    after the stamp) in line: sorted by name, a priority ticket (leading 0) first, then by the time each joined, as
    before. With one: the priority tickets first, then each release ticket and each ticket that has waited `aged_s` or
    more, then each fix-round ticket, then the other tickets (new work, and any ticket with no mark, an older version's
    or a shell script's), each class by the time each joined, so no run waits behind ranked runs for longer than
    `aged_s`; a name that does not parse comes last."""
    names = sorted(names)
    if not any((m := RANKED.match(n)) and m.group(3) for n in names):
        return names
    return sorted(names, key=lambda name: _rank(name, now, aged_s))


def _kind(name: str) -> str:
    found = RANKED.match(name)
    if found is None:
        return "run"
    if found.group(1):
        return "priority run"
    return {RELEASE_MARK: "release run", FIX_MARK: "fix round"}.get(found.group(3) or "", "run of new work")


def _count(n: int, what: str) -> str:
    """`1 fix round`, `2 fix rounds`, `2 release runs`."""
    if n == 1:
        return f"{n} {what}"
    return f"{n} {what.replace('run', 'runs', 1) if 'run' in what else what + 's'}"


def place_why(names: list[str], mine: str, now: float, aged_s: float = RELEASE_AGE_S) -> str:
    """Why the ticket `mine` stands where the line serves it (`in_line`), while a ranked ticket is in line and that
    place is not the one it joined at: the later tickets that go first, by kind, the earlier ones it goes ahead of,
    and the age bound that kept its place; empty otherwise."""
    names = sorted(set(names) | {mine})
    joined = {n: int(m.group(2)) for n in names if (m := RANKED.match(n))}
    if mine not in joined or not any(RANKED.match(n).group(3) for n in joined):
        return ""
    order = in_line(names, now, aged_s)
    at, stamp = order.index(mine), joined[mine]
    later = [n for n in order[:at] if joined.get(n, 0) > stamp]
    earlier = [n for n in order[at + 1:] if n in joined and joined[n] < stamp]
    parts = []
    if later:
        kinds = [k for k in ("priority run", "release run", "fix round") if any(_kind(n) == k for n in later)]
        verb = "goes" if len(later) == 1 else "go"
        parts.append(" and ".join(_count(sum(_kind(n) == k for n in later), k) for k in kinds) + f" that joined later {verb} first")
    if earlier:
        parts.append(f"ahead of {_count(len(earlier), 'earlier run')} as a {_kind(mine)}")
    unbound = float("inf")
    if _rank(mine, now, aged_s)[0] < _rank(mine, now, unbound)[0] and any(
            joined.get(n, 0) > stamp and _rank(n, now, unbound)[0] < _rank(mine, now, unbound)[0] for n in order[at + 1:]):
        parts.append(f"waited {int(aged_s // 60)} minutes, so the later runs ranked ahead of its kind no longer go first")
    return f"place {at + 1}: {'; '.join(parts)}" if parts else ""


def pause(sleep, kind: str, environ: dict | None = None) -> None:
    """One poll of a wait: the wait reported to the environment given (`report_wait`), then the sleep."""
    report_wait(kind, environ)
    (sleep or time.sleep)(POLL_S)


def _ps_program() -> str | None:
    """The MSYS ps, looked for once, a miss kept."""
    if not _program:
        _program.append(next((found for name in PS_PROGRAMS if (found := shutil.which(name))), None))
    return _program[0]


def _ps_output() -> str | None:
    program = _ps_program()
    if program is None:
        return None
    try:
        done = subprocess.run([program], capture_output=True, check=False, timeout=15)
    except (OSError, subprocess.SubprocessError):
        return None
    return done.stdout.decode("utf-8", "replace") if done.returncode == 0 else None


def parse_table(text: str | None) -> dict[int, int] | None:
    """{MSYS pid: Windows pid} from the MSYS `ps` listing; None when there is no listing or no row of it parses, so a
    listing in another shape reads as no table, not as every shell-script holder gone."""
    if not text:
        return None
    return {int(m.group(1)): int(m.group(2)) for m in map(PS_ROW.match, text.splitlines()) if m} or None


def msys_table() -> dict[int, int] | None:
    """The MSYS processes `kill -0` sees, asked of `ps` and kept for a moment; None where there is no MSYS ps."""
    if _memo[1] is not None and time.monotonic() - _memo[0] < TABLE_TTL_S:
        return _memo[1]
    found = parse_table(_ps_output())
    _memo[:] = [time.monotonic(), found]
    return found


@dataclass
class Who:
    """This run: the pid the shell scripts check (the wrapper's own, else ours) and the Windows pid this tool checks."""
    pid: int
    winpid: int
    tree: str
    stale_s: float = 6 * 3600.0


def who(tree: str, stale_hours: float = 6.0, env: dict | None = None, windows: bool = WINDOWS,
        table=msys_table) -> Who:
    """The pid the shell scripts `kill -0` is the wrapper's own, else this process's MSYS pid on Windows (found
    in the MSYS process table by its Windows pid), else the plain pid; the Windows pid is the one this tool checks."""
    env = os.environ if env is None else env
    shell = env.get("AGENT_TOOLS_TURN_SHELL_PID", "")
    own = os.getpid()
    pid = int(shell) if shell.isdigit() else own
    if windows and not shell.isdigit():
        known = table() or {}
        pid = next((m for m, w in known.items() if w == own), own)
    return Who(pid, own, tree, stale_hours * 3600.0)


def _read_int(path: Path) -> int | None:
    try:
        text = path.read_text(encoding="utf-8").strip()
    except OSError:
        return None
    return int(text) if text.isdigit() else None


def write_file(path: Path, text: str, tries: int = REMOVE_TRIES) -> None:
    """A holder file written whole: a dot-named file beside it first, then moved over it, tried again while a reader
    has the old one open (Windows), so a reader sees the old line or the new one, never an empty or missing file."""
    temp = path.with_name(f".{path.name}.{uuid.uuid4().hex[:8]}")
    temp.write_text(text, encoding="utf-8")
    for _ in range(tries):
        try:
            os.replace(temp, path)
            return
        except PermissionError:
            time.sleep(REMOVE_PAUSE_S)
    temp.unlink(missing_ok=True)
    path.write_text(text, encoding="utf-8")


def write_start(folder: Path, pid: int, start_of=lane_status.start_time) -> None:
    """The holder's `winstart` file, `<pid> <start time>` for the pid now in `winpid`; none when the start cannot be read."""
    began = start_of(pid)
    if began is None:
        (folder / "winstart").unlink(missing_ok=True)
        return
    write_file(folder / "winstart", f"{pid} {began}\n")


def start_epoch(began: int | None, proc: Path = Path("/proc")) -> float | None:
    """A start time `lane_status.start_time` gave, as epoch seconds: Windows ticks since 1601, Linux clock ticks since
    boot (`btime` in /proc/stat), else epoch seconds already; None when it cannot be read."""
    if began is None:
        return None
    if os.name == "nt":
        return (began - FILETIME_EPOCH) / 10 ** 7
    if not proc.is_dir():
        return float(began)
    try:
        lines = (proc / "stat").read_text(encoding="utf-8").splitlines()
        boot = next(int(line.split()[1]) for line in lines if line.startswith("btime "))
        return boot + began / os.sysconf("SC_CLK_TCK")
    except (OSError, StopIteration, ValueError, IndexError, AttributeError):
        return None


def wrote(path: Path, pid: int, start_of) -> bool:
    """Whether the process at `pid` now can be the run that wrote `path`: False only when it started more than
    REUSE_GRACE_S after the file last changed, so the pid was given out again after its writer was gone; True when
    either time cannot be read, so a holder that cannot be judged holds."""
    began = start_epoch(start_of(pid)) if start_of else None
    try:
        changed = path.stat().st_mtime
    except OSError:
        return True
    return began is None or began <= changed + REUSE_GRACE_S


def _same_start(folder: Path, winpid: int, start_of) -> bool:
    try:
        pid, began = (folder / "winstart").read_text(encoding="utf-8").split()
    except (OSError, ValueError):
        return True
    if pid != str(winpid):
        return True
    now = start_of(winpid)
    return now is None or str(now) == began


def holder_alive(folder: Path, me: Who, now: float, is_alive=lane_status.alive, windows: bool = WINDOWS,
                 table=msys_table, start_of=lane_status.start_time) -> bool:
    """Whether the lock folder's holder runs: its `winpid` file first, whoever wrote it, and while `winstart` names that
    pid, only at the start time written there, so a pid another process took is a gone holder; while `turnpid` names
    the turn that took the lock and that turn runs at its start time, the holder lives too, so a command that just
    exited before the turn wrote its own pid back is no gone holder. With no `winpid` to read: a folder that names its
    turn in `turnpid` (a release's remnant, or a lock being written back) lives only while that turn runs and under
    WRITE_S after the folder last changed; a `winpid` being written (there, unreadable, changed under WRITE_S ago)
    lives, as does any folder with no `pid` to read under WRITE_S after it changed (one this tool or a shell script is
    writing); past that a folder with no pid holds nothing: a release's remnant, a taker stopped before its first file
    was moved in (a dot file alone), or a clear that left a file a reader had open. Any other holder is judged by its
    pid, off Windows by the OS and on Windows by a fresh MSYS process table, never by `kill -0`. A pid whose process
    started after the file naming it last changed (`wrote`) is another process's now, so its holder is gone."""
    winpid = _read_int(folder / "winpid")
    if winpid is not None:
        return ((is_alive(winpid) and _same_start(folder, winpid, start_of) and wrote(folder / "winpid", winpid, start_of))
                or _turn_alive(folder, winpid, is_alive, start_of))
    young = _young(folder, Who(0, 0, "", WRITE_S), now)
    if file_text(folder / "turnpid").split()[:1]:
        return young and _turn_alive(folder, 0, is_alive, start_of)
    ours = bool(file_text(folder / "nonce")) or not _names(folder)
    if (young and ours) or _young(folder / "winpid", Who(0, 0, "", WRITE_S), now):
        return True
    pid = _read_int(folder / "pid")
    if pid is None:
        return young
    if not windows:
        return is_alive(pid) and wrote(folder / "pid", pid, start_of)
    return _msys_alive(pid, folder, me, now, table, start_of, folder / "pid")


def _names(folder: Path) -> list[str]:
    try:
        return [p.name for p in folder.iterdir()]
    except OSError:
        return []


def _turn_alive(folder: Path, winpid: int, is_alive, start_of) -> bool:
    """Whether the turn named in `turnpid` (`<pid> <start time>`, the start left out when it cannot be read), other
    than the `winpid` already checked, runs at its start time."""
    parts = file_text(folder / "turnpid").split()
    if not parts or not parts[0].isdigit() or int(parts[0]) == winpid:
        return False
    pid = int(parts[0])
    if not is_alive(pid):
        return False
    if len(parts) < 2:
        return wrote(folder / "turnpid", pid, start_of)
    now = start_of(pid)
    return now is None or str(now) == parts[1]


def _msys_alive(pid: int, path: Path, me: Who, now: float, table, start_of=None, written: Path | None = None) -> bool:
    """Whether a shell script's MSYS pid runs, by the MSYS table, and while the Windows pid the table gives it can be
    the run that wrote `written` (the path itself when none is named)."""
    known = table()
    if known is not None and pid not in known:
        _memo[1] = None
        known = table()
    # trap: with no MSYS ps to ask, a shell script's pid cannot be checked: alive until stale_s
    if known is None:
        return _young(path, me, now)
    return pid in known and wrote(written or path, known[pid], start_of)


def _young(path: Path, me: Who, now: float) -> bool:
    try:
        return now - path.stat().st_mtime < me.stale_s
    except OSError:
        return False


def reused(name: str, pid: int, start_of) -> bool:
    """Whether the Windows pid a ticket names is another process now: one that started more than TICKET_GRACE_S after
    the ticket was written, so the run that wrote it is gone and its pid was given out again; False when the start
    cannot be read or no reader is given."""
    parsed = TICKET.match(name)
    began = start_of(pid) if parsed and start_of else None
    if began is None:
        return False
    return began > int(parsed.group(2)) // 100 + FILETIME_EPOCH + int(TICKET_GRACE_S * 10 ** 7)


def ticket_alive(path: Path, me: Who, now: float, is_alive=lane_status.alive, windows: bool = WINDOWS,
                 table=msys_table, start_of=None) -> bool:
    """Whether the run that wrote a ticket still waits: by the Windows pid in its name, on Windows only while that pid
    is still the process that wrote it (`reused`), else by the shell pid as the shell scripts check it, while that
    process can be the one that last touched the ticket (`wrote`)."""
    found = WINPID.search(path.name)
    if found:
        pid = int(found.group(1))
        return is_alive(pid) and not (windows and reused(path.name, pid, start_of))
    parsed = TICKET.match(path.name)
    if parsed and not windows:
        return is_alive(int(parsed.group(3))) and wrote(path, int(parsed.group(3)), start_of)
    if parsed:
        return _msys_alive(int(parsed.group(3)), path, me, now, table, start_of)
    return _young(path, me, now)


@dataclass
class Queue:
    """One named queue's folders: `<name>.lock`, `<name>.queue`, `<name>.priority` and `<name>.hold`. `environ` is the
    environment of the run that waits in it, the one whose `AGENT_TOOLS_WAIT_DIR` its polls report to; a queue given none
    (a test's) reports no wait."""
    root: Path
    name: str
    me: Who
    is_alive: object = lane_status.alive
    clock: object = time.time
    sleep: object = None
    windows: bool = WINDOWS
    table: object = msys_table
    ticket: Path | None = None
    held: Path | None = None
    last: Path | None = None
    nonce: str = ""
    child: str = ""
    said: list = field(default_factory=list)
    room: object = None
    start_of: object = lane_status.start_time
    gone: list = field(default_factory=list)
    gate: object = None
    seed: object = None
    for_release: bool = False
    environ: dict | None = None
    for_fix: bool = False

    @property
    def lock(self) -> Path:
        return self.root / f"{self.name}.lock"

    def places(self) -> int:
        return max(1, self.room()) if self.room else 1

    def lock_at(self, index: int) -> Path:
        return self.root / build_slots.lock_name(self.name, index)

    def locks(self) -> list[Path]:
        """Every lock folder of this line on disk, a place past the room it has now included."""
        stem = re.compile(rf"^{re.escape(self.name)}(?:\.(\d+))?\.lock$")
        try:
            found = [(int(m.group(1) or 1), p) for p in self.root.iterdir() if p.is_dir() and (m := stem.match(p.name))]
        except OSError:
            return []
        return [p for _, p in sorted(found)]

    @property
    def queue(self) -> Path:
        return self.root / f"{self.name}.queue"

    @property
    def hold(self) -> Path:
        return self.root / f"{self.name}.hold"

    def priority_rule(self) -> str:
        try:
            return (self.root / f"{self.name}.priority").read_text(encoding="utf-8").splitlines()[0].strip()
        except (OSError, IndexError):
            return ""

    @property
    def yields(self) -> Path:
        """`<name>.yield`: the tickets of runs that wait on another lock and step out of this line meanwhile, each
        under its own name so it goes back to the place it stood."""
        return self.root / f"{self.name}.yield"

    @staticmethod
    def listed(folder: Path) -> list[str]:
        """The ticket names in a line's folder, sorted; none when it cannot be read."""
        try:
            return sorted(p.name for p in folder.iterdir() if p.is_file())
        except OSError:
            return []

    def first_ticket(self) -> Path | None:
        """The first live ticket in the order the line serves them (`in_line`), this run's own counted at its place even
        while it stands aside; a ticket in `.yield` stands in no one's way, and a dead one there or in line is removed."""
        names = self.listed(self.queue)
        if self.ticket is not None and self.ticket.name not in names:
            names = names + [self.ticket.name]
        now = self.clock()
        names = in_line(names, now)
        for name in self.listed(self.yields):
            if self.ticket is None or name != self.ticket.name:
                path = self.yields / name
                if not self.ticket_alive(path, now):
                    discard(path)
        for name in names:
            path = self.queue / name
            if path == self.ticket:
                return path
            if self.ticket_alive(path, now):
                return path
            discard(path)
        return None

    def ticket_alive(self, path: Path, now: float) -> bool:
        """Whether a ticket's run still waits; a ticket whose Windows pid is another process now is noted in `gone`,
        so a waiter says it took the line over from it."""
        if ticket_alive(path, self.me, now, self.is_alive, self.windows, self.table, self.start_of):
            return True
        found = WINPID.search(path.name)
        if found and self.is_alive(int(found.group(1))):
            self.gone.append(f"took the {self.name} line over from {file_text(path) or path.name}: its ticket names "
                             f"pid {found.group(1)}, another process since, so the run that wrote it is gone")
        return False

    def say_gone(self, say) -> None:
        """Each ticket this run removed because its pid is another process now, said once."""
        for note in self.gone:
            self.say_once(say, note, note)

    def let_pass(self, on: bool) -> None:
        """This run's ticket out of the line into `.yield`, its name kept, so every run behind it goes by, a shell
        script's or an older version's too (on); or back in line at that place (off)."""
        if self.ticket is None:
            return
        aside = self.yields / self.ticket.name
        try:
            if on and self.ticket.exists():
                self.yields.mkdir(parents=True, exist_ok=True)
                os.replace(self.ticket, aside)
            elif not on and aside.exists():
                os.replace(aside, self.ticket)
        except OSError:
            pass
        if not on and not self.ticket.exists():
            self.queue.mkdir(parents=True, exist_ok=True)
            self.ticket.write_text(f"{self.me.tree}\n", encoding="utf-8")

    def ready(self, priority: bool) -> bool:
        """Whether `attempt` would take a place now: first in line and a place free; nothing is taken."""
        if self.ticket is None or self.held_back(priority) or self.first_ticket() != self.ticket:
            return False
        return self.free_places() > 0

    def free_places(self) -> int:
        """The places no live holder holds now; none past the first while the line's gate (`test_places.Gate`) refuses
        a place beside the live holders."""
        live = [folder for folder in self.locks() if self.alive(folder)]
        free = self.places() - len(live)
        return free if self._admitted(live, free) else min(free, 0)

    def _admitted(self, live: list, free: int) -> bool:
        """Whether one of `free` places may be taken beside the live holders: always the first place, and always on a
        line with no gate."""
        if self.gate is not None:
            self.gate.why = ""
        return free > 0 and (not live or self.gate is None or self.gate.admit(live))

    def _open_places(self, places: int) -> list[Path]:
        return [self.lock_at(index) for index in range(1, places + 1)]

    def give_back(self) -> None:
        """The place held handed to the next in line, and this run's ticket back where it stood."""
        self.drop_lock()
        if self.ticket is None and self.last is not None:
            self.ticket = self.last
            self.let_pass(False)

    def alive(self, folder: Path) -> bool:
        return holder_alive(folder, self.me, self.clock(), self.is_alive, self.windows, self.table, self.start_of)

    def owns(self, folder: Path) -> bool:
        """Whether the folder is still this run's: its `nonce` is the one this run wrote; with no `nonce` left (a
        release that removed it last), only while no other holder's `winpid` is in it; a folder gone is no one's."""
        if not folder.is_dir():
            return False
        found = file_text(folder / "nonce")
        if found:
            return found == self.nonce
        winpid = file_text(folder / "winpid")
        return not winpid or winpid in (str(self.me.winpid), self.child)

    def files(self, label: str) -> dict:
        """The holder's files, `nonce` first so a folder never stands without it while it has others."""
        began = self.start_of(self.me.winpid)
        found = {"nonce": self.nonce, "pid": str(self.me.pid), "winpid": str(self.me.winpid)}
        if began is not None:
            found["winstart"] = f"{self.me.winpid} {began}"
        found["turnpid"] = f"{self.me.winpid}{'' if began is None else f' {began}'}"
        found["tree"] = f"{self.me.tree}{label}"
        if self.gate is not None and self.gate.tmp is not None:
            found["tmp"] = str(self.gate.tmp)
        if self.ticket is not None:
            found["place"] = self.ticket.name
        return found

    def new_nonce(self) -> str:
        return uuid.uuid4().hex

    def _take(self, folder: Path, label: str) -> bool:
        if folder.is_dir() and not self.alive(folder):
            shutil.rmtree(folder, ignore_errors=True)
        try:
            folder.mkdir(parents=True)
        except FileExistsError:
            return False
        self.nonce, self.child = self.new_nonce(), ""
        for key, text in self.files(label).items():
            write_file(folder / key, f"{text}\n")
        return True

    def _take_free(self, label: str) -> Path | None:
        """A free place among those the line has now, taken; None while as many live holders as places hold the
        line's folders, one past the places it has now counted, or while the line's gate refuses a place beside them."""
        places, live = self.places(), []
        for folder in self.locks():
            if self.alive(folder):
                live.append(folder)
            else:
                shutil.rmtree(folder, ignore_errors=True)
        if not self._admitted(live, places - len(live)):
            return None
        return next((f for f in self._open_places(places) if self._take(f, label)), None)

    def enter(self, priority: bool) -> None:
        """This run's ticket, written at the end of the line (a priority one ahead of the plain ones, a release one
        marked `r-` after its stamp and a fix round `f-`, a release fix round taking `r-`, `in_line`)."""
        self.queue.mkdir(parents=True, exist_ok=True)
        stamp = time.time_ns()
        mark = RELEASE_MARK if self.for_release else FIX_MARK if self.for_fix else ""
        self.ticket = self.queue / f"{'0' if priority else ''}{stamp}-{mark}w{self.me.winpid}-{self.me.pid}"
        self.ticket.write_text(f"{self.me.tree}\n", encoding="utf-8")

    def held_back(self, priority: bool) -> bool:
        return not priority and self.hold.exists()

    def attempt(self, priority: bool, label: str = "", command: str = "") -> bool:
        """One try at the lock for a run that has a ticket, back in line first if it stood aside: True when it is
        first in line and took a free place."""
        self.let_pass(False)
        os.utime(self.ticket)
        if self.held_back(priority) or self.first_ticket() != self.ticket:
            return False
        taken = self._take_free(label)
        if taken is None:
            return False
        if command:
            (taken / "cmd").write_text(f"{command}\n", encoding="utf-8")
        self.held = taken
        discard(self.ticket)
        self.last, self.ticket = self.ticket, None
        return True

    def waiting_text(self, detail: bool) -> str:
        line = len(set(self.listed(self.queue)) | set(self.listed(self.yields)))
        why = "; ".join(filter(None, [self.gate.status() if self.gate is not None else "", self.place_text()]))
        return f"{line} in line, held by {self.holder_text(detail)}{'; ' + why if why else ''}"

    def place_text(self) -> str:
        """Why this run's ticket stands where the line serves it (`place_why`), empty with no ticket."""
        if self.ticket is None:
            return ""
        return place_why(self.listed(self.queue), self.ticket.name, self.clock())

    @property
    def marker(self) -> str:
        """`<nonce>@<lock folder>` while this run holds a place, empty otherwise."""
        return f"{self.nonce}@{self.held}" if self.held is not None and self.nonce else ""

    def child_env(self, env: dict) -> dict:
        """A command's environment under this lock: the marker a nested build reads to give the lock back while it
        waits for a build slot or the memory floor."""
        return {**env, MARKER: self.marker} if self.marker else dict(env)

    def take_lock(self, priority: bool, label: str = "", say=print, what: str = "test lock", command: str = "",
                  until=None) -> bool:
        """Waits for the ticket's turn and the lock, held runs out first unless this run is a priority one: True once
        taken; False, out of line, once `until()` holds while it waits. A command is recorded with the holder and
        named in the waiting line, which repeats when the line changes."""
        self.enter(priority)
        while True:
            taken = self.attempt(priority, label, command)
            self.say_gone(say)
            if taken:
                return True
            if until is not None and until():
                self.release()
                return False
            if self.held_back(priority):
                self.say_once(say, "hold", f"held for a priority run ({file_text(self.hold)})")
            else:
                text = self.waiting_text(bool(command))
                self.say_once(say, f"lock {text}" if command else "lock", f"waiting for the {what} ({text})")
            pause(self.sleep, "slot" if "build" in what else "test", self.environ)

    def holder_text(self, detail: bool = False) -> str:
        """The line's holders: each one's tree, and with detail its command and the time it took the lock."""
        found = [text for text in (self._holder(folder, detail) for folder in self.locks()) if text]
        return "; ".join(found) or "nobody"

    def _holder(self, folder: Path, detail: bool) -> str:
        tree = file_text(folder / "tree")
        if not detail or not tree:
            return tree
        command = file_text(folder / "cmd")
        try:
            since = datetime.fromtimestamp((folder / "tree").stat().st_mtime).strftime("%H:%M")
        except OSError:
            return tree
        return f"{tree}{' ' + command if command else ''} since {since}"

    def mark(self, pid: int | None) -> None:
        """The running child's pid as the holder's winpid while it runs, ours again after, each with its start time;
        a folder that is no longer this run's (its place lent to the line, taken over, or gone) is left alone. Each file
        is written whole, so a waiter never reads the holder without a pid."""
        if self.held is not None and self.owns(self.held):
            self.child = str(pid) if pid else ""
            try:
                write_file(self.held / "winpid", f"{pid or self.me.winpid}\n")
                write_start(self.held, pid or self.me.winpid, self.start_of)
            except OSError:
                pass

    @property
    def lent_to(self) -> Path:
        """`<name>.lent`: for each place a holder lent to a build nested in its command, under the place's ticket name,
        that build's `<pid> <start time>` (the start left out when it cannot be read) until it takes the place back."""
        return self.root / f"{self.name}.lent"

    def lend_lost(self) -> bool:
        """Whether the place this run holds is no longer its own while no live nested build has it on loan: lent to a
        build that was stopped before it took it back, or cleared by a waiter that read it dead. The loan record is
        read before and after the folder: one there before and gone after is a build that took the place back meanwhile."""
        if self.held is None or self.last is None:
            return False
        record = self.lent_to / self.last.name
        before = file_text(record).split()
        if self.owns(self.held):
            return False
        parts = file_text(record).split()
        if before and not parts:
            return False
        if not parts or not parts[0].isdigit() or not self.is_alive(int(parts[0])):
            return True
        began = self.start_of(int(parts[0])) if len(parts) > 1 else None
        return began is not None and str(began) != parts[1]

    def drop_lock(self, say=None) -> None:
        """The place held removed when it is still this run's; otherwise the ticket a nested run wrote back for it,
        if any, goes instead, and so does the record of a loan."""
        if self.held is not None:
            if self.owns(self.held):
                remove(self.held, self, say)
            elif self.last is not None:
                discard(self.last)
                discard(self.yields / self.last.name)
            if self.last is not None:
                discard(self.lent_to / self.last.name)
            self.held = None

    def release(self) -> None:
        if self.ticket is not None:
            discard(self.ticket)
            discard(self.yields / self.ticket.name)
            self.ticket = None
        self.drop_lock()

    def say_once(self, say, key: str, text: str) -> None:
        if key not in self.said:
            self.said.append(key)
            say(f"turn: {text}")


PLACE_NAME = re.compile(r"^(.+?)(?:\.\d+)?\.lock$")


@dataclass
class Lent(Queue):
    """The test lock an enclosing command holds, seen from a nested run: given back to the line while the nested
    run waits, then taken again at the same ticket place with the holder's own files, so the holder's marker, mark
    and release work on it as before."""
    saved: dict = field(default_factory=dict)
    folder: Path | None = None
    lender: str = ""

    def new_nonce(self) -> str:
        return self.nonce

    def files(self, label: str) -> dict:
        return {"nonce": self.nonce, **{k: v for k, v in self.saved.items() if k != "nonce"}}

    def place(self) -> Path:
        return self.queue / self.saved.get("place", "")

    def _open_places(self, places: int) -> list[Path]:
        """The holder's own folder alone: its command's marker names that folder, so the lock comes back there."""
        return [self.folder] if self.folder is not None else super()._open_places(places)

    def free_places(self) -> int:
        if self.folder is not None and self.folder.is_dir() and self.alive(self.folder):
            return 0
        return super().free_places()

    def give(self) -> None:
        """The place handed to the line; the holder's ticket stands aside at the place it had, so it takes the lock
        again ahead of the runs that came after it. The nested build is named in `<name>.lent` first, so the holder
        can tell a loan from a place lost."""
        self.ticket = self.place()
        self.lent_to.mkdir(parents=True, exist_ok=True)
        write_file(self.lent_to / self.ticket.name, f"{self.lender}\n")
        self.yields.mkdir(parents=True, exist_ok=True)
        (self.yields / self.ticket.name).write_text(f"{self.me.tree}\n", encoding="utf-8")
        self.held = self.folder
        self.drop_lock()

    @property
    def priority(self) -> bool:
        """Whether the holder's ticket was a priority one (its name starts with `0`)."""
        return self.saved.get("place", "").startswith("0")

    def reclaim(self, say=print) -> None:
        """The lock taken again for the holder at its place, with the holder's priority (so past a hold a priority
        holder took it under), waiting in the test line alone."""
        self.ticket = self.place()
        while not self.attempt(self.priority):
            self.say_gone(say)
            self.say_once(say, "reclaim", f"taking the test lock back for {self.me.tree} ({self.waiting_text(True)})")
            pause(self.sleep, "test", self.environ)

    def settle(self) -> None:
        """The folder is the holder's again, or the holder's to clean up: this run keeps nothing of it, and the loan's
        record goes."""
        discard(self.lent_to / self.place().name)
        self.held = self.ticket = self.last = None


def lent(environ: dict, like: Queue) -> Lent | None:
    """The test lock a command this run sits inside holds, from `AGENT_TOOLS_TEST_LOCK=<nonce>@<lock folder>`: only
    while the folder holds that nonce, names its ticket place and its holder runs; None otherwise."""
    nonce, _, path = environ.get(MARKER, "").partition("@")
    folder = Path(path) if nonce and path else None
    named = PLACE_NAME.match(folder.name) if folder else None
    if named is None or file_text(folder / "nonce") != nonce:
        return None
    try:
        saved = {p.name: file_text(p) for p in folder.iterdir() if p.is_file() and not p.name.startswith(".")}
    except OSError:
        return None
    turn = saved.get("turnpid", "").split()[:1]
    if not saved.get("place") or not turn or not turn[0].isdigit() or not saved.get("pid", "").isdigit():
        return None
    me = Who(int(saved["pid"]), int(turn[0]), saved.get("tree", "").split(" (")[0], like.me.stale_s)
    began = like.start_of(like.me.winpid)
    q = Lent(folder.parent, named.group(1), me, is_alive=like.is_alive, clock=like.clock, sleep=like.sleep,
             windows=like.windows, table=like.table, start_of=like.start_of, nonce=nonce, saved=saved, folder=folder,
             lender=f"{like.me.winpid}{'' if began is None else f' {began}'}", seed=like.seed, environ=like.environ)
    if like.seed is not None:
        q.gate = like.seed.for_line(q.name, Path(saved["tmp"]) if saved.get("tmp") else None)
        q.room = q.gate.room
    return q if q.alive(folder) else None


def _stderr(text: str) -> None:
    print(text, file=sys.stderr)


def remove(folder: Path, owner: "Queue", say=None, tries: int = REMOVE_TRIES) -> None:
    """The lock folder gone, tried again while a file in it is open: on Windows a file another run is reading is not
    deleted, and the folder left with this run's `winpid` in it would read as a live holder until the run ends. Its
    `nonce` goes next to last and `turnpid` last, so what is left names the run that held it and is stale once that
    run ends; each try first checks the folder is still the owner's, so a next holder's folder is never removed, and a
    folder another run removed meanwhile ends the release; a folder still there after the tries is said on stderr."""
    for _ in range(tries):
        if not folder.is_dir() or not owner.owns(folder):
            return
        try:
            _clear(folder)
            os.rmdir(folder)
            return
        except FileNotFoundError:
            return
        except OSError:
            time.sleep(REMOVE_PAUSE_S)
    if folder.is_dir() and owner.owns(folder):
        (say or _stderr)(f"turn: could not remove {folder} after {tries} tries; it reads as held at most until this "
                         f"run ends")


def discard(path: Path, tries: int = REMOVE_TRIES) -> None:
    """A ticket or record file removed, tried again while a reader has it open (on Windows other runs read the
    tickets in line each poll); a file still there after the tries stays, and the run goes on."""
    for _ in range(tries):
        try:
            path.unlink(missing_ok=True)
            return
        except PermissionError:
            time.sleep(REMOVE_PAUSE_S)
        except OSError:
            return


def _clear(folder: Path) -> None:
    """The folder's files removed, the ones in LAST after every other and in that order, each only once the files
    before it are gone."""
    for keep in (LAST, LAST[1:], ()):
        for path in list(folder.iterdir()):
            if path.name not in keep:
                try:
                    path.unlink() if path.is_file() else shutil.rmtree(path, ignore_errors=True)
                except OSError:
                    pass
        if any(p.name not in keep for p in folder.iterdir()):
            return


def file_text(path: Path) -> str:
    try:
        return path.read_text(encoding="utf-8").strip()
    except OSError:
        return ""
