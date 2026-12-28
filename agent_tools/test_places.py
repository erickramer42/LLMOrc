"""A test line's second place and each test turn's own temp folder, as lanes.json's `turn.queues.<q>.tests` names them: the count is read again each time a run asks, a second place needs the CPU idle share at the floor, and a reading that fails means one place."""

import json
import os
import re
import shutil
import sys
import tempfile
import time
from contextlib import contextmanager
from dataclasses import dataclass, field
from pathlib import Path

from agent_tools import MACHINE_TMP, build_lock

KEY = "tests"
KEYS = ("count", "min_idle_pct", "settle_s", "env")
MIN_IDLE_PCT = 40.0
SETTLE_S = 20.0
SAMPLE_S = 5.0
FRESH_S = 5.0
TMP_FILE = "tmp"
TMP_FOLDER = "tt"
OWNER = ".owner"
TMP_VARS = ("TEMP", "TMP", "TMPDIR")
PLACE = re.compile(r"\{(\w+)\}")
PLACES = ("turn_tmp", "state")
SOLO_MODES = ("run",)
_cache: dict = {}


class PlacesError(build_lock.TurnError, ValueError):
    """A `tests` setting that cannot be used, or a temp folder that cannot be made; the message names the fix."""


@dataclass(frozen=True)
class Rule:
    """One queue's setting: `count` test runs at once, each one past the first only at `min_idle_pct` of CPU idle and
    `settle_s` after the last run took its place, `env` set on each test run where the variable is unset; `on` when
    the queue has the setting at all."""
    count: int = 1
    min_idle_pct: float = MIN_IDLE_PCT
    env: dict = field(default_factory=dict)
    on: bool = False
    settle_s: float = SETTLE_S


def parse(value, queue: str) -> Rule:
    """`turn.queues.<queue>.tests` checked; the plain one-place rule when the queue has none."""
    at = f"turn.queues.{queue}.{KEY}"
    if value is None:
        return Rule()
    if not isinstance(value, dict):
        raise PlacesError(f"{at} is an object with {', '.join(KEYS)}")
    unknown = sorted(set(value) - set(KEYS))
    if unknown:
        raise PlacesError(f"{at} has {unknown[0]}; it takes {', '.join(KEYS)}")
    count = value.get("count", 1)
    if isinstance(count, bool) or not isinstance(count, int) or count < 1:
        raise PlacesError(f"{at}.count is a whole number, 1 or more: the test runs of this queue at once")
    settle = value.get("settle_s", SETTLE_S)
    if isinstance(settle, bool) or not isinstance(settle, (int, float)) or settle < 0:
        raise PlacesError(f"{at}.settle_s is a number of seconds, 0 or more: how long after a test run took its place "
                          f"the next one waits before the CPU is read")
    idle = value.get("min_idle_pct", MIN_IDLE_PCT)
    if isinstance(idle, bool) or not isinstance(idle, (int, float)) or not 0 <= idle <= 100:
        raise PlacesError(f"{at}.min_idle_pct is a number from 0 to 100: the CPU idle share a second test run needs")
    env = value.get("env", {})
    if not isinstance(env, dict) or not all(isinstance(v, str) for v in env.values()):
        raise PlacesError(f"{at}.env is an object of strings: variables set on a test run where they are unset")
    bad = [p for text in env.values() for p in PLACE.findall(text) if p not in PLACES]
    if bad:
        raise PlacesError(f"{at}.env names {{{bad[0]}}}; the placeholders are "
                          f"{', '.join('{' + k + '}' for k in PLACES)}")
    return Rule(count, float(idle), dict(env), True, float(settle))


def rule_of(queues: dict, queue: str) -> Rule:
    """The queue's rule among the turn section's queues; two places are refused on a queue another queue routes runs
    to, since a routed run tests in that queue's one copy of the tree."""
    entry = queues.get(queue)
    rule = parse(entry.get(KEY) if isinstance(entry, dict) else None, queue)
    routed = sorted(name for name, other in queues.items() if isinstance(other, dict)
                    and isinstance(other.get("route"), dict) and other["route"].get("queue") == queue)
    if rule.count > 1 and routed:
        raise PlacesError(f"turn.queues.{queue}.{KEY}.count is 1 on a queue that turn.queues.{routed[0]}.route sends "
                          f"runs to: its runs share one copy of the tree, so they stay one at a time")
    return rule


def read(source: Path | None, queue: str) -> Rule:
    """The queue's rule as lanes.json holds it now, the file parsed again when it changed; one place and nothing set
    when the file or the setting cannot be read."""
    if source is None:
        return Rule()
    try:
        found = source.stat()
        stamp = (found.st_mtime_ns, found.st_size)
        if _cache.get(str(source), (None, None))[0] != stamp:
            _cache[str(source)] = (stamp, json.loads(source.read_text(encoding="utf-8")))
        return rule_of(_cache[str(source)][1]["turn"]["queues"], queue)
    except (OSError, ValueError, KeyError, TypeError, AttributeError):
        return Rule()


