"""The one automatic retry of a lost, failed or build-lock-stopped job, and the block after a second fault (ADR-0143)."""

import subprocess
from datetime import datetime
from pathlib import Path
from typing import Callable, List, Optional, Tuple

from tasks import dispatch_end, dispatch_gate, dispatch_job, dispatch_run, dispatch_state
from tasks.dispatch_config import Config
from tasks.dispatch_hub import Hub, HubError
from tasks.dispatch_job import JobError

Say = Callable[[str], None]
PAUSES = ("wall", "tokens")


def faulted(records: List[dict]) -> List[dict]:
    """The latest record of each item when it is lost, failed, blocked on a transient cause or stopped on a tool call pending too long."""
    latest: dict = {}
    for rec in records:
        if rec["item"] not in latest or rec["round"] > latest[rec["item"]]["round"]:
            latest[rec["item"]] = rec
    return [r for r in latest.values()
            if not r.get("config") and (r["state"] in ("lost", "failed") or (r["state"] == "stopped" and r.get("stop") == "tool")
            or (r["state"] == "blocked" and r.get("transient")))]


def paused(records: List[dict]) -> List[dict]:
    """The latest record of each item when it is a task that stopped at its wall or token budget with no pull request and its
    worktree still there, and no round of the item was continued by the dispatcher before: one automatic round is due."""
    latest: dict = {}
    for rec in records:
        if rec["item"] not in latest or rec["round"] > latest[rec["item"]]["round"]:
            latest[rec["item"]] = rec
    done = {r["item"] for r in records if r.get("continued")}
    return [r for r in latest.values()
            if r["kind"] == "task" and r.get("stop") in PAUSES and r["state"] in ("stopped", "unfinished") and not r.get("pr")
            and r["item"] not in done and r.get("worktree") and Path(r["worktree"]).is_dir()]


def retried(records: List[dict], rec: dict) -> bool:
    """Whether the faulted record is itself the one automatic retry; a person's resume is not."""
    return rec.get("retry") in ("fresh", "resume")


def _ahead(cfg: Config, rec: dict, run: Callable) -> bool:
    out = run(["git", "-C", str(cfg.repo), "rev-list", "--count", f"origin/{rec.get('base') or cfg.trunk}..{rec['branch']}"],
              capture_output=True, text=True, encoding="utf-8", check=False)
    return out.returncode == 0 and (out.stdout or "").strip().isdigit() and int(out.stdout) > 0


def how(cfg: Config, rec: dict, run: Callable) -> Tuple[str, str]:
    """(kind, mode) of the retry: a fix job through `brief --pr` when the branch has commits and a pull request, the task
    resumed on its branch when it has commits only, else a fresh start."""
    if not _ahead(cfg, rec, run):
        return "task", "fresh"
    return ("fix" if rec.get("pr") else "task"), "resume"


def block(cfg: Config, rec: dict, notify: dispatch_run.Notify) -> str:
    if rec.get("stop") == "tool":
        why = f"build lock held by {rec['holder']}" if rec.get("holder") else "a tool call pending too long, the build lock free"
    else:
        why = f"{rec['state']} again after one retry"
    rec.update(state="blocked", note=why)
    dispatch_state.write(cfg.state_dir, rec)
    dispatch_run.notice(cfg, rec, notify)
    dispatch_state.write(cfg.state_dir, rec)
    return f"{rec['item']} blocked: {why}"


def start(cfg: Config, hub: Hub, rec: dict, records: List[dict], notify: dispatch_run.Notify,
          popen: Callable = subprocess.Popen, run: Callable = subprocess.run) -> str:
    """One retry of a faulted job, or its block when it was retried before; a job paused at its wall or token budget is continued
    in its own worktree instead; what happened, said in a line."""
    if rec.get("stop") in PAUSES and rec["state"] in ("stopped", "unfinished"):
        return _continue(cfg, rec, records, notify, popen, run)
    if retried(records, rec):
        return block(cfg, rec, notify)
    kept = rec.get("worktree")
    kind, mode = how(cfg, rec, run)
    why = ""
    if kept and Path(kept).exists():
        dispatch_job.restore_mutants(kept)
        why = dispatch_job.holds_work(cfg, kept, run) or ("has unpushed commits" if kind == "fix" and unpushed(rec, run) else "")
    if why:
        dispatch_job.keep_worktree(cfg, Path(kept), run)
        rec.update(state="unfinished", note=f"{rec['state']} and the worktree {kept} {why}: finish it there")
        dispatch_state.write(cfg.state_dir, rec)
        dispatch_run.notice(cfg, rec, notify)
        dispatch_state.write(cfg.state_dir, rec)
        return f"{rec['item']} unfinished: no retry, its worktree {why}"
    if rec.get("pr"):
        try:
            dispatch_end.disarm_confirmed(hub, rec["pr"])
        except dispatch_end.NotUnarmed as exc:
            return f"no retry for {rec['item']}: {exc}"
    new = dispatch_state.new_record(rec["item"], kind, rec["text"], rec["model"], rec["effort"], rec["safety"],
                                    rec["area"], rec["round"] + 1, rec.get("intent"), rec.get("report", False))
    dispatch_state.carry(new, rec)
    new.update(pr=rec.get("pr"), head=rec.get("head"), lane=f"{cfg.lane_name}{dispatch_state.lane_number(records)}",
               retry=mode, prev_worktree=rec.get("worktree"), note=f"retry after {rec['state']}",
               avoid_call=rec.get("stop_call") if rec.get("stop") == "tool" else None)
    records.append(new)
    if not dispatch_run.launch(cfg, new, popen):
        return f"{rec['item']}: no retry: {new['note']}"
    return f"{rec['item']} retried as {new['lane']} ({kind}, {mode}) after {rec['state']}"


