"""The fill's passes after the client's outage: a waiting job's next round, and the re-read of a pull request whose pre-read could not run (ADR-0201)."""

from datetime import datetime
from pathlib import Path
from typing import Callable, List, Optional

from tasks import dispatch_preread, dispatch_retry, dispatch_run, dispatch_state, dispatch_usage, dispatch_web
from tasks.dispatch_config import Config
from tasks.dispatch_job import JobError

Say = Callable[[str], None]


def waiting(records: List[dict]) -> List[dict]:
    """The latest record of each item that ended waiting on the client and is a task round: a fix round that waits is held with
    its round kept (`fix_due`), which the retry pass starts."""
    return [r for r in dispatch_state.latest_per_item(records) if r["state"] == "waiting" and r["kind"] == "task"]


def held_reads(records: List[dict]) -> List[dict]:
    """The latest record of each open job pull request whose pre-read could not run at the head the record holds."""
    return [r for r in dispatch_state.latest_per_item(records)
            if r.get("pr") and r["state"] in dispatch_preread.OPEN and dispatch_preread.unavailable(r)]


def resume(cfg: Config, records: List[dict], say: Say, popen: Callable, run: Callable, free: Callable, machine: Callable,
           probe: Optional[dispatch_usage.Probe] = None, now: Optional[datetime] = None) -> None:
    """The next round of each waiting task in its kept worktree, no retry spent: when its wait is over, the start gate is open
    (the usage hold and the open breaker are in it) and its window has reset or a cheap check, made once for the pass, passes; a
    check that fails puts the job's next look one longer wait on. The caller holds the start lock."""
    now = now or datetime.now().astimezone()
    answers: List[bool] = []

    def cheap() -> bool:
        if not answers:
            answers.append(dispatch_usage.check(cfg, probe))
        return answers[0]

    for rec in waiting(records):
        why = dispatch_run.start_gate(cfg, records, free, machine, job=rec) or dispatch_usage.wait_left(rec, now)
        if why:
            say(f"{rec['item']}: its resume waits: {why}")
            continue
        kind = (rec.get("wait") or {}).get("kind")
        if not dispatch_usage.reset_passed(rec, now) and not cheap():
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


def reread(cfg: Config, records: List[dict], say: Say, run: Callable, settle: Callable[[int], object]) -> None:
    """The pre-read of each open job pull request whose read could not run, made again once the client is available, kept on
    the record, and the pull request then settled (the handler's event pass) so what holds it lifts at once; a read that
    cannot run again keeps it held. Nothing runs while the usage hold is on."""
    if dispatch_usage.hold(cfg):
        return
    for rec in held_reads(records):
        got = rec["pre_read"]
        tree = Path(rec["worktree"]) if rec.get("worktree") else None
        if tree is None or not tree.is_dir():
            continue
        fresh = dispatch_preread.read(cfg, rec, rec["pr"], got["head"], tree, run, web=dispatch_web.line(rec.get("web")))
        kept = dispatch_preread.keep(cfg, rec, fresh)
        say(f"{rec['item']} #{rec['pr']}: pre-read again: {fresh['note']}")
        if kept is not None and fresh["state"] != dispatch_preread.UNAVAILABLE:
            try:
                settle(rec["pr"])
            except (JobError, OSError, ValueError, RuntimeError) as exc:
                say(f"#{rec['pr']}: not settled, its next event does it: {exc}")