def cpu_times(proc: Path = Path("/proc/stat")) -> tuple[float, float] | None:
    """The machine's idle and total CPU time so far, in one unit (Windows `GetSystemTimes`, Linux `/proc/stat`); None
    where neither reads."""
    if os.name == "nt":
        return _windows_times()
    try:
        first = proc.read_text(encoding="utf-8").splitlines()[0].split()
        cells = [float(cell) for cell in first[1:9]]
    except (OSError, IndexError, ValueError):
        return None
    if first[0] != "cpu" or len(cells) < 4:
        return None
    return cells[3] + (cells[4] if len(cells) > 4 else 0.0), sum(cells)


def _windows_times() -> tuple[float, float] | None:
    try:
        import ctypes
        from ctypes import wintypes

        idle, kernel, user = wintypes.FILETIME(), wintypes.FILETIME(), wintypes.FILETIME()
        if not ctypes.windll.kernel32.GetSystemTimes(ctypes.byref(idle), ctypes.byref(kernel), ctypes.byref(user)):
            return None
    except (OSError, AttributeError, ImportError):
        return None

    def ticks(stamp) -> float:
        return float((stamp.dwHighDateTime << 32) | stamp.dwLowDateTime)

    return ticks(idle), ticks(kernel) + ticks(user)


def idle_pct(sample_s: float = SAMPLE_S, times=cpu_times, sleep=time.sleep) -> float | None:
    """The share of CPU time the machine sat idle over `sample_s` seconds, 0 to 100; None when a reading fails or the
    two readings do not move forward."""
    first = times()
    if first is None:
        return None
    sleep(sample_s)
    second = times()
    if second is None:
        return None
    idle, total = second[0] - first[0], second[1] - first[1]
    if total <= 0 or idle < 0:
        return None
    return min(100.0, 100.0 * idle / total)


def _text(path: Path) -> str:
    try:
        return path.read_text(encoding="utf-8").strip()
    except OSError:
        return ""


def _mtime(path: Path) -> float:
    try:
        return path.stat().st_mtime
    except OSError:
        return 0.0


@dataclass
class Gate:
    """One run's view of a test line's places: `room` is the count lanes.json holds now (1 for a run with no temp
    folder of its own), `admit` whether a place beside live holders may be taken. `tmp` is this run's temp folder,
    None for a run that takes the line alone, as before the setting."""
    source: Path | None
    queue: str
    clock: object = time.time
    idle: object = idle_pct
    tmp: Path | None = None
    base: Path | None = None
    seen: list = field(default_factory=lambda: [None, None])
    why: str = ""

    def rule(self) -> Rule:
        return read(self.source, self.queue)

    def for_line(self, queue: str, tmp: Path | None) -> "Gate":
        """The gate of another run or line that reads the same lanes.json, with that run's temp folder."""
        return Gate(self.source, queue, self.clock, self.idle, tmp, self.base)

    def armed(self, queue: str, mode: str, pid: int) -> "Gate":
        """The gate of a turn of `mode` in the queue: with a temp folder of its own, `<temp>/tt/<pid>`, when the queue
        has the setting and the mode runs the queue's own tests; a `--run` command takes the line alone."""
        own = self.for_line(queue, None)
        if own.rule().on and mode not in SOLO_MODES:
            own.tmp = (self.base or Path(tempfile.gettempdir())) / TMP_FOLDER / str(pid)
        return own

    def room(self) -> int:
        return 1 if self.tmp is None else self.rule().count

    def admit(self, holders: list) -> bool:
        """Whether a place beside the live holders may be taken now: each of them runs in a temp folder of its own
        (its lock folder names it in `tmp`), the newest of them took its place `settle_s` ago or more, so its load
        shows in the reading and one reading never admits two runs, and the CPU idle share, read over SAMPLE_S after
        that holder took its place and kept for FRESH_S, is at the floor; a share that cannot be read admits nobody.
        `why` holds the refusal."""
        if any(not _text(Path(folder) / TMP_FILE) for folder in holders):
            self.why = "no further test place beside a run without a temp folder of its own"
            return False
        rule = self.rule()
        newest = max((_mtime(Path(folder) / TMP_FILE) for folder in holders), default=0.0)
        age = self.clock() - newest
        if 0 <= age < rule.settle_s:
            self.why = f"no further test place for {rule.settle_s - age:.0f} s: a test run just took its place"
            return False
        when = self.seen[0]
        if when is None or when < newest or not 0 <= self.clock() - when < FRESH_S:
            value = self.idle()
            self.seen = [self.clock(), value]
        value = self.seen[1]
        if value is None:
            self.why = "no further test place: the CPU idle share cannot be read"
            return False
        if value < rule.min_idle_pct:
            self.why = f"no further test place: CPU {value:.0f}% idle, {rule.min_idle_pct:g} needed"
            return False
        return True


