"""The runner of one job, the event handler for a job pull request, and the start of a fix job."""

import os
import subprocess
import sys
import time
from pathlib import Path
from typing import Callable, List, Optional

from tasks import dispatch_budget, dispatch_end, dispatch_env, dispatch_job, dispatch_state, hidden_console
from tasks.dispatch_config import Config, DispatchError
from tasks.dispatch_hub import Hub, HubError
from tasks.dispatch_job import JobError
from tasks.projects import Project

REPO_ROOT = Path(__file__).resolve().parent.parent
EFFORTS = ("low", "medium", "high", "xhigh", "max")
REPORTED = ("merge-ready", "blocked", "stopped", "unfinished")
Notify = Callable[[str, str], str]


def spawn(cfg: Config, rec: dict, popen: Callable = subprocess.Popen) -> int:
    """The runner for the job as a detached process; its pid."""
    flags = hidden_console.flags(new_group=True)
    log = cfg.state_dir / "logs" / f"{rec['item']}-{rec['round']}.runner.log"
    log.parent.mkdir(parents=True, exist_ok=True)
    with log.open("ab") as out:
        proc = popen([sys.executable, "-m", "tasks", "dispatch", "job", rec["item"], "--project", cfg.project],
                     cwd=str(REPO_ROOT), stdin=subprocess.DEVNULL, stdout=out, stderr=subprocess.STDOUT,
                     creationflags=flags, close_fds=True)
    return proc.pid


def _pushed(tree: Path, run: Callable) -> Optional[str]:
    out = run(["git", "-C", str(tree), "rev-parse", "HEAD"], capture_output=True, text=True, check=False)
    return (out.stdout or "").strip() or None if out.returncode == 0 else None


def _finish(cfg: Config, hub: Hub, rec: dict, pushed: Optional[str]) -> dict:
    """The record's change at the client's exit: a task ends at a draft pull request, a fix at the pull request as the project leaves it."""
    if rec["kind"] == "task":
        found = dispatch_end.end_check(hub, rec)
        if found.get("head") and pushed and found["head"] != pushed:
            return {"state": "blocked", "pr": found["pr"], "note": f"moved: the branch head {found['head'][:7]} "
                                                                  f"is not the job's last push {pushed[:7]}"}
        return found
    try:
        pull = hub.view(rec["pr"])
    except HubError as exc:
        return {"state": "unverified", "note": f"GitHub could not be read: {exc}"}
    rec["head"] = pushed or rec["head"]
    return dispatch_end.settle(cfg, hub, rec, pull, []) if not pull["draft"] else {"state": "draft", "note": None}


def _stopped(hub: Hub, rec: dict, trip: dispatch_budget.Trip) -> dict:
    """A budget trip: stopped by kind, the pull request and head kept when the branch has one."""
    found = dispatch_end.end_check(hub, rec) if rec["kind"] == "task" else {}
    out = {"state": "stopped", "stop": trip.kind, "note": trip.text}
    out.update({k: found[k] for k in ("pr", "head") if found.get(k)})
    return out


def notice(cfg: Config, rec: dict, notify: Notify) -> None:
    key = f"dispatch:{rec['item']}:{rec['round']}:{rec['state']}"
    if rec["state"] in REPORTED:
        text = dispatch_end.report(rec, cfg)
    elif rec["state"] == "draft":
        text = f"{rec['item']} #{rec['pr']} draft"
    elif rec["state"] == "ready" and cfg.arm == dispatch_end.HOLD:
        text = f"{rec['item']} #{rec['pr']} ready, check it"
    else:
        return
    notify(key, text)
    rec["reported"] = dispatch_state.stamp()


def run_job(cfg: Config, proj: Project, rec: dict, hub: Hub, notify: Notify, run: Callable = subprocess.run,
            popen: Callable = subprocess.Popen, contain: Callable = lambda proc: None,
            fill: Callable[[], object] = lambda: None) -> dict:
    """One job from worktree to the end check; the record is written at each step and the next item is filled last."""
    started = time.monotonic()
    tree = None
    rec.update(runner_pid=os.getpid(), state="running")
    dispatch_state.write(cfg.state_dir, rec)
    log = cfg.state_dir / "logs" / f"{rec['item']}-{rec['round']}.stream.log"
    try:
        files = dispatch_env.build(cfg, rec, run)
        tree = dispatch_job.make_worktree(cfg, rec, run)
        rec.update(worktree=str(tree), log=str(log))
        dispatch_state.write(cfg.state_dir, rec)
        text = dispatch_job.prompt(dispatch_job.footer(proj, cfg, rec, rec["lane"], tree,
                                                       rec["pr"] if rec["kind"] == "fix" else None))
        client = dispatch_job.run_client(cfg, rec, rec["lane"], tree, text, log, files, popen, contain=contain,
                                         on_start=lambda pid: rec.update(client_pid=pid))
        tokens, cache, cost, done = dispatch_job.usage(log)
        changes = {"tokens": max(tokens, client.tokens), "cache_read_tokens": max(cache, client.cache_read), "cost": cost}
        if not done and client.cost_est is not None:
            changes.update(cost=round(client.cost_est, 4), cost_est=True)
        if client.stop:
            changes.update(_stopped(hub, rec, client.stop))
        elif client.code != 0 and not done:
            changes.update(state="failed", note=f"the client exited {client.code} with no result")
        else:
            changes.update(_finish(cfg, hub, rec, _pushed(tree, run)))
        if tree and not (changes.get("pr") or rec.get("pr")) and dispatch_job.dirty(tree, run):
            was = f"{changes['state']} ({changes['stop']})" if changes.get("stop") else changes["state"]
            dispatch_job.keep_worktree(cfg, tree, run)
            changes.update(state="unfinished", note=f"{was} with uncommitted work in {tree}: finish it there")
        if tree and rec.get("retry") == "reuse" and (changes.get("pr") or rec.get("pr")):
            dispatch_job.release_worktree(cfg, tree, run)
    except (JobError, dispatch_env.EnvError, OSError) as exc:
        changes = {"state": "blocked", "note": f"the job could not run: {exc}"}
    changes["ended"] = dispatch_state.stamp()
    changes["wall_min"] = (time.monotonic() - started) / 60
    dispatch_end.update(cfg.state_dir, rec, changes)
    notice(cfg, rec, notify)
    dispatch_state.write(cfg.state_dir, rec)
    fill()
    return rec


