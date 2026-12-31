"""`dispatch saver on|off|status`: a softer step before the usage hold (ADR-0212). While on, the plan starts no new item but one tagged urgent (the usage hold's own path, dispatch_usage.Hold with urgent_ok), running jobs finish, and a non-safety pull request's pre-read and fix rounds run on the `dispatch.saver` model and effort when the block names them. The state is an overlay file in the project's state folder that records its end, the reset of the weekly usage window the dispatcher already reads (or `--until`); every reader treats it as off once that time passes, so nothing undoes it. It never writes the hold file (`dispatch hold-fill`) or projects.json (`dispatch set`): those stay as a person left them."""

import json
import os
from datetime import datetime, timedelta
from pathlib import Path
from typing import Callable, List, NamedTuple, Optional, Tuple

from tasks import dispatch_hold, dispatch_pace, dispatch_state, dispatch_usage
from tasks.dispatch_config import Config, DispatchError

FILE = "saver.json"
WEEKLY = "seven_day"
VERBS = ("on", "off", "status")
WINDOW, UNTIL, AUTO, OFF, PACE = "window", "until", "auto", "off", "pace"
MAX_DAYS = 8
Say = Callable[[str], None]


class State(NamedTuple):
    """The saver as it stands: how it came on (`window`: the weekly reset as its end, `until`: `--until`, `auto`:
    dispatch.saver.weekly_share), why, when it ends, and who set it and when when a person did."""
    source: str
    why: str
    until: datetime
    by: Optional[str] = None
    since: Optional[str] = None


def path(cfg: Config) -> Path:
    return cfg.state_dir / FILE


def overlay(cfg: Config) -> Tuple[Optional[dict], Optional[str]]:
    """The overlay file's content, None when it is absent, and why it could not be read (that is, None for the content too:
    a damaged file is off, never a hold or a step down, since the saver is a saving and not a stop)."""
    try:
        data = json.loads(path(cfg).read_text(encoding="utf-8"))
    except FileNotFoundError:
        return None, None
    except OSError as exc:
        return None, type(exc).__name__
    except ValueError:
        return None, "not JSON"
    if not isinstance(data, dict) or data.get("source") not in (WINDOW, UNTIL, OFF) or dispatch_usage._at(data.get("until")) is None:
        return None, "not a saver file"
    return data, None


def weekly(cfg: Config, now: datetime) -> Optional[Tuple[Optional[float], datetime]]:
    """The weekly usage window's used share (None when the reading has none) and reset, as the usage file holds them; None
    when no weekly window with a reset in the future is on record."""
    window = dispatch_usage.read(cfg)["windows"].get(WEEKLY)
    reset = dispatch_usage._at((window or {}).get("resets_at"))
    if not isinstance(window, dict) or reset is None or reset <= now:
        return None
    used = window.get("used")
    used = 1.0 if used is None and window.get("status") == "rejected" else used
    return (float(used) if isinstance(used, (int, float)) and not isinstance(used, bool) else None), reset


def _auto(cfg: Config, now: datetime) -> Optional[State]:
    if not cfg.saver or not cfg.saver.weekly_share:
        return None
    found = weekly(cfg, now)
    if found is None or found[0] is None or found[0] < cfg.saver.weekly_share:
        return None
    return State(AUTO, f"the weekly usage window is {found[0]:.2f} used, at or over dispatch.saver.weekly_share "
                       f"{cfg.saver.weekly_share:g}", found[1])


def _paced(cfg: Config, now: datetime) -> Optional[State]:
    """The saver the usage pace's saver step turns on by itself (dispatch_pace), until the window's reset at the latest."""
    found = dispatch_pace.saver_why(cfg, now)
    return State(PACE, found[0], found[1]) if found else None


def _off_by_hand(cfg: Config, now: datetime) -> Optional[datetime]:
    data, _ = overlay(cfg)
    until = dispatch_usage._at((data or {}).get("until"))
    return until if data and data["source"] == OFF and until and until > now else None


def state(cfg: Config, now: Optional[datetime] = None) -> Optional[State]:
    """The saver while it is on, None when it is off: an overlay whose end has not passed, else the weekly share's own turn-on
    unless a person turned it off until the window's reset. Computed from the files on each read, so a saver past its end is
    off with no command."""
    now = now or dispatch_usage._now()
    data, _ = overlay(cfg)
    until = dispatch_usage._at((data or {}).get("until"))
    if data and until and until > now:
        if data["source"] == OFF:
            return None
        return State(data["source"], str(data.get("why") or "by hand"), until, data.get("by"), data.get("since"))
    return _auto(cfg, now) or _paced(cfg, now)


def hold(cfg: Config, now: Optional[datetime] = None) -> Optional[dispatch_usage.Hold]:
    """What the saver holds, in the usage hold's own shape: no new item starts but one tagged urgent, until the saver ends."""
    held = state(cfg, now)
    if held is None:
        return None
    return dispatch_usage.Hold(f"the token saver is on until {held.until:%a %H:%M} ({_how(held)}): no new job starts but an item "
                               "tagged urgent; running jobs finish", True, held.until)


