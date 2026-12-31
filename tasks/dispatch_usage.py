"""The client's usage and availability: its rate limit windows read from the stream logs, the hold on new jobs over a threshold, and the breaker that two outage ends in a row across jobs open for every job until a window resets or a cheap check passes (ADR-0201)."""

import contextlib
import json
import os
import subprocess
import time
from datetime import datetime, timedelta
from pathlib import Path
from typing import Callable, List, NamedTuple, Optional, Sequence, Tuple

from tasks import client_adapter, dispatch_fill_holds, dispatch_state
from tasks.dispatch_config import Config

FILE = "usage.json"
BACKOFF_MIN = 5
BACKOFF_CAP_MIN = 240
STRIKES = 2
WAITS_MAX = 4
CHECK_MODEL = "haiku"
CHECK_COST_USD = 0.05
CHECK_TIMEOUT_S = 120.0
CHECK_PROMPT = "Reply with the single word ok."
LOG_HOURS = 12
HISTORY_DAYS = 8
HISTORY_MIN = 15
Notify = Callable[[str, str], str]
Say = Callable[[str], None]
Probe = Callable[[List[str], str, Path, float], dict]


class Hold(NamedTuple):
    """Why no new job starts: the words, whether a job tagged urgent starts anyway (a window over the threshold; never a
    client that is down), and when it lifts when that is known."""
    why: str
    urgent_ok: bool
    until: Optional[datetime]


def _now() -> datetime:
    return datetime.now().astimezone()


def _at(text: object) -> Optional[datetime]:
    try:
        at = datetime.fromisoformat(str(text))
    except ValueError:
        return None
    return at if at.tzinfo else at.astimezone()


def _iso(at: Optional[datetime]) -> Optional[str]:
    return at.isoformat(timespec="seconds") if at else None


def path(cfg: Config) -> Path:
    return cfg.state_dir / FILE


