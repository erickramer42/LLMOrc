"""A job blocked on its failed dispatch.prepare starts again once, after the trunk moves past the head it failed at and the trunk's prepare check passes (ADR-0143)."""

import subprocess
from typing import Callable, List, Optional

from tasks import (
    dispatch_end,
    dispatch_gate,
    dispatch_job,
    dispatch_prepare,
    dispatch_retry,
    dispatch_run,
    dispatch_state,
)
from tasks.dispatch_config import Config
from tasks.dispatch_hub import Hub
from tasks.dispatch_job import JobError

Say = Callable[[str], None]


def waiting(records: List[dict]) -> List[dict]:
    """The latest record of each item when it is blocked on a failed prepare at a known trunk head and is not itself the one retry."""
    return [r for r in dispatch_state.latest_per_item(records)
            if r["state"] == "blocked" and r.get("prepare_failed") and r.get("prepare_trunk") and not r.get("prepare_retry")]


def retry(cfg: Config, hub: Optional[Hub], records: List[dict], say: Say, popen: Callable = subprocess.Popen,
          run: Callable = subprocess.run, free: Callable = dispatch_job.free_gb,
          machine: Callable = dispatch_gate.machine_wait) -> None:
    """Starts each waiting job once while the start gate is open, when the trunk's head differs from the one its prepare failed at and
    dispatch_prepare.check finds nothing; each start or wait said in a line. The caller holds the start lock."""
    due = waiting(records)
    if not due:
        return
    try:
        dispatch_job.fetch(cfg, run=run)
    except JobError as exc:
        say(f"{len(due)} job(s) blocked on dispatch.prepare wait: the trunk could not be fetched ({exc})")
        return
    head = dispatch_prepare.trunk_head(cfg, cfg.repo, run)
    moved = [r for r in due if head and r["prepare_trunk"] != head]
    if not moved:
        return
    held = dispatch_prepare.check(cfg, run)
    if held:
        say(f"{len(moved)} job(s) blocked on dispatch.prepare wait: {held}")
        return
    for rec in moved:
        waits = dispatch_run.start_gate(cfg, records, free, machine)
        if waits:
            say(f"{rec['item']}: its prepare retry waits: {waits}")
            continue
        try:
            say(_again(cfg, hub or Hub(cfg.github, acts=cfg.state_dir), rec, records, head, popen, run))
        except (JobError, OSError, dispatch_end.NotUnarmed) as exc:
            say(f"{rec['item']}: no prepare retry: {exc}")


def _again(cfg: Config, hub: Hub, rec: dict, records: List[dict], head: str, popen: Callable, run: Callable) -> str:
    kind, mode = dispatch_retry.how(cfg, rec, run)
    if rec.get("pr"):
        dispatch_end.disarm_confirmed(hub, rec["pr"])
    was = rec["prepare_trunk"][:9]
    new = dispatch_state.new_record(rec["item"], kind, rec["text"], rec["model"], rec["effort"], rec["safety"], rec["area"],
                                    rec["round"] + 1, rec.get("intent"), rec.get("report", False))
    dispatch_state.carry(new, rec)
    new.update(pr=rec.get("pr"), head=rec.get("head"), lane=f"{cfg.lane_name}{dispatch_state.lane_number(records)}", retry=mode,
               prev_worktree=rec.get("worktree"), prepare_retry=head,
               note=f"retry after dispatch.prepare failed at {was}: the trunk is at {head[:9]} and its prepare check passes")
    records.append(new)
    if not dispatch_run.launch(cfg, new, popen):
        return f"{rec['item']}: no prepare retry: {new['note']}"
    return (f"{rec['item']} requeued once as {new['lane']}: dispatch.prepare failed at {was}, the trunk is at {head[:9]} and its "
            "prepare check passes; a second failure stays blocked")