def step(cfg: Config, safety: bool, now: Optional[datetime] = None) -> Tuple[str, str]:
    """The model and effort ("" for each that stays) a non-safety pull request's pre-read or fix round runs on instead while the
    saver is on and `dispatch.saver` names them; a safety pull request's never step down."""
    if safety or not cfg.saver or not (cfg.saver.model or cfg.saver.effort) or state(cfg, now) is None:
        return "", ""
    return cfg.saver.model, cfg.saver.effort


def pick(cfg: Config, safety: bool, model: str, effort: str, now: Optional[datetime] = None) -> Tuple[str, str]:
    """A fix round's model and effort as the item, fix_models and the round give them, or the saver's where it steps them down."""
    down = step(cfg, bool(safety), now)
    return down[0] or model, down[1] or effort


def _how(held: State) -> str:
    if held.source in (AUTO, PACE):
        return f"on by itself: {held.why}"
    return "set by hand" + (" with --until" if held.source == UNTIL else "")


def lines(cfg: Config, now: Optional[datetime] = None) -> List[str]:
    """The line `dispatch status` shows for the saver: its state, why and end time; none when it is off and unset."""
    now = now or dispatch_usage._now()
    _, unread = overlay(cfg)
    out = [f"saver: {path(cfg)} could not be read ({unread}), so it counts as off; `dispatch saver on|off --project {cfg.project}` "
           "replaces it"] if unread else []
    held = state(cfg, now)
    if held:
        who = f" by {held.by}" if held.by else ""
        since = f" since {held.since}" if held.since else ""
        named = " ".join(w for w in (cfg.saver.model, cfg.saver.effort) if w) if cfg.saver else ""
        down = f"; a non-safety pre-read and fix round run on {named}, a safety pull request's never step down" if named else ""
        out.append(f"saver on{since}{who}: {held.why}; ends {held.until:%a %H:%M}" +
                   (" (the weekly window's reset)" if held.source in (WINDOW, AUTO) else "") +
                   f"; no new job starts but an item tagged urgent, running jobs finish{down}; "
                   f"`dispatch saver off --project {cfg.project}` ends it now")
        return out
    ended = _off_by_hand(cfg, now)
    if ended:
        out.append(f"saver off by hand until {ended:%a %H:%M}: dispatch.saver.weekly_share would turn it on by itself before then")
    return out


def session_line(cfg: Config, now: Optional[datetime] = None) -> str:
    """The one line the session hook gives a coordinator while the saver is on; none when it is off."""
    held = state(cfg, now)
    if held is None:
        return ""
    return (f"The token saver is on for {cfg.project} until {held.until:%a %H:%M}: start no helper sessions and take as few turns "
            "as you can.")


def _until(text: Optional[str], cfg: Config, now: datetime) -> Tuple[datetime, str]:
    """The end `on` records and where it came from: `--until`, else the weekly window's reset the dispatcher read. DispatchError
    when there is none or it is not a time ahead within MAX_DAYS days."""
    if text:
        at = dispatch_usage._at(text)
        if at is None:
            raise DispatchError(f"--until {text!r} is not a time: give it as 2026-12-31T21:00 (local time, or with an offset)")
        source = UNTIL
    else:
        found = weekly(cfg, now)
        if found is None:
            raise DispatchError(f"saver on is refused: the weekly usage window's reset time ({WEEKLY}) is not in "
                                f"{dispatch_usage.path(cfg)} (no job's stream has reported it yet, or it reset), so there is no "
                                "end to record: give --until <time>, such as 2026-12-31T21:00")
        at, source = found[1], WINDOW
    if at <= now:
        raise DispatchError(f"saver on is refused: {at:%Y-%m-%d %H:%M} has passed")
    if at - now > timedelta(days=MAX_DAYS):
        raise DispatchError(f"saver on is refused: {at:%Y-%m-%d %H:%M} is over {MAX_DAYS} days ahead, past any usage window; "
                            "check --until")
    return at, source


def command(cfg: Config, verb: Optional[str], until: Optional[str], why: str, say: Say, now: Optional[datetime] = None,
            guard: Optional[Callable[[Config, Path], None]] = None) -> None:
    """`saver on|off|status` under the start lock, as the holds are set, and says what holds now. `on` records the end first and
    writes nothing when there is none; `off` removes the overlay, and when the weekly share would turn the saver on by itself it
    records an off that lasts until the window's reset, so it stays off."""
    if verb not in VERBS:
        raise DispatchError("saver takes on, off or status")
    if until and verb != "on":
        raise DispatchError("--until goes with `saver on`")
    now = now or dispatch_usage._now()
    if verb != "status":
        if guard:
            guard(cfg, Path.cwd())
        with dispatch_state.start_lock(cfg.state_dir):
            by = os.environ.get(cfg.role_env or "") or None
            if verb == "on":
                at, source = _until(until, cfg, now)
                data = {"source": source, "until": at.isoformat(timespec="seconds"), "since": dispatch_state.stamp(), "by": by,
                        "why": " ".join(why.split()) or ("the weekly window's share" if source == WINDOW else "until " + at.strftime("%a %H:%M"))}
            else:
                auto = _auto(cfg, now) or _paced(cfg, now)
                data = ({"source": OFF, "until": auto.until.isoformat(timespec="seconds"), "since": dispatch_state.stamp(), "by": by,
                         "why": "turned off by hand"} if auto else {})
            dispatch_hold.write_file(path(cfg), data)
    say("\n".join(lines(cfg, now)) or "saver: off")
