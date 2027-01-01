"""The machine's build slots: each runs as many builds at once as its rule gives it, first come first served, in the test lock's state folder."""

import os
import posixpath
import re
import subprocess
import sys
import uuid
from contextlib import contextmanager
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable, NamedTuple

from agent_tools import build_busy, build_slots, gpu_level, lane_status, posix_ps, test_lock

MARKER = "AGENT_TOOLS_BUILD_LOCK"
MARKER_SEP = "|"
NAME = build_slots.DEFAULT
TEST_NAME = "verify"
MEMORY_MARK = "memory-wait"
STARTED = "started"
PER_BUILD_GB = 5.0
RAMP_MIN = 10.0
GIB = 1024 ** 3
DEFAULT_MEMORY_WAIT_S = 600.0
OLLAMA_ROW = gpu_level.OLLAMA_ROW
READ_TIMEOUT_S = gpu_level.READ_TIMEOUT_S


class TurnError(Exception):
    """The turn section is missing or cannot be used, or the build was refused; the message names the fix."""


class LowMemory(TurnError):
    """Free memory stayed below the floor for the whole wait; the message names the biggest holder and the free memory."""


class WouldWait(Exception):
    """A place's claim is about to wait (the wait for the build ahead or the memory floor) while the run must not hold it so."""


def _would_wait() -> None:
    raise WouldWait


def say_stderr(text: str) -> None:
    print(text, file=sys.stderr)


def system_free_gb(proc: Path = Path("/proc/meminfo"), run: Callable = subprocess.run) -> float | None:
    """Available physical memory in GB (/proc/meminfo, else vm_stat on macOS), None where this platform has no reader."""
    if os.name == "nt":
        return _windows_free_gb()
    return posix_ps.available_gb(proc, run)


def _windows_free_gb() -> float | None:
    import ctypes

    class Status(ctypes.Structure):
        _fields_ = [("length", ctypes.c_ulong), ("load", ctypes.c_ulong), ("total", ctypes.c_ulonglong),
                    ("avail", ctypes.c_ulonglong), ("total_page", ctypes.c_ulonglong),
                    ("avail_page", ctypes.c_ulonglong), ("total_virtual", ctypes.c_ulonglong),
                    ("avail_virtual", ctypes.c_ulonglong), ("avail_extended", ctypes.c_ulonglong)]

    status = Status()
    status.length = ctypes.sizeof(Status)
    if not ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(status)):
        return None
    return status.avail / GIB


def _run(argv: list[str]) -> str:
    try:
        done = subprocess.run(argv, capture_output=True, check=False, timeout=READ_TIMEOUT_S)
    except (OSError, subprocess.SubprocessError):
        return ""
    return done.stdout.decode("utf-8", "replace") if done.returncode == 0 else ""


ollama_model = gpu_level.ollama_model


def biggest_process(listing: str, windows: bool) -> str:
    """The largest process of `tasklist /fo csv /nh` or `ps -eo rss=,comm=`, as `<name> <size> GB`."""
    best = ("", 0.0)
    for line in listing.splitlines():
        if windows:
            cells = [c.strip('"') for c in line.split('","')]
            kib = re.sub(r"\D", "", cells[4]) if len(cells) >= 5 else ""
            name = cells[0].lstrip('"')
        else:
            parts = line.split(None, 1)
            kib, name = (parts[0], parts[1].strip()) if len(parts) == 2 else ("", "")
        if kib.isdigit() and int(kib) / 1024 ** 2 > best[1]:
            best = (name, int(kib) / 1024 ** 2)
    return f"{best[0]} {best[1]:.1f} GB" if best[0] else ""


def loaded_model(run: Callable[[list[str]], str] = _run) -> str:
    """The largest model `ollama ps` lists now, as `ollama <name> <size>`; empty when none is loaded or Ollama does not answer."""
    return ollama_model(run(["ollama", "ps"]))