def _continue(cfg: Config, rec: dict, records: List[dict], notify: dispatch_run.Notify, popen: Callable, run: Callable) -> str:
    """The one automatic round of a task that stopped at its wall or token budget, in the worktree that holds its work; none
    for a job that left no commit and no uncommitted file. The caller holds the start lock and has passed the start gate."""
    if rec["state"] == "stopped" and not _ahead(cfg, rec, run):
        return f"{rec['item']}: not continued after its {rec['stop']} budget: its branch has no commit"
    new = dispatch_state.new_record(rec["item"], "task", rec["text"], rec["model"], rec["effort"], rec["safety"],
                                    rec["area"], rec["round"] + 1, rec.get("intent"), rec.get("report", False))
    dispatch_state.carry(new, rec)
    new.update(lane=f"{cfg.lane_name}{dispatch_state.lane_number(records)}", retry="reuse", prev_worktree=rec["worktree"],
               continued=rec["stop"], note=f"continued by the dispatcher after its {rec['stop']} budget")
    records.append(new)
    if not dispatch_run.launch(cfg, new, popen):
        return f"{rec['item']}: not continued: {new['note']}"
    notify(f"dispatch:{rec['item']}:{new['round']}:continued",
           f"{rec['item']} continues as {new['lane']} in its worktree after its {rec['stop']} budget: one automatic round, nothing to do")
    return f"{rec['item']} continued as {new['lane']} after its {rec['stop']} budget"


def unpushed(rec: dict, run: Callable = subprocess.run) -> bool:
    """Whether the job's worktree holds commits its branch has not pushed (all its commits when the branch is not on the remote)."""
    tree, branch = rec.get("worktree"), rec["branch"]
    if not tree or not Path(tree).is_dir():
        return False
    for base in (f"origin/{branch}", "origin/HEAD"):
        out = run(["git", "-C", str(tree), "rev-list", "--count", f"{base}..HEAD"],
                  capture_output=True, text=True, encoding="utf-8", check=False)
        if out.returncode == 0:
            return (out.stdout or "").strip().isdigit() and int(out.stdout) > 0
    return False


def reason(cfg: Config, rec: dict) -> str:
    """Why a job stopped: its record's note, else the last line of its runner log; empty when neither says."""
    note = " ".join(str(rec.get("note") or "").split())
    if note:
        return f"why: {note[:200]}"
    log = cfg.state_dir / "logs" / f"{rec['item']}-{rec['round']}.runner.log"
    try:
        lines = [x.strip() for x in log.read_text(encoding="utf-8", errors="replace").splitlines() if x.strip()]
    except OSError:
        return ""
    return f"log: {lines[-1][:200]}" if lines else ""


def restart_command(cfg: Config, rec: dict, run: Callable = subprocess.run) -> str:
    """The command that restarts a blocked or stopped job, or an empty string when none applies."""
    base = f"python -m tasks dispatch %s --project {cfg.project}"
    if rec["state"] == "stopped" and rec.get("worktree") and unpushed(rec, run):
        return base % f"resume {rec['item']}"
    if rec["state"] == "question":
        return base % f'answer {rec["item"]} --text "<answer>"'
    if rec["state"] in ("blocked", "stopped") and rec.get("pr"):
        return base % f"fix {rec['pr']}"
    return base % f"drop {rec['item']} --why <reason>" if rec["state"] in ("blocked", "stopped") else ""