def read(cfg: Config) -> dict:
    """The usage file: its windows by name, its strikes (the latest outage end of each of the last jobs) and the breaker, None
    when closed; the empty shape when the file is absent or cannot be read."""
    try:
        data = json.loads(path(cfg).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        data = {}
    data = data if isinstance(data, dict) else {}
    history = data.get("history") if isinstance(data.get("history"), dict) else {}
    return {"windows": data.get("windows") if isinstance(data.get("windows"), dict) else {},
            "strikes": [s for s in data.get("strikes") or [] if isinstance(s, dict)],
            "breaker": data.get("breaker") if isinstance(data.get("breaker"), dict) else None,
            "history": {k: [r for r in v if isinstance(r, list) and len(r) == 3] for k, v in history.items() if isinstance(v, list)}}


def readings(cfg: Config, kind: str) -> List[Tuple[datetime, float, datetime]]:
    """The kept readings of a window kind, oldest first: when each was written, its used share and its window's reset."""
    out = []
    for at, used, reset in read(cfg)["history"].get(kind, []):
        at, reset = _at(at), _at(reset)
        if at and reset and isinstance(used, (int, float)) and not isinstance(used, bool):
            out.append((at, float(used), reset))
    return sorted(out, key=lambda r: r[0])


def _kept(history: dict, found: Sequence[client_adapter.Window], now: datetime) -> dict:
    """The history with each reading in `found` (each with its time) that is newer than its kind's last one added, thinned to
    one per HISTORY_MIN minutes unless the share moved, and readings past HISTORY_DAYS days dropped."""
    out = {k: [r for r in v if (_at(r[0]) or now) > now - timedelta(days=HISTORY_DAYS)] for k, v in history.items()}
    for w in found:
        if w.used is None or w.resets_at is None or w.at is None:
            continue
        rows = out.setdefault(w.kind, [])
        at = w.at
        last = _at(rows[-1][0]) if rows else None
        if last and (at <= last or (at - last < timedelta(minutes=HISTORY_MIN) and rows[-1][1] == w.used)):
            continue
        rows.append([_iso(at), w.used, _iso(w.resets_at)])
    return out


def _write(cfg: Config, data: dict) -> None:
    target = path(cfg)
    target.parent.mkdir(parents=True, exist_ok=True)
    tmp = target.with_suffix(f".{os.getpid()}.tmp")
    tmp.write_text(json.dumps(data, indent=1, sort_keys=True), encoding="utf-8")
    for attempt in range(dispatch_state.REPLACE_TRIES):
        try:
            os.replace(tmp, target)
            return
        except PermissionError:
            if attempt == dispatch_state.REPLACE_TRIES - 1:
                tmp.unlink(missing_ok=True)
                raise
            time.sleep(dispatch_state.REPLACE_WAIT_S)


def backoff(tries: int) -> timedelta:
    """The wait before the next look: BACKOFF_MIN minutes, doubled for each earlier try, to BACKOFF_CAP_MIN."""
    return timedelta(minutes=min(BACKOFF_MIN * 2 ** max(tries, 0), BACKOFF_CAP_MIN))


def recent_logs(records: Sequence[dict], now: Optional[datetime] = None) -> List[Path]:
    """The stream logs of the jobs that ran in the last LOG_HOURS, oldest change first, so the newest reading of a window wins;
    a log counts at `log_at` when the record has it (its change at the client's exit, which a pass end keeps, or a pass end's lost log's
    change when the record has none, before its end runner's beat), since the runner's beat keeps touching it to the close, so an older round's readings
    never pass newer ones; else at its change time."""
    now = now or _now()
    found = []
    for rec in records:
        try:
            log = Path(rec["log"])
            at = rec.get("log_at") if isinstance(rec.get("log_at"), (int, float)) else None
            changed = datetime.fromtimestamp(log.stat().st_mtime if at is None else at).astimezone()
        except (KeyError, TypeError, OSError, ValueError, OverflowError):
            continue
        if now - changed <= timedelta(hours=LOG_HOURS):
            found.append((changed, log))
    return [log for _, log in sorted(found, key=lambda x: x[0])]


def observe(cfg: Config, logs: Sequence[Path], now: Optional[datetime] = None, done: bool = False) -> None:
    """The newest rate limit event of each window in the logs (through the adapter) kept in the usage file, and the windows
    that reset already dropped, and the readings added to the history: each window at its event's time, and the newest one of a
    kind whose event gives no time at `now` (an older one with no time is never stamped now); nothing is written when there
    is nothing new and nothing to drop. `done`: the logs end a
    round in a result of the client's own with no outage, clean or not, which clears the streak of outage ends
    (clear_streak)."""
    if done:
        clear_streak(cfg)
    now, client, seen, found = now or _now(), client_adapter.of(cfg), {}, []
    for log in logs:
        for window in client.windows(log):
            seen[window.kind] = window
            found.append(window)
    with contextlib.suppress(OSError), _locked(cfg):
        data = read(cfg)
        kept = {k: v for k, v in data["windows"].items() if (_at(v.get("resets_at")) or now) > now}
        for kind, w in seen.items():
            if w.resets_at is None or w.resets_at > now:
                kept[kind] = {"used": w.used, "resets_at": _iso(w.resets_at), "status": w.status, "overage": w.overage,
                              "seen": dispatch_state.stamp()}
        dated = [w for w in found if w.at] + [w._replace(at=now) for w in seen.values() if not w.at]
        history = _kept(data["history"], sorted(dated, key=lambda w: w.at), now)
        if kept != data["windows"] or history != data["history"]:
            _write(cfg, {**data, "windows": kept, "history": history})


@contextlib.contextmanager
def _locked(cfg: Config):
    """The usage file's lock: a read, change and write of it held against another one's."""
    with dispatch_fill_holds.locked(path(cfg)):
        yield


def hold(cfg: Config, now: Optional[datetime] = None) -> Optional[Hold]:
    """What stops a new job now: the open breaker, else a window whose used share is at or over its own share of
    dispatch.usage_hold (the share of its kind as the adapter names it, else the default one; 0 is that window's hold off) and
    has not reset (a window the client is already spending overage in does not count); None when nothing does."""
    now, data = now or _now(), read(cfg)
    b = data["breaker"]
    if b:
        until = _at(b.get("until"))
        when = f"until {until:%a %H:%M}" if until and until > now else "until a cheap check passes"
        return Hold(f"the client is unavailable ({b.get('kind')}: {b.get('why')}) since {b.get('since')}: no job starts or "
                    f"retries {when}", False, until)
    worst = None
    for kind, w in sorted(data["windows"].items()):
        share = cfg.usage_share(kind)
        reset, used = _at(w.get("resets_at")), w.get("used")
        used = 1.0 if used is None and w.get("status") == client_adapter.REJECTED else used
        if (not share or not isinstance(used, (int, float)) or reset is None or reset <= now or w.get("overage") or used < share
                or (worst and reset <= worst[3])):
            continue
        worst = (kind, used, share, reset)
    if worst is None:
        return None
    kind, used, share, reset = worst
    return Hold(f"the client's {kind} usage window is {used:.2f} used, at or over its dispatch.usage_hold share {share:g}: no new "
                f"job starts until it resets at {reset:%a %H:%M} (an item tagged urgent still does)", True, reset)


def wait_left(rec: dict, now: Optional[datetime] = None) -> Optional[str]:
    """Why a job that ended waiting is not due yet: its own wait runs until a time; None when it is due or never waited."""
    w = rec.get("wait") or {}
    until = _at(w.get("until"))
    if until and until > (now or _now()):
        return f"{rec['item']} waits until {until:%a %H:%M}: its client's {w.get('kind')} error ({w.get('why')})"
    return None


def reset_passed(rec: dict, now: Optional[datetime] = None) -> bool:
    """Whether the window the record's wait named has reset by now (no check is needed to resume it)."""
    reset = _at((rec.get("wait") or {}).get("reset"))
    return bool(reset and reset <= (now or _now()))


def waiting_fields(rec: dict, found: client_adapter.Outage, records: Sequence[dict], now: Optional[datetime] = None) -> dict:
    """The record's change for a round the client's outage ended: its wait (the error, since when, until when and how many
    waits the item had before, the next one longer), its note, and the round not counted as one the client ran, so no retry or
    fix round is spent. `ends` counts this end and the item's outage ends since its last round whose client ran and ended
    with no wait (a result of its own, or the end the wait cap failed), so a retry after either counts from one."""
    now = now or _now()
    mine = [r["wait"] for r in records if r["item"] == rec["item"] and isinstance(r.get("wait"), dict)]
    tries = max((int(w.get("tries", -1)) + 1 for w in mine), default=0)
    ends = 1
    for r in sorted((r for r in records if r["item"] == rec["item"] and r["round"] < rec["round"]), key=lambda r: r["round"]):
        if isinstance(r.get("wait"), dict):
            ends += 1
        elif r.get("ended") and dispatch_state.spent(r):
            ends = 1
    reset = found.resets_at if found.resets_at and found.resets_at > now else None
    until = reset or now + backoff(tries)
    why = found.text or found.kind
    return {"wait": {"kind": found.kind, "why": why, "since": dispatch_state.stamp(), "until": _iso(until), "reset": _iso(reset),
                     "tries": tries, "ends": ends},
            "note": f"waiting: the client's {found.kind} error ({why}); no retry is spent, its worktree is kept, and it "
                    f"resumes " + (f"when the window resets at {reset:%a %H:%M}" if reset else
                                   f"at {until:%a %H:%M} if a cheap check passes, with longer waits after"),
            "client_started": False}


def postpone(cfg: Config, rec: dict, now: Optional[datetime] = None) -> None:
    """A waiting record whose cheap check failed: its next look one wait later, the wait doubled; written."""
    now, w = now or _now(), dict(rec.get("wait") or {})
    w["tries"] = int(w.get("tries", 0)) + 1
    w["until"] = _iso(now + backoff(w["tries"]))
    rec["wait"] = w
    dispatch_state.write(cfg.state_dir, rec)


def strike(cfg: Config, rec: dict, found: client_adapter.Outage, notify: Optional[Notify] = None,
           now: Optional[datetime] = None) -> bool:
    """An outage end of a job on record: the latest one of each job is kept, the last STRIKES of them, and when that many
    jobs in a row have ended so the breaker opens for every job and one line goes to report_to. Whether this one opened it."""
    now, opened = now or _now(), None
    with _locked(cfg):
        data = read(cfg)
        strikes = [s for s in data["strikes"] if s.get("item") != rec["item"]]
        strikes.append({"item": rec["item"], "round": rec["round"], "at": dispatch_state.stamp(), "kind": found.kind,
                        "reset": _iso(found.resets_at)})
        data["strikes"] = strikes[-STRIKES:]
        if len(data["strikes"]) >= STRIKES and data["breaker"] is None:
            resets = [r for r in (_at(s.get("reset")) for s in data["strikes"]) if r and r > now]
            reset = max(resets) if resets else None
            until = reset or now + backoff(0)
            opened = {"since": dispatch_state.stamp(), "until": _iso(until), "reset": _iso(reset), "kind": found.kind,
                      "why": found.text or found.kind, "tries": 0, "items": [s["item"] for s in data["strikes"]]}
            data.update(breaker=opened, strikes=[])
        _write(cfg, data)
    if opened and notify:
        notify(f"dispatch:usage:open:{opened['since']}",
               f"{cfg.project}: the client is unavailable ({opened['kind']}: {opened['why']}); {' and '.join(opened['items'])} "
               f"ended waiting. Fills, retries and resumes stop until " +
               (f"its window resets at {_at(opened['reset']):%a %H:%M}" if opened["reset"] else
                f"a cheap check passes (next look {_at(opened['until']):%H:%M}, then longer waits)") + ".")
    return bool(opened)


def clear_streak(cfg: Config) -> None:
    """A round that ended in a result of the client's own with no outage, an error result too, ends the run of outage ends."""
    if not read(cfg)["strikes"]:
        return
    with contextlib.suppress(OSError), _locked(cfg):
        data = read(cfg)
        _write(cfg, {**data, "strikes": []})


def check(cfg: Config, probe: Optional[Probe] = None) -> bool:
    """A cheap check: one tool-less read of a few words by the cheapest model under a small spend cap, through the adapter;
    whether the client answered it. A client that cannot be run, times out or answers with an error says no."""
    client = client_adapter.of(cfg)
    try:
        cfg.state_dir.mkdir(parents=True, exist_ok=True)
        cmd = client.check_argv(cfg.client, CHECK_MODEL, CHECK_COST_USD)
        obj = (probe or client.run_read)(cmd, CHECK_PROMPT, cfg.state_dir, CHECK_TIMEOUT_S)
    except (client_adapter.AdapterError, subprocess.TimeoutExpired, OSError, ValueError):
        return False
    return isinstance(obj, dict) and client.succeeded(obj)


def close(cfg: Config, how: str, notify: Optional[Notify] = None) -> bool:
    """The breaker closed, with one line to report_to; False when it was not open."""
    with _locked(cfg):
        data = read(cfg)
        b = data["breaker"]
        if b is None:
            return False
        _write(cfg, {**data, "breaker": None, "strikes": []})
    if notify:
        notify(f"dispatch:usage:close:{b.get('since')}",
               f"{cfg.project}: the client is back ({how}); it was unavailable since {b.get('since')} ({b.get('kind')}). Fills, "
               "retries and waiting jobs go on.")
    return True


def tend(cfg: Config, records: Sequence[dict], notify: Optional[Notify], say: Say, probe: Optional[Probe] = None,
         now: Optional[datetime] = None) -> None:
    """The fill's look at the client: the windows read from the recent stream logs, and an open breaker past its time closed
    when its window reset or a cheap check passes, else kept with a longer wait. A usage file whose lock times out or whose
    write fails leaves the breaker as it was, said in one line, and the fill goes on; the next fill looks again."""
    now = now or _now()
    observe(cfg, recent_logs(records, now), now)
    b = read(cfg)["breaker"]
    if b is None:
        return
    until, reset = _at(b.get("until")), _at(b.get("reset"))
    if until and until > now:
        return
    how = "its window reset" if reset and reset <= now else "a cheap check passed" if check(cfg, probe) else None
    tries = int(b.get("tries", 0)) + 1
    try:
        if how:
            close(cfg, how, notify)
        else:
            with _locked(cfg):
                data = read(cfg)
                if data["breaker"]:
                    data["breaker"].update(tries=tries, until=_iso(now + backoff(tries)))
                    _write(cfg, data)
    except OSError as exc:
        say(f"the client's breaker was left as it was: the usage file could not be written ({exc}); the next fill looks again")
        return
    say(f"the client's breaker is closed: {how}" if how else
        f"the client's breaker stays open: a cheap check failed, the next look is {backoff(tries).total_seconds() / 60:g} minutes on")


def lines(cfg: Config, now: Optional[datetime] = None) -> List[str]:
    """Status lines: the open breaker and why and until when, or the window that holds new jobs, and each live window."""
    now, data = now or _now(), read(cfg)
    out = []
    held = hold(cfg, now)
    b = data["breaker"]
    if b:
        until = _at(b.get("until"))
        out.append(f"client breaker open since {b.get('since')}: {b.get('kind')}: {b.get('why')}; every start waits until "
                   f"{f'{until:%a %H:%M}' if until else 'a cheap check passes'} and "
                   + ("its window resets" if b.get("reset") else "a cheap check passes") + f" (looks so far {b.get('tries', 0)})")
    elif held:
        out.append(f"fills held: {held.why}")
    live = [(k, v) for k, v in sorted(data["windows"].items()) if (_at(v.get("resets_at")) or now) > now]

    def said(kind: str, w: dict) -> str:
        used = f"{w['used']:.2f} used" if isinstance(w.get("used"), (int, float)) else str(w.get("status") or "seen")
        return f"{kind} {used}" + (f", resets {_at(w['resets_at']):%a %H:%M}" if _at(w.get("resets_at")) else "")
    if live:
        out.append("client usage: " + "; ".join(said(k, v) for k, v in live))
    return out