def biggest_holder(run: Callable[[list[str]], str] = _run, windows: bool = os.name == "nt") -> str:
    """An Ollama model from `ollama ps` when one is loaded, else the largest process; `unknown` when neither reads."""
    model = loaded_model(run)
    if model:
        return model
    listing = run(["tasklist", "/fo", "csv", "/nh"] if windows else ["ps", "-eo", "rss=,comm=", "--sort=-rss"])
    return biggest_process(listing, windows) or "unknown"


def normal(path: str) -> str:
    """A path as one spelling: forward slashes, no trailing slash, and on Windows `e:/` for `/e/` and `/cygdrive/e/`, case folded."""
    text = path.replace("\\", "/")
    drive = re.match(r"^/(?:cygdrive/)?([A-Za-z])(?:/|$)", text) if os.name == "nt" else None
    if drive:
        text = f"{drive.group(1)}:/{text[drive.end():]}"
    text = posixpath.normpath(text) if text else text
    return text.lower() if os.name == "nt" else text


class Wait(NamedTuple):
    """A run held back: `slot` queued in a build line behind its holders, `memory` holding a place under the floor, `test` queued in the test line; `holder` says what it waits on."""
    kind: str
    holder: str


class Held(NamedTuple):
    """A live build: the slot it runs in, and its tree with the time it has held its place."""
    slot: str
    text: str


def live_holders(root: Path, now: float, is_alive=lane_status.alive, windows: bool = os.name == "nt",
                 table=test_lock.msys_table) -> list[Held]:
    """Every build that holds a place in a slot now, the default slot's first; a place whose holder is gone holds nothing."""
    me = test_lock.Who(0, 0, "")
    found = []
    for slot, _, folder in build_slots.lock_folders(root):
        held = lane_status.build_holder(root, now, folder.name)
        if held and test_lock.holder_alive(folder, me, now, is_alive, windows, table):
            found.append(Held(slot, held))
    return found


def describe(found: list[Held]) -> str:
    """The holders in one line, a named slot's marked with its name."""
    return ", ".join(h.text if h.slot == NAME else f"{h.text} ({h.slot})" for h in found)


def live_holder(root: Path, now: float, is_alive=lane_status.alive, windows: bool = os.name == "nt",
                table=test_lock.msys_table) -> str:
    """The trees holding a build slot and for how long, empty when every slot is free or its holder is gone."""
    return describe(live_holders(root, now, is_alive, windows, table))


def _queued(q: test_lock.Queue, tree: str, now: float, is_alive, windows: bool, table) -> bool:
    mine = normal(tree)
    tickets = [folder / name for folder in (q.queue, q.yields) for name in q.listed(folder)]
    return any(normal(test_lock.file_text(p)) == mine
               and test_lock.ticket_alive(p, q.me, now, is_alive, windows, table, q.start_of) for p in tickets)


def _test_holder(q: test_lock.Queue, tree: str, now: float, is_alive, windows: bool, table) -> str:
    """What a run in the test line waits behind: the lock's holder, else the first live ticket ahead of it in line (a
    holder whose lock is lent to a build nested in its command, or a run that keeps the head through its memory floor,
    stands there with no lock folder), else nobody: the lock is free and the run takes it at its next poll."""
    held = ", ".join(text for text in (lane_status.build_holder(q.root, now, f.name) for f in q.locks()) if text)
    if held:
        return held
    for name in test_lock.in_line(q.listed(q.queue), now):
        path = q.queue / name
        ahead = test_lock.file_text(path)
        if normal(ahead) == normal(tree):
            break
        if test_lock.ticket_alive(path, q.me, now, is_alive, windows, table, q.start_of):
            lent = ", its lock lent to a build nested in its command" if (q.lent_to / name).is_file() else ""
            return f"{Path(ahead).name or ahead}, first in line{lent}"
    return "nobody, the lock is free"


