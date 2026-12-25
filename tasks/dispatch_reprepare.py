"""Each job blocked on its failed dispatch.prepare starts again once per pass of the prepare canary, with no person's step (ADR-0143)."""

import subprocess
from typing import Callable, List, Optional

from tasks import (
    dispatch_canary,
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


def blocked(records: List[dict]) -> List[dict]:
    """The latest record of each item when it is blocked on a failed prepare (the command failed, ran over its time or could not start)."""
    return [r for r in dispatch_state.latest_per_item(records) if r["state"] == "blocked" and r.get("prepare_failed")]


def retry(cfg: Config, hub: Optional[Hub], records: List[dict], say: Say, popen: Callable = subprocess.Popen,
          run: Callable = subprocess.run, free: Callable = dispatch_job.free_gb,
          machine: Callable = dispatch_gate.machine_wait) -> None:
    """Starts each blocked job once while the start gate is open, when the trunk's prepare check finds nothing and the prepare canary has
    passed since the job last started on a pass; a job that fails again under the same pass stays blocked until the next. Each start or
    wait said in a line. The caller holds the start lock."""
    due = blocked(records)
    if not due:
        return
    try:
        dispatch_job.fetch(cfg, run=run)
    except JobError as exc:
        say(f"{len(due)} job(s) blocked on dispatch.prepare wait: the trunk could not be fetched ({exc})")
        return
    held = dispatch_prepare.check(cfg, run) or dispatch_canary.gate(cfg, run, popen)
    if held:
        say(f"{len(due)} job(s) blocked on dispatch.prepare wait: {held}")
        return
    passed = dispatch_canary.passed(cfg)
    for rec in [r for r in due if passed and r.get("prepare_canary") != passed]:
        waits = dispatch_run.start_gate(cfg, records, free, machine)
        if waits:
            say(f"{rec['item']}: its prepare restart waits: {waits}")
            continue
        try:
            say(_again(cfg, hub or Hub(cfg.github, acts=cfg.state_dir), rec, records, passed, popen, run))
        except (JobError, OSError, dispatch_end.NotUnarmed) as exc:
            say(f"{rec['item']}: no prepare restart: {exc}")


def _again(cfg: Config, hub: Hub, rec: dict, records: List[dict], passed: str, popen: Callable, run: Callable) -> str:
    kind, mode = dispatch_retry.how(cfg, rec, run)
    if rec.get("pr"):
        dispatch_end.disarm_confirmed(hub, rec["pr"])
    was = rec["prepare_trunk"][:9] if rec.get("prepare_trunk") else "an unread trunk head"
    at = passed.split("@", 1)[1]
    new = dispatch_state.new_record(rec["item"], kind, rec["text"], rec["model"], rec["effort"], rec["safety"], rec["area"],
                                    rec["round"] + 1, rec.get("intent"), rec.get("report", False))
    dispatch_state.carry(new, rec)
    new.update(pr=rec.get("pr"), head=rec.get("head"), lane=f"{cfg.lane_name}{dispatch_state.lane_number(records)}", retry=mode,
               prev_worktree=rec.get("worktree"), prepare_canary=passed,
               note=f"restart after dispatch.prepare failed at {was}: the prepare canary passed at {at}")
    records.append(new)
    if not dispatch_run.launch(cfg, new, popen):
        return f"{rec['item']}: no prepare restart: {new['note']}"
    return (f"{rec['item']} restarted as {new['lane']}: dispatch.prepare failed at {was} and the prepare canary passed at {at}; "
            "a failure under the same pass stays blocked")
