"""The fill's passes after the client's outage: a waiting job's next round, the re-read of a pull request whose pre-read could not run, and the safety read started again where it could not run (ADR-0201)."""

from datetime import datetime
from typing import Callable, List, Optional

from tasks import (
    dispatch_preread,
    dispatch_retry,
    dispatch_run,
    dispatch_safety_read,
    dispatch_state,
    dispatch_usage,
    dispatch_web,
)
from tasks.dispatch_config import Config, DispatchError
from tasks.dispatch_hub import Hub
from tasks.dispatch_job import JobError

Say = Callable[[str], None]
Start = Callable[[List[str], object], int]


def _now() -> datetime:
    return datetime.now().astimezone()


def waiting(records: List[dict]) -> List[dict]:
    """The latest record of each item that ended waiting on the client and is a task round: a fix round that waits is held with
    its round kept (`fix_due`), which the retry pass starts."""
    return [r for r in dispatch_state.latest_per_item(records) if r["state"] == "waiting" and r["kind"] == "task"]


def held_reads(records: List[dict]) -> List[dict]:
    """The latest record of each open job pull request whose pre-read could not run at the head the record holds."""
    return [r for r in dispatch_state.latest_per_item(records)
            if r.get("pr") and r["state"] in dispatch_preread.OPEN and dispatch_preread.unavailable(r)]


def _held(cfg: Config, records: List[dict], rec: dict, free: Callable, machine: Callable, now: datetime) -> Optional[str]:
    return dispatch_run.start_gate(cfg, records, free, machine, job=rec) or dispatch_usage.wait_left(rec, now)


def look(cfg: Config, free: Callable, machine: Callable, probe: Optional[dispatch_usage.Probe] = None,
         now: Optional[datetime] = None) -> Optional[bool]:
    """The resume pass's cheap check, made with the start lock free (it may take CHECK_TIMEOUT_S), once for every waiting task
    that is due and whose window has not reset: whether the client answered; None when no task needs it, so none is made."""
    now = now or _now()
    records = dispatch_state.read_all(cfg.state_dir)
    if any(not _held(cfg, records, r, free, machine, now) and not dispatch_usage.reset_passed(r, now) for r in waiting(records)):
        return dispatch_usage.check(cfg, probe)
    return None


def resume(cfg: Config, records: List[dict], say: Say, popen: Callable, run: Callable, free: Callable, machine: Callable,
           checked: Optional[bool], now: Optional[datetime] = None) -> None:
    """The next round of each waiting task in its kept worktree, no retry spent: when its wait is over, the start gate is open
    (the usage hold and the open breaker are in it) and its window has reset or the pass's cheap check (`checked`, look's
    answer) passed; a check that failed puts the job's next look one longer wait on, and a task no check was made for waits
    for the next fill's. The caller holds the start lock and read `records` under it."""
    now = now or _now()
    for rec in waiting(records):
        why = _held(cfg, records, rec, free, machine, now)
        if why:
            say(f"{rec['item']}: its resume waits: {why}")
            continue
        kind = (rec.get("wait") or {}).get("kind")
        if not dispatch_usage.reset_passed(rec, now) and not checked:
            if checked is None:
                say(f"{rec['item']}: its resume waits for the next fill's cheap check")
                continue
            dispatch_usage.postpone(cfg, rec, now)
            say(f"{rec['item']}: still waiting on the client's {kind} error: a cheap check failed, the next look is later")
            continue
        try:
            note, fields = dispatch_retry._resume_args(cfg, rec["item"], records, run)[1:]
            say(dispatch_retry._round(cfg, rec, popen, f"resumed after waiting on the client's {kind} error", "resume", records,
                                      **fields))
        except (JobError, OSError) as exc:
            say(f"{rec['item']}: its resume did not start: {exc}")
        records[:] = dispatch_state.read_all(cfg.state_dir)