def _resume_args(cfg: Config, item: str, records: List[dict], run: Callable) -> Tuple[dict, str, dict]:
    rec = dispatch_state.latest(records, item)
    if rec is None or rec["state"] not in ("unfinished", "stopped"):
        raise JobError(f"{item}: resume takes an unfinished or stopped job, not {rec['state'] if rec else 'none'}")
    kept = rec.get("worktree")
    if not kept or not Path(kept).is_dir():
        raise JobError(f"{item}: its worktree {kept} is gone: nothing to resume")
    if rec["state"] == "stopped" and not unpushed(rec, run):
        raise JobError(f"{item}: stopped with no unpushed commits in {kept}: nothing to resume")
    return rec, f"resume after {rec['state']}", {}


def _answer_args(item: str, text: str, records: List[dict]) -> Tuple[dict, str, dict]:
    rec = dispatch_state.latest(records, item)
    if rec is None or rec["state"] != "question":
        raise JobError(f"{item}: answer takes a job that asked a question, not {rec['state'] if rec else 'none'}")
    if not text.strip():
        raise JobError(f'answer needs --text "<answer>" to: {rec.get("question")}')
    kept = rec.get("worktree")
    if not kept or not Path(kept).is_dir():
        raise JobError(f"{item}: its worktree {kept} is gone: drop it and re-queue, the branch has the pushed work")
    fields = {"question": rec.get("question"), "answer": text.strip(), **({"by_lean": True} if rec.get("lean_taken") else {})}
    return rec, f"answer to: {rec.get('question')}", fields


def resume(cfg: Config, item: str, records: List[dict], popen: Callable = subprocess.Popen,
           run: Callable = subprocess.run) -> str:
    """A new round of an unfinished item, or of a stopped one with unpushed commits, in its own worktree; refused for any other state. At a closed start gate the resume is kept on the record and `fill` starts it first."""
    rec, note, fields = _resume_args(cfg, item, records, run)
    return _new_round(cfg, rec, popen, note, "resume", **fields)


def answer(cfg: Config, item: str, text: str, records: List[dict], popen: Callable = subprocess.Popen) -> str:
    """A new round of an item that ended on a question, in its own worktree with the person's answer in the brief. At a closed start gate the answer is kept on the record and `fill` starts it first."""
    rec, note, fields = _answer_args(item, text, records)
    return _new_round(cfg, rec, popen, note, "answer", **fields)


def _new_round(cfg: Config, rec: dict, popen: Callable, note: str, verb: str, **fields) -> str:
    """The next round of a task in the kept worktree, started under the start lock when the gate is open, else kept on the record."""
    with dispatch_state.start_lock(cfg.state_dir):
        disk = dispatch_state.read_all(cfg.state_dir)
        waits = dispatch_run.start_gate(cfg, disk)
        if waits:
            rec["queued"] = {"verb": verb, "text": fields.get("answer")}
            dispatch_state.write(cfg.state_dir, rec)
            return f"{rec['item']}: {verb} kept, it waits: {waits}; fill starts it before any new item"
        return _round(cfg, rec, popen, note, verb, disk, **fields)


def _round(cfg: Config, rec: dict, popen: Callable, note: str, verb: str, disk: List[dict], **fields) -> str:
    """The next round of a task in the kept worktree; the caller holds the start lock and has passed the start gate."""
    kept = rec["worktree"]
    new = dispatch_state.new_record(rec["item"], "task", rec["text"], rec["model"], rec["effort"], rec["safety"],
                                    rec["area"], rec["round"] + 1, rec.get("intent"), rec.get("report", False))
    dispatch_state.carry(new, rec)
    new.update(lane=f"{cfg.lane_name}{dispatch_state.lane_number(disk)}", retry="reuse", prev_worktree=kept,
               note=note, **fields)
    if not dispatch_run.launch(cfg, new, popen):
        raise JobError(f"{rec['item']}: {new['note']}")
    return f"{rec['item']} {verb}{'d' if verb.endswith('e') else 'ed'} as {new['lane']} in {kept}"


QUEUED_STATES = {"answer": ("question",), "resume": ("unfinished", "stopped")}


def queued(records: List[dict]) -> List[dict]:
    """The latest record of each item that holds an answer or a resume kept for the start gate."""
    return [r for r in dispatch_state.latest_per_item(records)
            if (r.get("queued") or {}).get("verb") and r["state"] in QUEUED_STATES.get(r["queued"]["verb"], ())]


def lean_due(cfg: Config, records: List[dict], now: Optional[datetime] = None) -> List[dict]:
    """The latest record of each non-safety item that asked a question with a lean no one answered within lean_after_min;
    none while the key is unset, and a safety item never."""
    if not cfg.lean_after_min:
        return []
    now = now or datetime.now().astimezone()
    out = []
    for rec in dispatch_state.latest_per_item(records):
        try:
            waited = (now - datetime.fromisoformat(str(rec.get("asked")))).total_seconds() / 60
        except ValueError:
            continue
        if (rec["state"] == "question" and not rec["safety"] and rec.get("lean") and not rec.get("queued")
                and not rec.get("lean_taken") and waited >= cfg.lean_after_min):
            out.append(rec)
    return out


