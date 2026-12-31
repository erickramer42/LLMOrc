"""Usage pace of the client's weekly window against a plan line, and the steps that slow the fill (dispatch.pace); no model."""

import json
from datetime import datetime, timedelta
from pathlib import Path
from typing import Callable, List, NamedTuple, Optional, Sequence, Tuple

from tasks import client_adapter, dispatch_hold, dispatch_share, dispatch_usage, token_spend
from tasks.dispatch_config import Config, DispatchError, load

WEEKLY = "seven_day"
WEEK = timedelta(days=7)
FILE = "pace.json"
STALE_H = 3.0
SPAN_H = 6.0
SPEEDS_H = (6, 24)
GAP = 0.10
HALVE_H = 6.0
SAVER_H = 24.0
SAME_WINDOW = timedelta(hours=1)
ON_LINE, OVER, UNDER, HALVE, SAVER = "on the line", "over", "under", "halve", "saver"
Point = Tuple[datetime, float]
Reading = Tuple[datetime, float, datetime]
Notify = Callable[[str, str], str]


class Pace(NamedTuple):
    """The weekly window's pace now. `known` False: `why` says why and nothing else counts. `speeds` is points per hour at the
    metering in force now, one for each of SPEEDS_H (None: the readings do not reach that far back); `reaches` the projected
    time of the usage_hold share (None: no projection, or not before the reset); `early_h` how many hours before the next
    point's time its share is projected to be passed; `step` the step the numbers call for, whether or not the key is on."""
    known: bool
    why: str = ""
    used: float = 0.0
    expected: float = 0.0
    planned: bool = False
    speeds: Tuple[Optional[float], ...] = ()
    reaches: Optional[datetime] = None
    hold: float = 0.0
    reset: Optional[datetime] = None
    point: Optional[Point] = None
    early_h: Optional[float] = None
    projected: bool = False
    step: str = ON_LINE


def _factor(cfg: Config, at: datetime) -> float:
    until = cfg.pace.metering_until
    return cfg.pace.metering_factor if until and at < until else 1.0


def _units(cfg: Config, a: datetime, b: datetime) -> float:
    """Hours from a to b, each counted at the metering factor in force then."""
    until, f = cfg.pace.metering_until, cfg.pace.metering_factor
    hours = (b - a).total_seconds() / 3600
    if not until or until <= a or f == 1.0:
        return hours
    before = (min(b, until) - a).total_seconds() / 3600
    return before * f + (hours - before)


def _advance(cfg: Config, start: datetime, units: float) -> datetime:
    """The time when `units` of metered hours from `start` have passed."""
    until, f = cfg.pace.metering_until, cfg.pace.metering_factor
    if until and start < until and f != 1.0:
        cap = (until - start).total_seconds() / 3600 * f
        if units <= cap:
            return start + timedelta(hours=units / f)
        units, start = units - cap, until
    return start + timedelta(hours=units)


def plan_line(cfg: Config, reset: datetime) -> Tuple[List[Point], bool]:
    """The plan line's points from the window's start at 0 through dispatch.pace.points inside the window to the reset at 1
    (a point at the reset replaces that end), and whether a point shaped it: with none it is an even week."""
    start = reset - WEEK
    inner = [(t, s) for t, s in cfg.pace.points if start < t <= reset]
    end = [] if inner and inner[-1][0] >= reset else [(reset, 1.0)]
    return [(start, 0.0), *inner, *end], bool(inner)


def expected(points: Sequence[Point], at: datetime) -> float:
    """The plan line's share at a time, straight between its points."""
    for (t0, s0), (t1, s1) in zip(points, points[1:]):
        if at <= t1:
            span = (t1 - t0).total_seconds()
            return s0 + (s1 - s0) * max(0.0, (at - t0).total_seconds()) / span if span > 0 else s1
    return points[-1][1]


def _window(rows: Sequence[Reading]) -> List[Reading]:
    """The readings of the newest reading's window (one reset, give or take SAME_WINDOW)."""
    reset = rows[-1][2]
    return [r for r in rows if abs(r[2] - reset) <= SAME_WINDOW]


