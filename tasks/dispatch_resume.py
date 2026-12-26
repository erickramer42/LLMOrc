"""The resume of a job whose runner died, in its own worktree, before the one automatic retry (ADR-0143)."""

import subprocess
import sys
from pathlib import Path
from typing import Callable, List, Optional, Set

from tasks import (
    dispatch_cap,
    dispatch_end,
    dispatch_gate,
    dispatch_hold,
    dispatch_job,
    dispatch_run,
    dispatch_state,
    dispatch_strand,
    stop_writes,
)
from tasks.dispatch_config import Config
from tasks.dispatch_hub import Hub, HubError
from tasks.dispatch_notify import notifier

Say = Callable[[str], None]
CRASH = "Traceback (most recent call last)"
AUTO = ("fresh", "resume")
KEPT = ("only", "owner_note", "extra_round", "question", "answer", "by_lean", "continued", "resume_note", "avoid_call")
REPO = Path(__file__).resolve().parent.parent
TASK = "llmorch dispatch-resume {project}"
DELAY = "0002:00"


def lost(records: List[dict]) -> List[dict]:
    """The newest record of each item that is lost with a runner pid on record, so a runner that ran and died."""
    return [r for r in dispatch_state.latest_per_item(records)
            if r["state"] == "lost" and r.get("fault") == "lost" and r.get("runner_pid") and not r.get("config")]


def crashed(cfg: Config, rec: dict) -> bool:
    """Whether the runner ended on its own error: its log holds a Python traceback, so the loss is the job's own failure."""
    log = cfg.state_dir / "logs" / f"{rec['item']}-{rec['round']}.runner.log"
    try:
        return CRASH in log.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return False


def _branch_of(tree: str, run: Callable) -> str:
    out = run(["git", "-C", tree, "symbolic-ref", "--quiet", "--short", "HEAD"], capture_output=True, text=True,
              encoding="utf-8", check=False)
    return (out.stdout or "").strip() if out.returncode == 0 else ""


def refusal(cfg: Config, hub: Hub, rec: dict, records: List[dict], run: Callable) -> str:
    """Why the lost job is not resumed, so the one automatic retry and then the block take it as before; empty when it is.
    resume_max counts the resumes of the item's whole lineage, so a retry or restart between them starts no new count."""
    if dispatch_state.resumes_run(records, rec["item"]) >= cfg.resume_max:
        return f"resumed {cfg.resume_max} times already (resume_max)"
    if crashed(cfg, rec):
        return "its runner ended on its own error"
    if rec["safety"] and not rec.get("pr"):
        try:
            opened = hub.for_branch(rec["branch"])
        except HubError as exc:
            return f"a safety job whose branch's pull requests cannot be read: {exc}"
        if opened:
            dispatch_end.find_pull(cfg, hub, rec)
            return f"a safety job whose branch has pull request #{opened[0]} is never resumed"
    if rec["safety"] and rec.get("pr"):
        return "a safety job with a pull request is never resumed"
    tree = rec.get("worktree")
    if not tree or not Path(tree).is_dir():
        return "it has no worktree to resume in"
    if dispatch_job.leftover(Path(tree), run):
        return f"{tree} is no worktree of its own"
    on = _branch_of(tree, run)
    if on != rec["branch"]:
        return f"its worktree {tree} is on {on or 'no branch'}, not its own branch {rec['branch']}"
    if any(r is not rec and r["state"] == "running" and r.get("worktree") == tree for r in records):
        return f"a running round uses {tree}"
    if rec.get("pr"):
        try:
            state = hub.view(rec["pr"])["state"]
        except HubError as exc:
            return f"#{rec['pr']} cannot be read: {exc}"
        if state != "OPEN":
            return f"#{rec['pr']} is {str(state).lower()}"
    return ""