def take_lean(cfg: Config, records: List[dict], notify: dispatch_run.Notify, say: Say) -> None:
    """Keeps the lean of each due question as its answer, for start_queued to start; the caller holds the start lock."""
    for rec in lean_due(cfg, records):
        rec.update(lean_taken=True, queued={"verb": "answer", "text": rec["lean"]})
        dispatch_state.write(cfg.state_dir, rec)
        line = f"{rec['item']} asked {rec['question']!r} and no one answered in {cfg.lean_after_min} min: it proceeds on its lean, {rec['lean']}"
        say(line)
        notify(f"dispatch:{rec['item']}:{rec['round']}:lean", line)


def start_queued(cfg: Config, records: List[dict], say: Say, popen: Callable, run: Callable,
                 free: Callable, machine: Callable) -> bool:
    """Starts each kept answer or resume while the start gate is open, before any new item; True when one still waits.
    The caller holds the start lock."""
    waiting = False
    for rec in queued(records):
        verb, text = rec["queued"]["verb"], rec["queued"].get("text")
        waits = dispatch_run.start_gate(cfg, records, free, machine)
        if waits:
            say(f"{rec['item']}: its {verb} waits: {waits}")
            waiting = True
            continue
        try:
            note, fields = (_answer_args(rec["item"], text or "", records)[1:] if verb == "answer"
                            else _resume_args(cfg, rec["item"], records, run)[1:])
            say(_round(cfg, rec, popen, note, verb, records, **fields))
        except (JobError, OSError) as exc:
            say(f"{rec['item']}: its {verb} is dropped: {exc}")
            rec.pop("queued", None)
            dispatch_state.write(cfg.state_dir, rec)
        records[:] = dispatch_state.read_all(cfg.state_dir)
    return waiting


def dispose(cfg: Config, rec: dict, state: str, notify, say: Say, run: Callable) -> None:
    """A job whose pull request is merged or closed: its worktree goes and its record settles."""
    try:
        dispatch_job.remove_worktree(cfg, rec, run)
    except dispatch_job.JobError as exc:
        say(f"{rec['item']}: worktree kept: {exc}")
    rec.update(state=state, ended=rec["ended"] or dispatch_state.stamp())
    rec.pop("undisposed", None)
    dispatch_state.write(cfg.state_dir, rec)
    if state == "merged" and notify:
        notify(f"dispatch:{rec['item']}:landed", f"{rec['item']} #{rec['pr']} merged: drop its line from the roadmap")


def _settled(cfg: Config, hub: Hub, rec: dict, notify: dispatch_run.Notify, say: Say, run: Callable) -> bool:
    try:
        state = hub.view(rec["pr"])["state"]
    except HubError:
        return False
    if state not in ("MERGED", "CLOSED"):
        return False
    dispose(cfg, rec, state.lower(), notify, say, run)
    say(f"{rec['item']}: #{rec['pr']} is {state.lower()}: no retry")
    return True


def retry_all(cfg: Config, hub: Optional[Hub], records: List[dict], notify: dispatch_run.Notify, say: Say,
              popen: Callable = subprocess.Popen, run: Callable = subprocess.run,
              free: Callable = dispatch_job.free_gb,
              machine: Callable[[Config], Optional[str]] = dispatch_gate.machine_wait) -> None:
    """Retries each faulted item once while a slot is free and the machine gate (the GPU) is open; a second fault is blocked and reported; a faulted job whose pull request is merged or closed is settled, not retried."""
    hub = hub or Hub(cfg.github)
    for rec in [*faulted(records), *paused(records)]:
        if rec.get("pr") and _settled(cfg, hub, rec, notify, say, run):
            continue
        starts = rec.get("stop") in PAUSES or not retried(records, rec)
        if starts and sum(1 for r in records if dispatch_state.live(r)) >= cfg.max_jobs:
            say(f"{rec['item']}: its retry waits for a free job slot")
            continue
        room = free()
        if starts and room is not None and room < cfg.min_free_gb:
            say(f"{rec['item']}: its retry waits for {cfg.min_free_gb:g} GB of free memory")
            continue
        held = machine(cfg) if starts else None
        if held:
            say(f"{rec['item']}: its retry waits: {held}")
            continue
        try:
            say(start(cfg, hub, rec, records, notify, popen, run))
        except (JobError, OSError) as exc:
            say(f"{rec['item']}: no retry: {exc}")