def waiting_on(root: Path, tree: str, now: float, is_alive=lane_status.alive, windows: bool = os.name == "nt",
               table=test_lock.msys_table) -> Wait | None:
    """Whether a run for `tree` waits in a line right now, read from the state folder alone: a live ticket in a
    build queue that names the tree is a wait for those slots, a live holder that is the tree with the memory mark is
    a wait for the floor, and a live ticket in a test queue that names it is a wait for the tests. A dead run's
    ticket or lock is no wait."""
    def line(name: str) -> test_lock.Queue:
        return test_lock.Queue(root, name, test_lock.Who(0, 0, tree), is_alive=is_alive, clock=lambda: now,
                               windows=windows, table=table)

    lines = [slot for slot in build_slots.lines(root)
             if _queued(line(build_slots.Rule(slot).line), tree, now, is_alive, windows, table)]
    if lines:
        held = [h for h in live_holders(root, now, is_alive, windows, table) if h.slot in lines]
        return Wait("slot", describe(held) or "a holder that is gone")
    me = test_lock.Who(0, 0, tree)
    for _, _, folder in build_slots.lock_folders(root):
        note = test_lock.file_text(folder / MEMORY_MARK)
        if note and normal(test_lock.file_text(folder / "tree")) == normal(tree) \
                and test_lock.holder_alive(folder, me, now, is_alive, windows, table):
            return Wait("memory", note)
    for name in build_slots.test_lines(root, TEST_NAME):
        if _queued(line(name), tree, now, is_alive, windows, table):
            return Wait("test", _test_holder(line(name), tree, now, is_alive, windows, table))
    return None


def _mtime(path: Path) -> float | None:
    try:
        return path.stat().st_mtime
    except OSError:
        return None


def _write_mark(path: Path, text: str) -> None:
    try:
        path.write_text(text, encoding="utf-8")
    except OSError:
        pass