def _is_link(path: Path) -> bool:
    junction = getattr(os.path, "isjunction", None)
    return os.path.islink(path) or bool(junction and junction(path))


def _writable(func, path, _exc) -> None:
    """rmtree's handler: a read-only file or folder made writable and tried once more, a link left as it is."""
    try:
        if not _is_link(Path(path)):
            os.chmod(path, 0o700)
        func(path)
    except OSError:
        pass


def remove(path: Path) -> bool:
    """A temp folder gone, True when nothing is left: a link in it is unlinked and never followed, a path that is
    itself a link is unlinked, and nothing raises."""
    try:
        if _is_link(path):
            try:
                os.unlink(path)
            except OSError:
                os.rmdir(path)
        elif path.is_dir():
            handler = {"onexc": _writable} if sys.version_info >= (3, 12) else {"onerror": _writable}
            shutil.rmtree(path, **handler)
        elif path.exists():
            path.unlink()
    except OSError:
        pass
    return not os.path.lexists(path)


def _owner_gone(text: str, is_alive, start_of) -> bool:
    """Whether the `<pid> <start time>` an owner file holds names a process that no longer runs, or another process
    now; False for a line that does not parse, so a file being written is left alone."""
    parts = text.split()
    if not parts or not parts[0].isdigit():
        return False
    pid = int(parts[0])
    if not is_alive(pid):
        return True
    began = start_of(pid) if len(parts) > 1 else None
    return began is not None and str(began) != parts[1]


def sweep(folder: Path, is_alive, start_of) -> None:
    """Each temp folder under `folder` whose owner file names a process that is gone, removed with its owner file; a
    folder whose owner runs, or that has no owner file, is left. Nothing raises."""
    try:
        owners = [p for p in folder.iterdir() if p.is_file() and p.name.endswith(OWNER)]
    except OSError:
        return
    for owner in owners:
        text = _text(owner)
        if not _owner_gone(text, is_alive, start_of) or _text(owner) != text:
            continue
        if remove(folder / owner.name[:-len(OWNER)]):
            try:
                owner.unlink()
            except OSError:
                pass


def make(path: Path, pid: int, is_alive, start_of) -> None:
    """This run's temp folder made empty, after the folders of runs that are gone are swept: the owner file
    `<pid> <start time>` beside it first, so a run killed at any point leaves a folder a later run can judge."""
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        sweep(path.parent, is_alive, start_of)
        began = start_of(pid)
        owner = path.with_name(path.name + OWNER)
        owner.write_text(f"{pid}{'' if began is None else f' {began}'}\n", encoding="utf-8")
        if not remove(path):
            raise OSError(f"{path} is in use")
        path.mkdir()
    except OSError as exc:
        raise PlacesError(f"the test run's temp folder {path} could not be made ({exc}): free it, or remove "
                          f"turn.queues.<q>.{KEY} from lanes.json to run with the machine's temp folder") from None


def child_env(env: dict, tmp: Path, rule: Rule, state: Path) -> dict:
    """What a test run's environment gains: TEMP, TMP and TMPDIR at its own folder, the machine's temp folder in
    AGENT_TOOLS_MACHINE_TMP (kept from an enclosing run) so a nested run of this tool resolves `{tmp}` as before, and
    each of the rule's `env` variables that is unset or empty, `{turn_tmp}` and `{state}` filled."""
    where = {"turn_tmp": tmp.as_posix(), "state": Path(state).as_posix()}
    found = {MACHINE_TMP: env.get(MACHINE_TMP) or tempfile.gettempdir(), **{name: str(tmp) for name in TMP_VARS}}
    for name, text in rule.env.items():
        if not env.get(name):
            found[name] = PLACE.sub(lambda m: where.get(m.group(1), m.group(0)), text)
    return found


@contextmanager
def temp(q, env: dict):
    """The environment a test step gains while the run holds a place it took with a temp folder of its own: the folder
    is made before the step and removed after it, a stop or a failure included; nothing for any other run."""
    gate = q.gate
    if gate is None or gate.tmp is None or q.held is None:
        yield {}
        return
    make(gate.tmp, q.me.winpid, q.is_alive, q.start_of)
    try:
        yield child_env(env, gate.tmp, gate.rule(), q.root)
    finally:
        if remove(gate.tmp):
            try:
                gate.tmp.with_name(gate.tmp.name + OWNER).unlink()
            except OSError:
                pass