def _claim(cfg: Config, rec: dict, now: datetime) -> Optional[dict]:
    """The record's unavailable read taken for one re-read under the start lock, the record read again from disk: its next
    look put one longer wait on, so another fill skips it meanwhile and a read that cannot run again waits longer; None when
    the read is not due or no longer held."""
    if (dispatch_usage._at(rec["pre_read"].get("next")) or now) > now:
        return None
    with dispatch_state.start_lock(cfg.state_dir):
        fresh = dispatch_state.on_disk(cfg.state_dir, rec)
        if fresh is None or not held_reads([fresh]) or (dispatch_usage._at(fresh["pre_read"].get("next")) or now) > now:
            return None
        tries = int(fresh["pre_read"].get("tries", 0)) + 1
        fresh["pre_read"] = {**fresh["pre_read"], "tries": tries,
                             "next": dispatch_usage._iso(now + dispatch_usage.backoff(tries))}
        dispatch_state.write(cfg.state_dir, fresh)
    rec.update(pre_read=fresh["pre_read"])
    return fresh["pre_read"]


def reread(cfg: Config, say: Say, run: Callable, settle: Callable[[int], object], now: Optional[datetime] = None,
           tree_at: Optional[Callable] = None) -> None:
    """With the start lock free: the pre-read of each open job pull request whose read could not run, made again once the
    client is available and its next look is due, in a detached worktree at the read's head removed after (the job's own
    may be gone or moved on), kept on the record, and the pull request then settled (the handler's event pass) so what holds
    it lifts at once. A read that cannot run again, or a tree that cannot be made, keeps it held, its next look later.
    Nothing runs while the usage hold is on."""
    if dispatch_usage.hold(cfg):
        return
    now = now or _now()
    for rec in held_reads(dispatch_state.read_all(cfg.state_dir)):
        got = _claim(cfg, rec, now)
        if got is None:
            continue
        head, pr = str(got["head"]), rec["pr"]
        try:
            with (tree_at or dispatch_safety_read.tree_at)(cfg, pr, head, run, "pre-read") as tree:
                fresh = dispatch_preread.read(cfg, rec, pr, head, tree, run, web=dispatch_web.line(rec.get("web")))
        except (DispatchError, OSError) as exc:
            say(f"{rec['item']} #{pr}: pre-read again not made, no tree at {head[:7]} ({exc}); still held, next look "
                f"{dispatch_usage._at(got['next']):%a %H:%M}")
            continue
        if fresh["state"] == dispatch_preread.UNAVAILABLE:
            fresh.update(tries=got["tries"], next=got["next"])
        kept = dispatch_preread.keep(cfg, rec, fresh)
        say(f"{rec['item']} #{pr}: pre-read again: {fresh['note']}")
        if kept is not None and fresh["state"] != dispatch_preread.UNAVAILABLE:
            try:
                settle(pr)
            except (JobError, OSError, ValueError, RuntimeError) as exc:
                say(f"#{pr}: not settled, its next event does it: {exc}")


def safety_again(cfg: Config, say: Say, start: Start, settle: Callable[[int], object], hub: Optional[Hub] = None,
                 now: Optional[datetime] = None) -> None:
    """With the start lock free, once the client is available: the safety read of each open job pull request whose read at
    its head could not run (the client's outage, or a push under the usage hold) started again (on_push) once its marker's
    next look is due, so a read that cannot run again waits longer each time, and a pull request held for it settled once a
    read there has ended, so the hold lifts without waiting for an event."""
    if not (cfg.safety_read and cfg.safety_read.on) or dispatch_usage.hold(cfg):
        return
    now = now or _now()
    for rec in dispatch_state.latest_per_item(dispatch_state.read_all(cfg.state_dir)):
        if not (rec.get("pr") and rec.get("head") and rec["state"] in dispatch_preread.OPEN):
            continue
        got = dispatch_safety_read.marker(cfg, rec["pr"], rec["head"]) or {}
        if got.get("state") == dispatch_safety_read.UNAVAILABLE:
            if (dispatch_usage._at(got.get("next")) or now) > now:
                continue
            said = dispatch_safety_read.on_push(cfg, rec["pr"], start, hub, now)
            if said:
                say(f"{rec['item']} #{rec['pr']}: {said}")
        elif (rec["state"] == "held" and str(rec.get("note") or "").startswith(dispatch_safety_read.HELD)
              and got.get("state") not in (None, dispatch_safety_read.RUNNING)):
            try:
                settle(rec["pr"])
            except (JobError, OSError, ValueError, RuntimeError) as exc:
                say(f"#{rec['pr']}: not settled, its next event does it: {exc}")