def measure(cfg: Config, now: datetime, rows: Optional[Sequence[Reading]] = None, latched: bool = False) -> Pace:
    """The pace from the readings (the kept ones when none are given) at `now`; `latched` is the saver step on since an
    earlier look, which holds while the used share is over the line or the projection still halves (so the saver does not
    go off and on again from one hour's speed to the next). The speed is kept as work at full metering (a share
    read under dispatch.pace.metering counts `factor` per action), so a projection past the metering time runs faster.
    Over or under the line by GAP is a notice; projected to pass the next point's share HALVE_H hours early halves
    max_jobs, SAVER_H hours early turns the saver on. An old or missing reading is unknown, and no projection comes from
    under SPAN_H hours of readings."""
    rows = sorted(dispatch_usage.readings(cfg, WEEKLY) if rows is None else rows, key=lambda r: r[0])
    rows = [r for r in rows if r[0] <= now]
    if not rows:
        return Pace(False, f"no {WEEKLY} reading is kept yet")
    rows = _window(rows)
    at, used, reset = rows[-1]
    age = (now - at).total_seconds() / 3600
    if reset <= now:
        return Pace(False, f"the {WEEKLY} window of the newest reading reset at {reset:%a %H:%M}")
    if age > STALE_H:
        return Pace(False, f"the newest {WEEKLY} reading is {age:.0f} h old (over {STALE_H:g})")
    points, planned = plan_line(cfg, reset)
    line = expected(points, now)
    work = {}
    for hours in SPEEDS_H:
        base = [r for r in rows if r[0] <= at - timedelta(hours=hours)]
        if base:
            units = _units(cfg, base[-1][0], at)
            work[hours] = (used - base[-1][1]) / units if units > 0 else None
    speeds = tuple(None if work.get(h) is None else work[h] * _factor(cfg, now) * 100 for h in SPEEDS_H)
    hold = cfg.usage_share(WEEKLY) or 1.0
    projected = (at - rows[0][0]) >= timedelta(hours=SPAN_H) and work.get(SPEEDS_H[0]) is not None
    rate = work.get(SPEEDS_H[0]) if projected else None

    def passes(share: float) -> Optional[datetime]:
        if used >= share:
            return at
        if not rate or rate <= 0:
            return None
        return _advance(cfg, at, (share - used) / rate)
    reaches = passes(hold) if projected else None
    reaches = reaches if reaches and reaches <= reset else None
    point = next((p for p in points[1:] if p[0] > now), None)
    early = None
    if projected and point:
        when = passes(point[1])
        early = (point[0] - when).total_seconds() / 3600 if when else None
    if early is not None and early >= SAVER_H or latched and (used > line or early is not None and early >= HALVE_H):
        step = SAVER
    elif early is not None and early >= HALVE_H:
        step = HALVE
    elif used - line >= GAP - 1e-9:
        step = OVER
    elif line - used >= GAP - 1e-9:
        step = UNDER
    else:
        step = ON_LINE
    return Pace(True, "", used, line, planned, speeds, reaches, hold, reset, point, early, projected, step)


def path(cfg: Config) -> Path:
    return cfg.state_dir / FILE


