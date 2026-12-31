"""Jobs blocked on dispatch.prepare start again with no person's step: after a canary pass, or when memory frees within a budget (ADR-0143)."""

import subprocess
from typing import Callable, List, Optional

from tasks import (
    dispatch_canary,
    dispatch_cap,
    dispatch_cause,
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
    if not due or _held(cfg, len(due), say, popen, run):
        return
    passed = dispatch_canary.passed(cfg)
    for rec in [r for r in due if passed and r.get("prepare_canary") != passed]:
        waits = dispatch_run.start_gate(cfg, records, free, machine, job=rec)
        if waits:
            say(f"{rec['item']}: its prepare restart waits: {waits}")
            continue
        try:
            say(_again(cfg, hub or Hub(cfg.github, acts=cfg.state_dir, host=cfg.github_host), rec, records, passed, popen, run))
        except (JobError, OSError, dispatch_end.NotUnarmed) as exc:
            say(f"{rec['item']}: no prepare restart: {exc}")


def _held(cfg: Config, count: int, say: Say, popen: Callable, run: Callable) -> bool:
    try:
        dispatch_job.fetch(cfg, run=run)
    except JobError as exc:
        say(f"{count} job(s) blocked on dispatch.prepare wait: the trunk could not be fetched ({exc})")
        return True
    held = dispatch_prepare.check(cfg, run) or dispatch_canary.gate(cfg, run, popen)
    if held:
        say(f"{count} job(s) blocked on dispatch.prepare wait: {held}")
    return bool(held)


def memory_blocked(records: List[dict]) -> List[dict]:
    """The latest record of each item when it is blocked on a memory wait in dispatch.prepare that ran out."""
    return [r for r in dispatch_state.latest_per_item(records) if r["state"] == "blocked" and r.get("prepare_memory")]


def memory_retry(cfg: Config, hub: Optional[Hub], records: List[dict], say: Say, popen: Callable = subprocess.Popen,
                 run: Callable = subprocess.run, free: Callable = dispatch_job.free_gb,
                 machine: Callable = dispatch_gate.machine_wait, notify: Optional[dispatch_run.Notify] = None) -> None:
    """Starts each job blocked on a memory wait once the start gate is open and free memory reaches the GB the build needed; an item
    that has been blocked on memory more than fix_rounds times stays blocked, said and told to report_to once. The caller holds the start lock."""
    due = memory_blocked(records)
    if not due or _held(cfg, len(due), say, popen, run):
        return
    for rec in due:
        spent = sum(1 for r in records if r["item"] == rec["item"] and r.get("prepare_memory"))
        if spent > cfg.fix_rounds:
            text = f"{rec['item']}: blocked on memory {spent} times, past {cfg.fix_rounds} restarts: drop it or retry by hand"
            say(text)
            if notify:
                notify(f"dispatch:{rec['item']}:memory-spent", text)
            continue
        waits = dispatch_run.start_gate(cfg, records, free, machine, job=rec)
        room, need = free(), rec.get("memory_need")
        if not waits and need and not (isinstance(room, (int, float)) and room >= need):
            shown = f"{room:.1f} GB" if isinstance(room, (int, float)) else "unread"
            waits = f"free memory {shown} is under the {need:g} GB the build needs, held by {rec.get('memory_holder')}"
        if waits:
            say(f"{rec['item']}: its prepare restart waits for memory: {waits}")
            continue
        try:
            say(_again(cfg, hub or Hub(cfg.github, acts=cfg.state_dir, host=cfg.github_host), rec, records, "", popen, run, memory=True, notify=notify))
        except (JobError, OSError, dispatch_end.NotUnarmed) as exc:
            say(f"{rec['item']}: no prepare restart: {exc}")


def _again(cfg: Config, hub: Hub, rec: dict, records: List[dict], passed: str, popen: Callable, run: Callable, memory: bool = False,
           notify: Optional[dispatch_run.Notify] = None) -> str:
    """The restart round, or the block of a job with a pull request whose lineage is at its round cap. A restart of the
    round that was the one retry, or that carried it as spent, carries it as spent, so a memory restart never gives a
    second retry."""
    if rec.get("pr") and dispatch_cap.reached(cfg, records, rec["item"]):
        return dispatch_cap.block(cfg, rec, notify, hub)
    if memory:
        held = rec.get("memory_holder") or "an unread holder"
        note = f"restart after dispatch.prepare gave up waiting for memory (held by {held}): memory freed"
        marks = {"memory_restart": True}
        done = f"dispatch.prepare gave up waiting for memory (held by {held}) and memory freed; a new memory wait blocks it again, within the budget"
    else:
        was = rec["prepare_trunk"][:9] if rec.get("prepare_trunk") else "an unread trunk head"
        at = passed.split("@", 1)[1]
        note = f"restart after dispatch.prepare failed at {was}: the prepare canary passed at {at}"
        marks = {"prepare_canary": passed}
        done = f"dispatch.prepare failed at {was} and the prepare canary passed at {at}; a failure under the same pass stays blocked"
    kind, mode = dispatch_retry.how(cfg, rec, run)
    if rec.get("pr"):
        dispatch_end.disarm_confirmed(hub, rec["pr"])
    new = dispatch_state.new_record(rec["item"], kind, rec["text"], rec["model"], rec["effort"], rec["safety"], rec["area"],
                                    rec["round"] + 1, rec.get("intent"), rec.get("report", False))
    dispatch_state.carry(new, rec)
    new.update(pr=rec.get("pr"), head=rec.get("head"), lane=f"{cfg.lane_name}{dispatch_state.lane_number(records)}", retry=mode,
               prev_worktree=rec.get("worktree"), note=note, **marks)
    if dispatch_retry.retried(records, rec):
        new["retry_spent"] = True
    if dispatch_state.record_path(cfg.state_dir, new).exists():
        return f"{rec['item']}: no prepare restart: round {new['round']} has started already"
    dispatch_cause.mark(new, dispatch_cause.RESEND)
    records.append(new)
    if not dispatch_run.launch(cfg, new, popen):
        return f"{rec['item']}: no prepare restart: {new['note']}"
    return f"{rec['item']} restarted as {new['lane']}: {done}"