@dataclass
class BuildLock:
    """One run's place in a slot's build line: the slot's queue and rule, the free-memory floor and the env marker."""
    q: test_lock.Queue
    min_free_gb: float = 0.0
    environ: dict = field(default_factory=lambda: dict(os.environ))
    free_gb: Callable[[], float | None] = system_free_gb
    biggest: Callable[[], str] = biggest_holder
    nested: bool = False
    priority: bool = False
    max_wait_s: float = DEFAULT_MEMORY_WAIT_S
    marker: str = ""
    rule: build_slots.Rule = field(default_factory=build_slots.Rule)
    per_build_gb: float = PER_BUILD_GB
    ramp_s: float = RAMP_MIN * 60.0
    pool: "BuildLock | None" = None
    prepare: Callable[[], None] | None = None
    env_extra: dict = field(default_factory=dict)
    quiet: "object | None" = None
    gpu: Callable[[], gpu_level.Level] = gpu_level.level

    @classmethod
    def of(cls, tests: test_lock.Queue, min_free_gb: float = 0.0, environ: dict | None = None,
           rule: build_slots.Rule | None = None, pool_rule: build_slots.Rule | None = None, **readers):
        """The slot's build line beside a test queue: its folder, identity and fakes; the default slot without a rule.
        A rule that counts in a pool gets that pool's line too, given as `pool_rule`, with no memory floor of its own.
        A slot with a `gpu_idle` level reads whether a GPU run is on (`gpu`) each time the line counts its places, so
        a run that starts or ends changes the room of the next build and never stops a running one."""
        rule = rule or build_slots.Rule()
        environ = dict(os.environ) if environ is None else environ
        gpu = readers.get("gpu", gpu_level.level)
        q = test_lock.Queue(tests.root, rule.line, tests.me, is_alive=tests.is_alive, clock=tests.clock,
                            sleep=tests.sleep, windows=tests.windows, table=tests.table,
                            room=lambda: rule.room(tests.clock(), rule.leveled and gpu().idle),
                            start_of=tests.start_of, seed=tests.seed, for_release=tests.for_release, environ=tests.environ,
                            for_fix=tests.for_fix)
        pool = cls.of(tests, 0.0, environ, pool_rule, **readers) if rule.counts_in and pool_rule else None
        return cls(q, min_free_gb, environ, rule=rule, pool=pool, **readers)

    def _alive(self, folder: Path) -> bool:
        return self.q.alive(folder)

    def passes_through(self) -> bool:
        """Whether this run sits inside a command that holds a place in this slot: its marker holds the nonce written
        in that lock folder and names the folder, and the holder still runs. Any other marker is ignored."""
        return any(self._passes(part) for part in self.environ.get(MARKER, "").split(MARKER_SEP))

    def _passes(self, marker: str) -> bool:
        nonce, _, path = marker.partition("@")
        folder = next((f for f in self.q.locks() if normal(str(f)) == normal(path)), None) if nonce else None
        return bool(folder and nonce == test_lock.file_text(folder / "nonce") and self._alive(folder))

    def markers(self) -> str:
        """The markers of the places this run holds or passes through, its pool's too, joined by MARKER_SEP."""
        parts = [p for m in (self.marker, self.pool.markers() if self.pool else "") for p in m.split(MARKER_SEP) if p]
        return MARKER_SEP.join(dict.fromkeys(parts))

    def child_env(self, env: dict) -> dict:
        """The build's environment: the slot rule's env while it stands, and the markers of the places held."""
        marker = self.markers()
        return {**env, **self.env_extra, **self.rule.build_env(self.q.clock()), **({MARKER: marker} if marker else {})}

    def pool_queues(self) -> tuple:
        """The pool's line while this run holds a place in it, so its holder file names the running command too."""
        return (self.pool.q,) if self.pool is not None and self.pool.q.held is not None else ()

    def free_now(self) -> bool:
        """Whether a run would take a place at once: fewer live builds than places, and nobody in line."""
        live = sum(1 for folder in self.q.locks() if self._alive(folder))
        return live < self.q.places() and self.q.first_ticket() is None

    def what(self) -> str:
        note = self.rule.note(self.q.clock(), self.gpu() if self.rule.leveled else None)
        return self.rule.label() + (f", {note}" if note else "")

    def take(self, priority: bool, command: str, say=print, until: Callable[[], bool] | None = None) -> bool:
        """Waits in line for a place in the slot, then for the floor of free memory; a nested run and a run that
        already holds its place take nothing. Inside a command that holds the test lock, a run that would wait at
        all, for a place, the build ahead or the floor, gives that lock back to the test line before it waits and
        takes it again with the place (ADR-0170). A slot that counts in a pool takes the pool's place first, the same
        way, then its own (ADR-0168). With `until`, read after each try at the slot's own place: False, with nothing
        held and no ticket in line, once it holds (inside a command that holds the test lock, read once, before that
        lock is lent); True once the place is taken."""
        if self.q.held is not None:
            return True
        outer = test_lock.lent(self.environ, self.q)
        if outer is None and self.quiet is not None and not self.passes_through():
            self.quiet.wait(say, self.environ)
        if self.pool is not None:
            self.pool.environ = self.environ
            self.pool.take(priority, command, say)
        if self.passes_through():
            self.nested = True
            self.marker = self.environ[MARKER]
            return True
        self.nested = False
        prio = priority or self.priority
        if outer is None:
            if not self.q.take_lock(prio, "", say, self.what(), command, until):
                self.drop()
                return False
            self.claim(say, command)
        elif not (self.ready_now() and self._at_once(prio, command, say)):
            if until is not None and until():
                self.drop()
                return False
            from agent_tools import turn_locks
            turn_locks.lend(self, outer, prio, command, say)
        return True

    def take_now(self, priority: bool, command: str, say=print) -> bool:
        """A place taken only when taking it waits for nothing: not for a place, the build ahead, the memory floor or a
        quiet hold. False, with nothing held and no ticket left in line, when it would wait; `drop` gives back what a
        True took. A nested run and a run that already holds its place take nothing and get True. A slot that counts in
        a pool takes the pool's place the same way first."""
        if self.q.held is not None:
            return True
        if self.pool is not None:
            self.pool.environ = self.environ
            if not self.pool.take_now(priority, command, say):
                return False
        if self.passes_through():
            self.nested = True
            self.marker = self.environ[MARKER]
            return True
        self.nested = False
        prio = priority or self.priority
        if not self.ready_now():
            self.drop()
            return False
        self.q.enter(prio)
        if not self.q.attempt(prio, "", command):
            self.drop()
            return False
        try:
            self.claim(say, command, _would_wait)
        except WouldWait:
            self.drop()
            return False
        return True

    def _at_once(self, priority: bool, command: str, say) -> bool:
        """A place taken and claimed with no wait at all; False, with the place given back and the ticket left at its
        place in line, as soon as taking it would wait."""
        self.q.enter(priority)
        if not self.q.attempt(priority, "", command):
            return False
        try:
            self.claim(say, command, _would_wait)
        except WouldWait:
            self.give_back()
            return False
        return True

    def ready_now(self) -> bool:
        """Whether a place is free with nobody in line and free memory, less what the ramping builds will take, reads at
        the floor, so taking waits for nothing."""
        if not self.free_now() or (self.quiet is not None and self.quiet.active()):
            return False
        free = self.free_gb() if self.min_free_gb > 0 else None
        return self.min_free_gb <= 0 or (free is not None and free - self.per_build_gb * self.ramping() >= self.min_free_gb)

    def memory_low(self) -> str:
        """The need line (`3.1 GB free, 7 needed`) when free memory, less the ramping builds, reads under the floor
        now; empty without a floor, when memory cannot be read, or when it reads at the floor."""
        free = self.free_gb() if self.min_free_gb > 0 else None
        if free is None:
            return ""
        short = free - self.per_build_gb * self.ramping()
        return "" if short >= self.min_free_gb else f"{free:.1f} GB free, {self.min_free_gb:g} needed"

    def claim(self, say, command: str, before_wait: Callable[[], None] | None = None) -> None:
        """The place just taken made this run's: the nonce and marker, the wait for memory, then the started mark;
        `before_wait` runs before each poll of the wait for the build ahead or the floor, and may stop the claim by raising."""
        if not self.q.nonce:
            self.q.nonce = uuid.uuid4().hex
            (self.q.held / "nonce").write_text(f"{self.q.nonce}\n", encoding="utf-8")
        self.marker = self.q.marker
        self._wait_for_memory(say, command, before_wait or (lambda: None))
        _write_mark(self.q.held / STARTED, "\n")
        if self.prepare is not None:
            self.prepare()

    def ramping(self) -> int:
        """The builds in other places, any slot's, admitted less than `ramp_s` ago: each still takes memory that free
        memory does not show yet, `per_build_gb` of it."""
        own = {self.q.held, *(q.held for q in self.pool_queues())}
        now = self.q.clock()
        count = 0
        for _, _, folder in build_slots.lock_folders(self.q.root):
            started = None if folder in own or not self._alive(folder) else _mtime(folder / STARTED)
            if started is not None and now - started < self.ramp_s:
                count += 1
        return count

    def _ahead(self, say, before_wait: Callable[[], None]) -> None:
        """Before the floor is read: waits while a build in another place took its place first and is not admitted
        yet, so the line is served in order and that build counts as ramping once it is."""
        mine = (_mtime(self.q.held / "tree") or 0.0, self.q.held.name)
        own = {self.q.held, *(q.held for q in self.pool_queues())}
        while any(folder not in own and self._alive(folder) and _mtime(folder / STARTED) is None
                  and (_mtime(folder / "tree") or 0.0, folder.name) < mine
                  for _, _, folder in build_slots.lock_folders(self.q.root)):
            before_wait()
            self.q.say_once(say, "ahead", "letting the build ahead of this one be admitted before the floor is read")
            test_lock.pause(self.q.sleep, "memory", self.q.environ)

    def _wait_for_memory(self, say, command: str, before_wait: Callable[[], None]) -> None:
        """Holds the slot, so the line behind waits too, until free memory less `per_build_gb` for each build admitted
        in the last `ramp_s` reaches the floor: one resume line then. Past `max_wait_s` the run is refused, naming the
        biggest holder, the free memory and the ramping builds."""
        started = self.q.clock()
        waited = False
        mark = self.q.held / MEMORY_MARK
        if self.min_free_gb > 0:
            self._ahead(say, before_wait)
        try:
            while self.min_free_gb > 0:
                free = self.free_gb()
                ramping = self.ramping()
                if free is not None and free - self.per_build_gb * ramping >= self.min_free_gb:
                    if waited:
                        say(f"turn: memory freed after {self.q.clock() - started:.0f} s ({free:.1f} GB free); resuming: {command}")
                    return
                holder = self.biggest()
                shown = "free memory unreadable" if free is None else f"{free:.1f} GB free"
                ramp = f", {ramping} ramping build{'' if ramping == 1 else 's'} at {self.per_build_gb:g} GB each" if ramping else ""
                need = f"{shown}{ramp}, {self.min_free_gb:g} needed; biggest holder: {holder}"
                if self.q.clock() - started >= self.max_wait_s:
                    raise LowMemory(f"memory still low after {self.max_wait_s:g} s ({need}): free memory or stop the "
                                    f"holder, then rerun, or lower turn.min_free_gb (0 where memory cannot be read)")
                before_wait()
                waited = True
                _write_mark(mark, f"{need}\n")
                self.q.say_once(say, f"memory {holder} {ramping}", f"waiting for memory ({need})")
                test_lock.pause(self.q.sleep, "memory", self.q.environ)
        finally:
            mark.unlink(missing_ok=True)

    def drop(self) -> None:
        folder = self.q.held
        started = _mtime(folder / STARTED) if folder is not None else None
        self.q.release()
        if started is not None:
            build_busy.record(self.q.root, self.rule.name, started, self.q.clock())
        self.marker = ""
        if self.pool is not None:
            self.pool.drop()

    def give_back(self) -> None:
        """The place handed to the next in line, and this run's ticket back where it stood."""
        self.q.give_back()
        self.marker = ""

    @contextmanager
    def held(self, priority: bool, command: str, say=print):
        try:
            self.take(priority, command, say)
            yield self
        finally:
            self.drop()


def first_free(slots: list, priority: bool, command: str, say=print) -> BuildLock:
    """Waits in each given slot's line at once and takes the first place that frees, the earlier slot's when two are
    free; the run's tickets in the other lines go. A run nested in one of the slots, or holding a place, keeps it."""
    for slot in slots:
        if slot.q.held is not None or slot.passes_through():
            slot.take(priority, command, say)
            return slot
    lead = slots[0].q
    for slot in slots:
        if slot.quiet is not None:
            slot.quiet.wait(say, slot.environ)
            break
    for slot in slots:
        slot.q.enter(priority or slot.priority)
    try:
        while True:
            won = next((s for s in slots if s.q.attempt(priority or s.priority, "", command)), None)
            if won is not None:
                break
            text = "; ".join(f"{s.what()}: {s.q.waiting_text(True)}" for s in slots)
            lead.say_once(say, f"slots {text}", f"waiting for the first free build slot ({text})")
            test_lock.pause(lead.sleep, "slot", lead.environ)
    finally:
        for slot in slots:
            if slot.q.ticket is not None:
                test_lock.discard(slot.q.ticket)
                slot.q.ticket = None
    won.nested = False
    won.claim(say, command)
    return won