def _state(cfg: Config) -> dict:
    """The pace file: the window's reset, the steps told in it and the saver step's latch; empty when absent or unreadable."""
    try:
        data = json.loads(path(cfg).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def _latched(data: dict, rows: Sequence[Reading], now: datetime) -> bool:
    """Whether the pace file's saver latch is set for the window of the newest reading at or before `now` (its stored reset
    that window's, give or take SAME_WINDOW): a latch of an earlier window never carries into the next one."""
    stored = dispatch_usage._at(data.get("reset"))
    rows = [r for r in rows if r[0] <= now]
    if not data.get("saver") or stored is None or not rows:
        return False
    return abs(max(rows, key=lambda r: r[0])[2] - stored) <= SAME_WINDOW


def _look(cfg: Config, now: datetime) -> Tuple[Pace, dict, Sequence[Reading]]:
    """The pace at `now` with the pace file's saver latch for the window, the pace file and the readings it came from."""
    data, rows = _state(cfg), dispatch_usage.readings(cfg, WEEKLY)
    return measure(cfg, now, rows, _latched(data, rows, now)), data, rows


def now_pace(cfg: Config, now: Optional[datetime] = None) -> Pace:
    """The pace at `now` with the saver latch the pace file holds for the window."""
    return _look(cfg, now or dispatch_usage._now())[0]


def in_force(cfg: Config, now: Optional[datetime] = None) -> Optional[Pace]:
    """The pace when its step slows the fill (halve or saver) with the key on; None otherwise, and when the pace is unknown."""
    if not cfg.pace.on:
        return None
    pace = now_pace(cfg, now)
    return pace if pace.known and pace.step in (HALVE, SAVER) else None


def halved(cfg: Config) -> int:
    return max(1, cfg.max_jobs // 2)


def slots(cfg: Config, now: Optional[datetime] = None) -> Optional[Tuple[int, str]]:
    """The job slots the halve step leaves an item not tagged urgent, and the words that hold it; None when no step halves."""
    pace = in_force(cfg, now)
    if pace is None or pace.step != HALVE:
        return None
    return halved(cfg), (f"the usage pace halves max_jobs to {halved(cfg)}: {_why(pace)} (an item tagged urgent still takes "
                         f"all {cfg.max_jobs})")


def saver_why(cfg: Config, now: Optional[datetime] = None) -> Optional[Tuple[str, datetime]]:
    """Why the pace turns the saver on and the window's reset; None when its step is not the saver or the key is off. While
    the pace is unknown the pace file's latch stands (an old or missing reading changes nothing): the saver stays on when
    the latch is set for the newest reading's window (or no reading is kept), until the reset the file stored."""
    if not cfg.pace.on:
        return None
    now = now or dispatch_usage._now()
    pace, data, rows = _look(cfg, now)
    off = (f"it goes off once the used share is back under the plan line and not projected to pass its next point "
           f"{HALVE_H:g} h early")
    if pace.known:
        return (f"the usage pace: {_why(pace)}; {off}", pace.reset) if pace.step == SAVER else None
    stored = dispatch_usage._at(data.get("reset"))
    if data.get("saver") and stored and stored > now and (_latched(data, rows, now) or not [r for r in rows if r[0] <= now]):
        return (f"the usage pace's saver step stands while the pace is unknown ({pace.why}); {off}, "
                "and at the window's reset at the latest"), stored
    return None


def _why(pace: Pace) -> str:
    if pace.early_h is not None and pace.point and pace.early_h >= HALVE_H:
        return (f"the weekly window is projected to pass {pace.point[1]:.2f} {pace.early_h:.0f} h before "
                f"{pace.point[0]:%a %H:%M}")
    return f"the weekly window is {pace.used:.2f} used, over the plan line's {pace.expected:.2f}"


def _step_text(cfg: Config, pace: Pace) -> str:
    if pace.step == HALVE:
        return f"halve max_jobs {cfg.max_jobs} -> {halved(cfg)}, {_why(pace)}"
    if pace.step == SAVER:
        return f"saver on, {_why(pace)}"
    if pace.step == OVER:
        return f"over the line by {100 * (pace.used - pace.expected):.0f} points"
    if pace.step == UNDER:
        return f"under the line by {100 * (pace.expected - pace.used):.0f} points: unused share is lost work"
    return ON_LINE


def line(cfg: Config, now: Optional[datetime] = None, pace: Optional[Pace] = None) -> str:
    """The one pace line `dispatch status` and the round digest show."""
    pace = pace or now_pace(cfg, now)
    if not pace.known:
        return f"pace: unknown ({pace.why}); no step changes"
    speeds = ", ".join(f"{s:+.1f} points/h over {h} h" if s is not None else f"unknown over {h} h"
                       for h, s in zip(SPEEDS_H, pace.speeds))
    end = (f"reaches usage_hold {pace.hold:g} {pace.reaches:%a %H:%M}" if pace.reaches else
           f"no projection (under {SPAN_H:g} h of readings)" if not pace.projected else f"not at usage_hold {pace.hold:g} before")
    step = _step_text(cfg, pace)
    return (f"pace: {WEEKLY} {pace.used:.2f} used, {pace.expected:.2f} expected by now ({'plan' if pace.planned else 'even'} "
            f"line), {speeds}; {end} the reset {pace.reset:%a %H:%M}; step: "
            + (step if cfg.pace.on else f"none, dispatch.pace is off (would be: {step})"))


def lines(cfg: Config, now: Optional[datetime] = None) -> List[str]:
    """`dispatch status`'s pace line; none when dispatch.pace is off and no current reading is kept to measure."""
    pace = now_pace(cfg, now)
    return [line(cfg, now, pace)] if pace.known or cfg.pace.on else []


def brief(cfg: Config, now: Optional[datetime] = None, pace: Optional[Pace] = None) -> str:
    """The pace line cut for the round digest: used, expected by now, the speed, the projected end and the step in force."""
    pace = pace or now_pace(cfg, now)
    if not pace.known:
        return f"unknown ({pace.why})"
    speed = pace.speeds[0] if pace.speeds else None
    end = f"usage_hold {pace.reaches:%a %H:%M}" if pace.reaches else "no end before the reset" if pace.projected else "no projection"
    step = pace.step if cfg.pace.on else f"off (would be {pace.step})"
    return (f"{pace.used:.2f} used, {pace.expected:.2f} expected, "
            + (f"{speed:+.1f} points/h, " if speed is not None else "speed unknown, ") + f"{end}, step {step}")


def tend(cfg: Config, notify: Optional[Notify], now: Optional[datetime] = None) -> Optional[Pace]:
    """The fill's look at the pace with the key on: the saver latch set when the saver step comes and cleared once the share
    is back under the line, and each step told to report_to once in the window. An unknown pace changes nothing."""
    if not cfg.pace.on:
        return None
    now = now or dispatch_usage._now()
    pace, data, _ = _look(cfg, now)
    if not pace.known:
        return pace
    reset = pace.reset.isoformat(timespec="seconds")
    if data.get("reset") != reset:
        data = {"reset": reset, "told": [], "saver": False}
    told, was = list(data.get("told") or []), bool(data.get("saver"))
    latch = pace.step == SAVER
    tell = []
    if pace.step != ON_LINE and pace.step not in told:
        tell.append((pace.step, f"{cfg.project}: usage pace: {_step_text(cfg, pace)}" + (
            "; no new job starts but an item tagged urgent" if pace.step == SAVER else "") + f". {line(cfg, now, pace)}"))
    if was and not latch and "saver-off" not in told:
        tell.append(("saver-off", f"{cfg.project}: usage pace: the weekly window is back under the plan line "
                                  f"({pace.used:.2f} against {pace.expected:.2f}); the pace's saver is off again."))
    new = {"reset": reset, "told": told + [k for k, _ in tell], "saver": latch}
    if new != data:
        try:
            dispatch_hold.write_file(path(cfg), new)
        except OSError:
            return pace
    for key, text in tell:
        if notify:
            notify(f"dispatch:pace:{key}:{reset}", text)
    return pace


def spend_lines(cfg: Config, now: Optional[datetime] = None, root: Optional[Path] = None) -> List[str]:
    """This window's spend by project and kind from the client's transcripts at dispatch.prices, each project against its
    dispatch.pace.target_usd: the window from the weekly reading's reset, else the last 7 days."""
    now = now or dispatch_usage._now()
    rows = dispatch_usage.readings(cfg, WEEKLY)
    start = rows[-1][2] - WEEK if rows and rows[-1][2] > now else now - WEEK
    names, found = dispatch_share.names(cfg.projects_file), []
    for name in names or [cfg.project]:
        try:
            other = cfg if name == cfg.project else load(name, cfg.projects_file)
        except (DispatchError, OSError, ValueError):
            continue
        found.append((name, other))
    where = token_spend.places((n, c.repo, c.worktree_root) for n, c in found)
    msgs = token_spend.messages(root or client_adapter.of(cfg).transcripts(), start, now)
    got = token_spend.split(msgs, where, cfg.prices)
    out = [f"spend since {start:%a %m-%d %H:%M} (the client's transcripts at dispatch.prices):"]
    for name, other in found:
        jobs, sessions = got.usd.get((name, token_spend.JOB), 0.0), got.usd.get((name, token_spend.SESSION), 0.0)
        target = other.pace.target_usd
        out.append(f"  {name}: {jobs + sessions:.0f} USD (jobs {jobs:.0f}, interactive sessions {sessions:.0f})" +
                   (f" of a weekly target {target:g} ({100 * (jobs + sessions) / target:.0f}%)" if target else ", no target"))
    rest = got.usd.get((token_spend.OTHER, token_spend.OTHER), 0.0)
    if rest:
        out.append(f"  other folders: {rest:.0f} USD")
    if got.unpriced:
        out.append("  unpriced (no dispatch.prices class): " + ", ".join(f"{m} {n} messages" for m, n in got.unpriced.most_common()))
    return out


def command(cfg: Config, say: Callable[[str], None], now: Optional[datetime] = None, root: Optional[Path] = None) -> None:
    """`dispatch pace`: the pace line and this window's spend."""
    say(line(cfg, now))
    for text in spend_lines(cfg, now, root):
        say(text)