def resume_one(cfg: Config, hub: Hub, rec: dict, records: List[dict], notify: dispatch_run.Notify, popen: Callable) -> str:
    """The lost job's next round in its own worktree, with its kind, text, model, effort and pull request, disarmed first; it is
    no retry, and a round that was the one retry passes that on. The caller holds the start lock and has passed the start gate."""
    if rec.get("pr"):
        try:
            dispatch_end.disarm_confirmed(hub, rec["pr"])
        except dispatch_end.NotUnarmed as exc:
            return f"{rec['item']}: not resumed: {exc}"
    count = dispatch_state.resumes_run(records, rec["item"]) + 1
    new = dispatch_state.new_record(rec["item"], rec["kind"], rec["text"], rec["model"], rec["effort"], rec["safety"],
                                    rec["area"], rec["round"] + 1, rec.get("intent"), rec.get("report", False))
    dispatch_state.carry(new, rec)
    new.update({k: rec[k] for k in KEPT if rec.get(k)})
    new.update(pr=rec.get("pr"), head=rec.get("head"), lane=f"{cfg.lane_name}{dispatch_state.lane_number(records)}",
               retry="reuse", prev_worktree=rec["worktree"], resumes=count,
               note=f"resumed by the dispatcher after its runner died ({count} of {cfg.resume_max})")
    if rec.get("retry") in AUTO or rec.get("retry_spent"):
        new["retry_spent"] = True
    records.append(new)
    if not dispatch_run.launch(cfg, new, popen):
        return f"{rec['item']}: not resumed: {new['note']}"
    line = f"{rec['item']} resumes as {new['lane']} in {rec['worktree']} after its runner died ({count} of {cfg.resume_max})"
    if notify:
        notify(f"dispatch:{rec['item']}:{new['round']}:resumed", line)
    return line


def resume_all(cfg: Config, hub: Hub, records: List[dict], notify: dispatch_run.Notify, say: Say,
               popen: Callable = subprocess.Popen, run: Callable = subprocess.run, free: Callable = dispatch_job.free_gb,
               machine: Callable[[Config], Optional[str]] = dispatch_gate.machine_wait) -> Set[str]:
    """Resumes each lost job the pass takes while the start gate is open; returns the items it took, resumed or waiting on
    the gate, which the one-retry pass leaves alone. The caller holds the start lock."""
    taken: Set[str] = set()
    for rec in lost(records):
        if rec.get("pr") and dispatch_cap.reached(cfg, records, rec["item"]):
            taken.add(rec["item"])
            say(dispatch_cap.block(cfg, rec, notify, hub))
            continue
        why = refusal(cfg, hub, rec, records, run)
        if why:
            say(f"{rec['item']}: not resumed: {why}")
            continue
        taken.add(rec["item"])
        waits = dispatch_run.start_gate(cfg, records, free, machine)
        if waits:
            say(f"{rec['item']}: its resume waits: {waits}")
            continue
        say(resume_one(cfg, hub, rec, records, notify, popen))
    return taken


def install_line(project: str, python: str = sys.executable) -> str:
    """The schtasks command that runs `dispatch resume-lost` two minutes after each logon; printed, never run."""
    script = REPO / "scripts" / "run_tasks.py"
    return (f'schtasks /Create /TN "{TASK.format(project=project)}" /SC ONLOGON /DELAY {DELAY} /F /TR '
            f'"conhost.exe --headless \\"{python}\\" \\"{script}\\" dispatch resume-lost --project {project}"')


def command(cfg: Config, say: Say, install: bool = False, hub: Optional[Hub] = None,
            notify: Optional[dispatch_run.Notify] = None, popen: Callable = subprocess.Popen,
            run: Callable = subprocess.run, free: Callable = dispatch_job.free_gb,
            machine: Callable[[Config], Optional[str]] = dispatch_gate.machine_wait) -> int:
    """`dispatch resume-lost`: each running record with a dead runner made lost, then the resume pass, under the start lock;
    with install, the logon task's schtasks command printed and nothing run."""
    if install:
        say(install_line(cfg.project))
        return 0
    why = stop_writes.reason(project=cfg.project, repo=cfg.github) or dispatch_hold.fill_paused(cfg)
    if why:
        say(f"resume-lost starts nothing: {why}")
        return 0
    with dispatch_state.start_lock(cfg.state_dir):
        records = dispatch_state.read_all(cfg.state_dir)
        for rec in dispatch_state.reap_lost(cfg.state_dir, records):
            say(f"{rec['item']} lost: its runner died")
        hub = hub or Hub(cfg.github, acts=cfg.state_dir)
        dispatch_strand.sweep(cfg, records, hub, say, run)
        resume_all(cfg, hub, records, notify or notifier(cfg), say, popen, run,
                   free, machine)
    return 0