def _raised(effort: str, rnd: int) -> str:
    """The second fix round's effort, one level higher."""
    index = EFFORTS.index(effort) if effort in EFFORTS else len(EFFORTS) - 1
    return EFFORTS[min(index + (rnd >= 2), len(EFFORTS) - 1)]


def recheck(cfg: Config, hub: Hub, rec: dict, records: List[dict], others: list, notify: Notify, popen: Callable) -> str:
    """One more end check of an unverified job at an event for its pull request; at fix_rounds it stays unverified and is told once."""
    if (rec.get("rechecks") or 0) >= cfg.fix_rounds:
        if not rec.get("recheck_told"):
            rec["recheck_told"] = True
            dispatch_state.write(cfg.state_dir, rec)
            notify(f"dispatch:{rec['item']}:{rec['round']}:unverified-spent",
                   f"{rec['item']} stays unverified after {cfg.fix_rounds} end rechecks: read the job log and decide")
            return f"{rec['item']} unverified after {cfg.fix_rounds} rechecks: reported"
        return f"{rec['item']} unverified after {cfg.fix_rounds} rechecks"
    rec["rechecks"] = (rec.get("rechecks") or 0) + 1
    changes = dispatch_end.end_check(hub, rec) if rec["kind"] == "task" else dispatch_end.handle(cfg, hub, rec, others)
    if changes.get("trouble"):
        rec["state"] = "held"
        dispatch_state.write(cfg.state_dir, rec)
        return start_fix(cfg, hub, rec, records, str(changes["trouble"]), notify, popen)
    changes.pop("trouble", None)
    before = rec["state"]
    dispatch_end.update(cfg.state_dir, rec, changes or {"note": rec.get("note")})
    if rec["state"] != before:
        notice(cfg, rec, notify)
        dispatch_state.write(cfg.state_dir, rec)
    return f"{rec['item']}: {rec['state']} after end recheck {rec['rechecks']}"


def _scope(hub: Hub, cfg: Config, rec: dict, fixes: List[dict], extra: dict) -> dict:
    """The record fields of a person's extra round, or DispatchError when it is not due or names no held item."""
    past = len(fixes) >= cfg.fix_rounds
    if past and any(f.get("extra_round") for f in fixes):
        raise DispatchError(f"#{rec['pr']} has had its extra round: read the job log and decide")
    held = dispatch_end.held_items(cfg, hub.view(rec["pr"]))
    for name in extra["only"]:
        if not any(f" {name}:" in f" {line}" for line in held):
            raise DispatchError(f"{name} is not a review item holding at the head: "
                                + ("; ".join(held) or "none hold"))
    return {"extra_round": past, "only": list(extra["only"]), "owner_note": extra["note"]}


def start_fix(cfg: Config, hub: Hub, rec: dict, records: List[dict], problem: str, notify: Notify,
              popen: Callable = subprocess.Popen, extra: Optional[dict] = None) -> str:
    """One fix job for a job pull request that is red, held or in conflict: what happened, said in a line.
    extra (only, note) is a person's one round past fix_rounds, scoped to the held items it names."""
    fixes = [r for r in records if r["item"] == rec["item"] and r["kind"] == "fix" and not r.get("retry")]
    if rec["safety"]:
        return f"#{rec['pr']} is a safety pull request: reported, never auto-fixed"
    scope = _scope(hub, cfg, rec, fixes, extra) if extra else {}
    if len(fixes) >= cfg.fix_rounds and not scope:
        rec.update(state="blocked", stop="fix_rounds", note=f"{problem} after {cfg.fix_rounds} fix rounds")
        dispatch_state.write(cfg.state_dir, rec)
        notice(cfg, rec, notify)
        return f"#{rec['pr']} blocked: {problem} after {cfg.fix_rounds} fix rounds"
    try:
        dispatch_end.disarm_confirmed(hub, rec["pr"])
    except dispatch_end.NotUnarmed as exc:
        return f"no fix job for #{rec['pr']}: {exc}"
    rnd = len(fixes) + 1
    new = dispatch_state.new_record(rec["item"], "fix", rec["text"], rec["model"], _raised(rec["effort"], rnd),
                                    False, rec["area"], rec["round"] + 1)
    new.update(pr=rec["pr"], head=rec["head"], lane=rec["lane"], note=problem, prev_worktree=rec.get("worktree"), **scope)
    dispatch_state.write(cfg.state_dir, new)
    new["runner_pid"] = spawn(cfg, new, popen)
    dispatch_state.write(cfg.state_dir, new)
    return f"fix job {rnd} for #{rec['pr']} started{' as the extra round' if scope.get('extra_round') else ''}: {problem}"
