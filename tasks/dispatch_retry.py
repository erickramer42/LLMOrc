"""The one automatic retry of a lost, failed or build-lock-stopped job, and the block after a second fault (ADR-0143)."""

import re
import subprocess
from datetime import datetime
from pathlib import Path
from typing import Callable, List, Optional, Tuple

from agent_tools import brief_pr
from tasks import (
    dispatch_batch,
    dispatch_batch_run,
    dispatch_cap,
    dispatch_cause,
    dispatch_done,
    dispatch_end,
    dispatch_gate,
    dispatch_job,
    dispatch_late,
    dispatch_readback,
    dispatch_resume,
    dispatch_run,
    dispatch_source,
    dispatch_state,
)
from tasks.dispatch_config import Config
from tasks.dispatch_hub import Hub, HubError
from tasks.dispatch_job import JobError
from tasks.dispatch_notify import UNSENT

Say = Callable[[str], None]
CAUSE_CHARS = 200
HELD_REPORT_MIN = 30
FRESH = "fresh"
PAUSES = ("wall", "tokens", FRESH)
ENDS = ("lost", "failed")
AFTER = {"lost": "its runner died", "failed": "its client failed", dispatch_job.KEPT_STOP: "its round ended with uncommitted work",
         FRESH: "its fresh-context handover"}
AGAIN = re.compile(r"^(\w+ again after one retry: )+")


def faulted(records: List[dict]) -> List[dict]:
    """The latest record of each item when it is lost, failed, blocked on a transient cause or stopped on a tool call pending too long."""
    latest: dict = {}
    for rec in records:
        if rec["item"] not in latest or rec["round"] > latest[rec["item"]]["round"]:
            latest[rec["item"]] = rec
    return [r for r in latest.values()
            if not r.get("config") and (r["state"] in ("lost", "failed") or (r["state"] == "stopped" and r.get("stop") == "tool")
            or (r["state"] == "blocked" and r.get("transient")))]


def pause(rec: dict) -> Optional[str]:
    """What the record's continued round would answer: a wall or token stop, a stop on the uncommitted work a round with a pull
    request left, or uncommitted work kept after a tool stop or after a lost or failed round; None for any other end."""
    if rec.get("trunk_moved"):
        return None
    if rec["state"] in ("stopped", "unfinished") and rec.get("stop") in PAUSES:
        return rec["stop"]
    if rec["state"] == "stopped" and rec.get("stop") == dispatch_job.KEPT_STOP:
        return dispatch_job.KEPT_STOP
    if rec["state"] != "unfinished":
        return None
    if rec.get("stop") == "tool":
        return "tool"
    return rec["fault"] if rec.get("fault") in ENDS and not rec.get("stop") else None


def continued(records: List[dict], item: str) -> bool:
    """Whether a round of the item was continued by the dispatcher before: an item gets one such round. A fresh-context round
    (a handover, bounded by dispatch.fresh_context's `max`) is not that one."""
    return any(r["item"] == item and r.get("continued") and r["continued"] != FRESH for r in records)


def _budget_fix(rec: dict) -> bool:
    """Whether the record is a job with a pull request, a fix round or the task that opened it, stopped at its wall or token
    budget or on uncommitted work; never a safety one, whose push would void its cold read, nor one whose head someone
    pushed on top of since, which that person carries on."""
    return bool(rec.get("pr")) and not rec["safety"] and not rec.get("adopted") and rec["state"] == "stopped"


def paused(records: List[dict]) -> List[dict]:
    """The latest record of each item when it is a task that stopped at its wall or token budget, or that kept uncommitted
    work after a tool stop or a lost or failed round, with no pull request, or a job with a pull request that stopped at
    its wall or token budget or on uncommitted work (never a safety one), its worktree still there, and no round of the
    item was continued by the dispatcher before: one automatic round is due."""
    latest: dict = {}
    for rec in records:
        if rec["item"] not in latest or rec["round"] > latest[rec["item"]]["round"]:
            latest[rec["item"]] = rec
    return [r for r in latest.values()
            if pause(r) and (_budget_fix(r) or (r["kind"] == "task" and not r.get("pr")))
            and not r.get("unstarted")
            and (r.get("stop") == FRESH or not continued(records, r["item"]))
            and r.get("worktree") and Path(r["worktree"]).is_dir()]


def retried(records: List[dict], rec: dict) -> bool:
    """Whether the faulted record is itself the one automatic retry, or a resumed round of it; a person's resume is not."""
    if rec.get("retry_spent"):
        return True
    return rec.get("retry") in ("fresh", "resume") and not rec.get("memory_restart")


def _ahead(cfg: Config, rec: dict, run: Callable) -> Optional[bool]:
    """Whether the branch has commits past its base; None when git cannot count them."""
    out = run(["git", "-C", str(cfg.repo), "rev-list", "--count", f"origin/{rec.get('base') or cfg.trunk}..{rec['branch']}"],
              capture_output=True, text=True, encoding="utf-8", check=False)
    if out.returncode != 0 or not (out.stdout or "").strip().isdigit():
        return None
    return int(out.stdout) > 0


def _no_branch(cfg: Config, rec: dict, run: Callable) -> bool:
    out = run(["git", "-C", str(cfg.repo), "rev-parse", "--verify", "--quiet", f"refs/heads/{rec['branch']}"],
              capture_output=True, text=True, encoding="utf-8", check=False)
    return out.returncode == 1


def how(cfg: Config, rec: dict, run: Callable) -> Tuple[str, str]:
    """(kind, mode) of the retry: a fix job through `brief --pr` when the branch has commits and a pull request, the task
    resumed on its branch when it has commits only, else a fresh start; JobError when git cannot count the commits of a
    branch that exists, since a fresh start would reset it."""
    ahead = _ahead(cfg, rec, run)
    if ahead is None and not _no_branch(cfg, rec, run):
        raise JobError(f"{rec['item']}: git could not count the commits of {rec['branch']} in {cfg.repo}, so a fresh start "
                       "could reset it: no retry; fix the repository, then run dispatch fill")
    if not ahead:
        return "task", "fresh"
    return ("fix" if rec.get("pr") else "task"), "resume"


def block(cfg: Config, rec: dict, notify: dispatch_run.Notify, records: List[dict] = ()) -> str:
    """The second fault of a retried job: blocked, with what the second round ended on kept in the note under one prefix, so a
    later fill that reads the block again does not add another. A block on the build lock is transient, for fill to retry
    once the lock is free (`lock_due`), unless the item had that retry before."""
    if rec.get("stop") == "tool":
        why = f"build lock held by {rec['holder']}" if rec.get("holder") else "a tool call pending too long, the build lock free"
        if rec.get("holder") and not any(r["item"] == rec["item"] and r.get("lock_retry") for r in records):
            rec["transient"] = LOCK_BLOCK
    else:
        note = " ".join(str(rec.get("note") or "").split())
        cause = note[:CAUSE_CHARS]
        why = AGAIN.sub(r"\1", note, count=1) if AGAIN.match(note) else (
            f"{rec['state']} again after one retry" + (f": {cause}" if cause else ""))
    rec.update(state="blocked", note=why)
    dispatch_state.write(cfg.state_dir, rec)
    dispatch_run.notice(cfg, rec, notify)
    dispatch_state.write(cfg.state_dir, rec)
    return f"{rec['item']} blocked: {why}"


def start(cfg: Config, hub: Hub, rec: dict, records: List[dict], notify: dispatch_run.Notify,
          popen: Callable = subprocess.Popen, run: Callable = subprocess.run) -> str:
    """One retry of a faulted job, or its block when it was retried before; a job paused at its wall or token budget, one with
    a pull request stopped on uncommitted work, or one whose lost, failed or tool-stopped round left uncommitted work, is
    continued once in its own worktree instead (never a safety job with a pull request, whose push would void its cold
    read); a lost or failed safety job with a pull request and a clean kept tree gets its one fix round there instead
    (`_safety_round`); a job with a pull request whose lineage is at its round cap is blocked instead of any of these;
    what happened, said in a line."""
    if rec.get("pr") and rec.get("stop") != FRESH and dispatch_cap.reached(cfg, records, rec["item"]):
        return dispatch_cap.block(cfg, rec, notify, hub)
    if dispatch_batch_run.push_only(rec):
        return _repush(cfg, rec, notify, run)
    if lock_due(rec):
        held = lock_holder(cfg)
        if held:
            return f"{rec['item']}: its retry waits: build lock held by {held}"
        return _continue(cfg, hub, rec, records, notify, popen, run, "tool", lock_retry=True, block_note=block_note(rec))
    if pause(rec):
        return _continue(cfg, hub, rec, records, notify, popen, run, pause(rec))
    kept = rec.get("worktree")
    held = ""
    if kept and Path(kept).exists():
        dispatch_job.restore_mutants(kept)
        held = dispatch_job.holds_work(cfg, kept, run)
    due = "tool" if rec.get("stop") == "tool" else rec["state"] if rec["state"] in ENDS else None
    if rec["safety"] and rec.get("pr"):
        due = None
        if rec["state"] in ENDS and kept and Path(kept).is_dir() and not held:
            return _safety_round(cfg, hub, rec, records, notify, popen, run)
    if due and held == dispatch_job.UNCOMMITTED and not continued(records, rec["item"]):
        return _continue(cfg, hub, rec, records, notify, popen, run, due)
    if retried(records, rec):
        return block(cfg, rec, notify, records)
    why = held
    kind, mode = ("task", "") if why else how(cfg, rec, run)
    if kept and Path(kept).exists() and not why:
        why = "has unpushed commits, or git could not say it has none" if kind == "fix" and unpushed(rec, run) else ""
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
    dispatch_cause.mark(new, dispatch_cause.RESEND)
    records.append(new)
    if not dispatch_run.launch(cfg, new, popen):
        return f"{rec['item']}: no retry: {new['note']}"
    return f"{rec['item']} retried as {new['lane']} ({kind}, {mode}) after {rec['state']}"


LOCK_BLOCK = "build_lock"


def _repush(cfg: Config, rec: dict, notify: dispatch_run.Notify, run: Callable) -> str:
    """The automatic retry of a batch member whose work is committed and whose only failure is its push to the batch
    branch: that push again, never a task round; when it still does not land the member is blocked for a person."""
    done = dispatch_batch_run.repush(cfg, rec, run, dispatch_run._pushed)
    if done:
        return done
    dispatch_state.write(cfg.state_dir, rec)
    dispatch_run.notice(cfg, rec, notify)
    dispatch_state.write(cfg.state_dir, rec)
    return f"{rec['item']} blocked: {rec['note']}"


def safety_round_spent(records: List[dict], rec: dict) -> bool:
    """Whether the item had its automatic safety fix round at the record's head already."""
    head = rec.get("head") or ""
    return any(r["item"] == rec["item"] and "safety_round" in r and (r["safety_round"] or "") == head for r in records)


def _safety_round(cfg: Config, hub: Hub, rec: dict, records: List[dict], notify: dispatch_run.Notify, popen: Callable,
                  run: Callable) -> str:
    """The one automatic fix round of a lost or failed safety job with a pull request, in its kept tree, which is clean: at
    most once per head, and never disarmed, armed or marked ready, since the arm is the owner's; a second fault, the round
    itself faulting or a head that had its round, is blocked."""
    if rec.get("safety_round") is not None or retried(records, rec) or safety_round_spent(records, rec):
        return block(cfg, rec, notify, records)
    return _continue(cfg, hub, rec, records, notify, popen, run, rec["state"], safety_round=rec.get("head") or "")


def lock_due(rec: dict) -> bool:
    """Whether the record is a block on the build lock that fill retries once the lock is free, in its kept worktree."""
    return (rec["state"] == "blocked" and rec.get("transient") == LOCK_BLOCK and bool(rec.get("worktree"))
            and Path(rec["worktree"]).is_dir())


def lock_holder(cfg: Config) -> Optional[str]:
    """Who holds the project's build lock now, or None when it is free or cannot be read."""
    return dispatch_run.build_holder(dispatch_gate.project_of(cfg))


def _continue(cfg: Config, hub: Hub, rec: dict, records: List[dict], notify: dispatch_run.Notify, popen: Callable,
              run: Callable, stop: str, **extra) -> str:
    """The item's one automatic round in the worktree that holds its work, after a wall or token stop (none for a job that left
    no commit and no uncommitted file), after a round with a pull request that ended with uncommitted work, or after a tool
    stop or a lost or failed round that left uncommitted work; a job with
    a pull request continues as a fix round on it, disarmed first unless it is a safety one, whose arm is the owner's, and
    what a paused round said is left goes to the new round. A fresh-context handover is neither held back for a branch with no
    commit (its `RESUME:` line and worktree carry the work) nor checked against the trunk (it was not out of budget; the same
    job goes on). The caller holds the start lock and has passed the start gate."""
    after = AFTER.get(stop, f"its {stop} budget")
    if rec["state"] == "stopped" and stop in PAUSES and stop != FRESH and not _ahead(cfg, rec, run):
        return f"{rec['item']}: not continued after {after}: its branch has no commit"
    moved = [] if rec.get("pr") or stop == FRESH else dispatch_done.trunk_changed(cfg, rec, run)
    unread = moved == [dispatch_done.UNREADABLE]
    merged = bool(moved) and not unread and stop == "tool" and dispatch_done.merge_trunk(cfg, rec, run)
    if moved and not merged:
        dispatch_job.keep_worktree(cfg, Path(rec["worktree"]), run)
        said = ("git could not say whether the trunk changed its files, so it counts as changed" if unread
                else f"the trunk changed its files ({', '.join(moved[:5])})")
        rec.update(state="unfinished", trunk_moved=moved[:5], note=f"{rec['state']} ({stop}); {said}: "
                   f"check the item still holds, then `dispatch resume {rec['item']} --project {cfg.project}` continues it in {rec['worktree']}")
        dispatch_run.notice(cfg, rec, notify)
        dispatch_state.write(cfg.state_dir, rec)
        return f"{rec['item']}: not continued after {after}: {said}"
    if rec.get("pr") and not rec["safety"]:
        try:
            dispatch_end.disarm_confirmed(hub, rec["pr"])
        except dispatch_end.NotUnarmed as exc:
            _unstarted(cfg, rec, stop, notify)
            return f"{rec['item']}: not continued: {exc}"
    new = dispatch_state.new_record(rec["item"], "fix" if rec.get("pr") else "task", rec["text"], rec["model"], rec["effort"],
                                    rec["safety"], rec["area"], rec["round"] + 1, rec.get("intent"), rec.get("report", False))
    dispatch_state.carry(new, rec)
    new.update(pr=rec.get("pr"), head=rec.get("head"), lane=f"{cfg.lane_name}{dispatch_state.lane_number(records)}",
               retry="reuse", prev_worktree=rec["worktree"], continued=stop,
               note=f"continued by the dispatcher after {after}" + ("; the trunk, merged clean into the tree first" if merged else ""),
               resume_note=rec.get("resume_note"), wip=rec.get("wip"),
               avoid_call=rec.get("stop_call") if stop == "tool" else None, **extra)
    dispatch_cause.mark(new, dispatch_cause.RESEND)
    records.append(new)
    if not dispatch_run.launch(cfg, new, popen):
        _unstarted(cfg, rec, stop, notify)
        return f"{rec['item']}: not continued: {new['note']}"
    if stop != FRESH:
        notify(f"dispatch:{rec['item']}:{new['round']}:continued",
               f"{rec['item']} continues as {new['lane']} in its worktree after {after}: one automatic round, nothing to do")
    return f"{rec['item']} continued as {new['lane']} after {after}"


def _unstarted(cfg: Config, rec: dict, stop: str, notify: dispatch_run.Notify) -> None:
    """A handover whose automatic round did not start: its report is sent after all (a started one sends nothing), and the
    record is stamped `unstarted`, so no later pass continues it (and sends again): a person resumes it."""
    if stop == FRESH:
        rec.pop("held_report", None)
        rec["unstarted"] = dispatch_state.stamp()
        dispatch_run.notice(cfg, rec, notify, whole=True)
        dispatch_state.write(cfg.state_dir, rec)


def release_held(cfg: Config, records: List[dict], notify: dispatch_run.Notify, say: Say) -> None:
    """The report of each latest handover that `dispatch_run.notice` held back for its automatic round (`held_report`) when that
    round did not come: the record no longer qualifies for `paused` (its worktree removed, its pull request adopted, the trunk
    moved), or it has waited HELD_REPORT_MIN minutes for the start gate. A round that started made the record not the latest."""
    waiting = {r["item"] for r in paused(records)}
    for rec in dispatch_state.latest_per_item(records):
        since = rec.get("held_report")
        if not since or rec["state"] != "stopped":
            continue
        if rec["item"] in waiting and (datetime.now().astimezone() - datetime.fromisoformat(since)).total_seconds() < HELD_REPORT_MIN * 60:
            continue
        rec.pop("held_report")
        dispatch_run.notice(cfg, rec, notify, whole=True)
        dispatch_state.write(cfg.state_dir, rec)
        say(f"{rec['item']}: its handover's automatic round did not start, so its report is sent")


def unpushed(rec: dict, run: Callable = subprocess.run) -> bool:
    """Whether the job's worktree holds commits its branch has not pushed (all its commits when the branch is not on the remote).
    When git cannot count them, or prints no count, the answer is True: an unreadable answer is unpushed work, never none."""
    tree, branch = rec.get("worktree"), rec["branch"]
    if not tree or not Path(tree).is_dir():
        return False
    for base in (f"origin/{branch}", "origin/HEAD"):
        out = run(["git", "-C", str(tree), "rev-list", "--count", f"{base}..HEAD"],
                  capture_output=True, text=True, encoding="utf-8", check=False)
        if out.returncode == 0:
            return not (out.stdout or "").strip().isdigit() or int(out.stdout) > 0
    return True


def cost_paused(rec: dict) -> bool:
    """Whether the record is a round told at 80 percent of max_cost_usd that ended on its `RESUME:` line: it stopped on cost with
    its work pushed, so `resume` is a person's way on from that line though no commit is unpushed."""
    return rec["state"] == "stopped" and rec.get("stop") == "cost" and bool(rec.get("paused")) and bool(rec.get("resume_note"))


def reason(cfg: Config, rec: dict) -> str:
    """Why a job stopped: its record's note, else the last line of its runner log; empty when neither says."""
    note = " ".join(str(rec.get("note") or "").split())
    if note:
        return f"why: {note[:CAUSE_CHARS]}"
    last = dispatch_state.runner_said(cfg.state_dir, rec)
    return f"log: {last}" if last else ""


def restart_command(cfg: Config, rec: dict, run: Callable = subprocess.run) -> str:
    """The command that restarts a blocked or stopped job, or an empty string when none applies."""
    base = f"python -m tasks dispatch %s --project {cfg.project}"
    if rec["state"] == "stopped" and rec.get("worktree") and (cost_paused(rec) and Path(rec["worktree"]).is_dir() or unpushed(rec, run)):
        return base % f"resume {rec['item']}"
    if rec["state"] == "unfinished" and rec.get("prepare_stale"):
        return base % f"resume {rec['item']}"
    if rec["state"] == "question":
        return base % f'answer {rec["item"]} --text "<answer>"'
    if rec["state"] in ("blocked", "stopped") and rec.get("pr"):
        return base % f"fix {rec['pr']}"
    if rec["state"] == "blocked" and rec.get("worktree") and Path(rec["worktree"]).is_dir():
        return base % f"resume {rec['item']}"
    return base % f"drop {rec['item']} --why <reason>" if rec["state"] in ("blocked", "stopped") else ""


RESUMABLE = ("unfinished", "stopped", "blocked", "waiting", "unverified")


def _reads(cfg: Config, rec: dict, hub: Optional[Hub]) -> None:
    """JobError unless the unverified job's pull request (the record's, else the branch's first) reads now: a job that ended
    because GitHub could not be read goes on only once it can."""
    hub = hub or Hub(cfg.github, acts=cfg.state_dir, host=cfg.github_host)
    try:
        numbers = [rec["pr"]] if rec.get("pr") else hub.for_branch(rec["branch"])
        if numbers:
            hub.view(numbers[0])
    except HubError as exc:
        raise JobError(f"{rec['item']}: unverified, and its pull request still cannot be read: {exc}") from None
    if not numbers:
        raise JobError(f"{rec['item']}: unverified, and no pull request for {rec['branch']} is open to read")


def _resume_args(cfg: Config, item: str, records: List[dict], run: Callable, hub: Optional[Hub] = None,
                 note: str = "") -> Tuple[dict, str, dict]:
    """(the record, the note, the new round's fields) of a resume; a blocked job's round gets the block's note for its brief,
    and a batch member whose batch branch on origin already stands at its head goes on from that head with no second push.
    An unverified job resumes once its pull request reads. A person's `note` (resume --note) goes in the round's brief."""
    rec = dispatch_state.latest(records, item)
    if rec is None or rec["state"] not in RESUMABLE:
        raise JobError(f"{item}: resume takes an unfinished, stopped, blocked or unverified job, not {rec['state'] if rec else 'none'}")
    if rec["state"] == "unverified":
        _reads(cfg, rec, hub)
    kept = rec.get("worktree")
    if not kept or not Path(kept).is_dir():
        raise JobError(f"{item}: its worktree {kept} is gone: nothing to resume")
    if rec["state"] == "stopped" and not cost_paused(rec) and not unpushed(rec, run):
        raise JobError(f"{item}: stopped with no unpushed commits in {kept}: nothing to resume")
    fields = {"wip": rec.get("wip")}
    if note:
        fields["owner_note"] = note
    if cost_paused(rec):
        fields["block_note"] = dispatch_job.LEFT.format(left=rec["resume_note"])
    if rec["state"] == "blocked":
        fields["block_note"] = block_note(rec)
        target = dispatch_batch.branch(rec["batch"]) if rec.get("batch") else ""
        if target and rec.get("head") and dispatch_readback.holds(Path(kept), target, rec["head"], run):
            fields.update(landed_head=rec["head"], body=rec.get("body"),
                          block_note=f"{fields['block_note']} {LANDED.format(head=rec['head'][:12])}")
    return rec, f"resume after {rec['state']}", fields


BLOCKED = ("The last round of this task was blocked: {note}. Its cause is taken as cleared: go on from the worktree's work, "
           "and finish what that round left.")
LANDED = ("The batch branch already holds this round's starting head {head}: push only commits on top of it, or none when "
          "the work is done.")


def block_note(rec: dict) -> str:
    """The line a resumed or retried round of a blocked record gets in its brief: the block's note."""
    return BLOCKED.format(note=" ".join(str(rec.get("note") or "no note").split()).rstrip("."))


def _answer_args(item: str, text: str, records: List[dict]) -> Tuple[dict, str, dict]:
    rec = dispatch_state.latest(records, item)
    if rec is None or rec["state"] != "question":
        raise JobError(f"{item}: answer takes a job that asked a question, not {rec['state'] if rec else 'none'}")
    if not text.strip():
        raise JobError(f'answer needs --text "<answer>" to: {rec.get("question")}')
    kept = rec.get("worktree")
    if not kept or not Path(kept).is_dir():
        raise JobError(f"{item}: its worktree {kept} is gone: drop it and re-queue, the branch has the pushed work")
    fields = {"question": rec.get("question"), "answer": text.strip()}
    return rec, f"answer to: {rec.get('question')}", fields


def resume(cfg: Config, item: str, records: List[dict], popen: Callable = subprocess.Popen,
           run: Callable = subprocess.run, hub: Optional[Hub] = None, note: str = "") -> str:
    """A new round of an unfinished item, of a stopped one with unpushed commits, of a blocked one (the block's note in its
    brief), or of an unverified one whose pull request reads now, in its own worktree, a person's `note` in its brief;
    refused for any other state. At a closed start gate the resume and its note are kept on the record and `fill` starts
    it first."""
    rec, note, fields = _resume_args(cfg, item, records, run, hub, note)
    return _new_round(cfg, rec, popen, note, "resume", **fields)


def answer(cfg: Config, item: str, text: str, records: List[dict], popen: Callable = subprocess.Popen) -> str:
    """A new round of an item that ended on a question, in its own worktree with the person's answer in the brief. At a closed start gate the answer is kept on the record and `fill` starts it first."""
    live = dispatch_state.latest(records, item)
    if live is not None and live["state"] == "running" and text.strip():
        if kept := dispatch_late.add(cfg, live, text):
            return kept
    rec, note, fields = _answer_args(item, text, records)
    return _new_round(cfg, rec, popen, note, "answer", **fields)


def _unmoved(rec: dict, disk: List[dict], verb: str) -> dict:
    """The record as read under the start lock; JobError when another start moved its round or state since the check."""
    fresh = dispatch_state.latest(disk, rec["item"])
    if fresh is None or (fresh["round"], fresh["state"]) != (rec["round"], rec["state"]):
        now = f"round {fresh['round']} {fresh['state']}" if fresh else "no record"
        raise JobError(f"{rec['item']}: {verb} refused: the job moved to {now} meanwhile, nothing started")
    return fresh


def _kept_note(rec: dict, verb: str, note: str) -> Tuple[str, bool]:
    """(the note of a resume, whether it joined one kept before): a note a resume kept at the start gate still holds comes
    first, the new one after it; JobError when the two pass the note limit together, so neither is dropped in silence."""
    kept = str((rec.get("queued") or {}).get("note") or "") if verb == "resume" else ""
    if not kept or note in ("", kept):
        return kept or note, False
    both = f"{kept}\n\n{note}"
    if len(both) > brief_pr.NOTE_LIMIT:
        raise JobError(f"{rec['item']}: resume refused: its note and the one kept with the resume before are {len(both)} "
                       f"characters together, over the limit of {brief_pr.NOTE_LIMIT}: resume with one note that holds both")
    return both, True


def _new_round(cfg: Config, rec: dict, popen: Callable, note: str, verb: str, **fields) -> str:
    """The next round of a task in the kept worktree, started under the start lock when the gate is open, else kept on the
    record; a resume's note joins the note of a resume kept before it."""
    with dispatch_state.start_lock(cfg.state_dir):
        disk = dispatch_state.read_all(cfg.state_dir)
        rec = _unmoved(rec, disk, verb)
        owner, joined = _kept_note(rec, verb, fields.pop("owner_note", ""))
        if owner:
            fields["owner_note"] = owner
        waits = dispatch_run.start_gate(cfg, disk, job=rec)
        if waits:
            rec["queued"] = {"verb": verb, "text": fields.get("answer"), **({"note": owner} if owner else {})}
            dispatch_state.write(cfg.state_dir, rec)
            also = "; its note joins the note kept before" if joined else ""
            return f"{rec['item']}: {verb} kept, it waits: {waits}; fill starts it before any new item{also}"
        return _round(cfg, rec, popen, note, verb, disk, **fields)


def _round(cfg: Config, rec: dict, popen: Callable, note: str, verb: str, disk: List[dict], **fields) -> str:
    """The next round of a task in the kept worktree, or its block when the job has a pull request and its lineage is at its
    round cap; the caller holds the start lock and has passed the start gate."""
    if rec.get("pr") and dispatch_cap.reached(cfg, disk, rec["item"]):
        return dispatch_cap.block(cfg, rec)
    kept = rec["worktree"]
    new = dispatch_state.new_record(rec["item"], "task", rec["text"], rec["model"], rec["effort"], rec["safety"],
                                    rec["area"], rec["round"] + 1, rec.get("intent"), rec.get("report", False))
    dispatch_state.carry(new, rec)
    new.update(lane=f"{cfg.lane_name}{dispatch_state.lane_number(disk)}", retry="reuse", prev_worktree=kept,
               note=note, **fields)
    if not dispatch_run.launch(cfg, new, popen):
        raise JobError(f"{rec['item']}: {new['note']}")
    return f"{rec['item']} {verb}{'d' if verb.endswith('e') else 'ed'} as {new['lane']} in {kept}"


QUEUED_STATES = {"answer": ("question",), "resume": RESUMABLE}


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
        rec.update(lean_taken=True, queued={"verb": "answer", "text": rec["lean"], "by_lean": True})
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
        waits = dispatch_run.start_gate(cfg, records, free, machine, job=rec)
        if waits:
            say(f"{rec['item']}: its {verb} waits: {waits}")
            waiting = True
            continue
        try:
            note, fields = (_answer_args(rec["item"], text or "", records)[1:] if verb == "answer"
                            else _resume_args(cfg, rec["item"], records, run, note=rec["queued"].get("note") or "")[1:])
            if rec["queued"].get("by_lean"):
                fields["by_lean"] = True
            say(_round(cfg, rec, popen, note, verb, records, **fields))
        except (JobError, OSError) as exc:
            say(f"{rec['item']}: its {verb} is dropped: {exc}")
            rec.pop("queued", None)
            dispatch_state.write(cfg.state_dir, rec)
        records[:] = dispatch_state.read_all(cfg.state_dir)
    return waiting


def _in_use(rec: dict, records: List[dict]) -> bool:
    """Whether another record running now has this record's worktree, as a fix round reuses it."""
    tree = rec.get("worktree")
    return bool(tree) and any(r is not rec and r["state"] == "running" and r.get("worktree") == tree for r in records)


def dispose(cfg: Config, rec: dict, state: str, notify, say: Say, run: Callable, records: List[dict] = ()) -> None:
    """A job whose pull request is merged or closed: its worktree goes, unless a running round uses it, and its record
    settles; a merged record swept with no notify, or whose landed line was not sent, keeps `undisposed`, so the next notifying
    sweep sends the landed line again."""
    if _in_use(rec, records):
        say(f"{rec['item']}: worktree kept: a running round uses {rec['worktree']}")
    else:
        try:
            dispatch_job.remove_worktree(cfg, rec, run)
        except dispatch_job.JobError as exc:
            say(f"{rec['item']}: worktree kept: {exc}")
    rec.update(state=state, ended=rec["ended"] or dispatch_state.stamp())
    owed = rec.pop("undisposed", None) and rec.get("settled")
    said = owed or dispatch_source.settle(cfg, rec, state, run=run)
    sent = None
    if state == "merged" and notify:
        sent = notify(f"dispatch:{rec['item']}:landed", f"{rec['item']} #{rec['pr']} merged: {said or 'drop its line from the roadmap'}")
    if state == "merged" and (not notify or str(sent or "").startswith(UNSENT)):
        rec["undisposed"] = True
    dispatch_state.write(cfg.state_dir, rec)
    if said:
        say(f"{rec['item']}: {said}")


def _settled(cfg: Config, hub: Hub, rec: dict, notify: dispatch_run.Notify, say: Say, run: Callable, records: List[dict]) -> bool:
    try:
        state = hub.view(rec["pr"])["state"]
    except HubError:
        return False
    if state not in ("MERGED", "CLOSED"):
        return False
    dispose(cfg, rec, state.lower(), notify, say, run, records)
    say(f"{rec['item']}: #{rec['pr']} is {state.lower()}: no retry")
    return True


def settle_pull(cfg: Config, hub: Hub, records: List[dict], number: int, notify: dispatch_run.Notify, say: Say,
                run: Callable = subprocess.run) -> bool:
    """The one faulted or paused job whose pull request is `number`, settled when that pull request is merged or closed and
    nothing else done (no retry, no start, no push): what an event's recovery still does under the fill hold; whether it settled."""
    for rec in [*faulted(records), *paused(records)]:
        if rec.get("pr") == number and _settled(cfg, hub, rec, notify, say, run, records):
            return True
    return False


def retry_all(cfg: Config, hub: Optional[Hub], records: List[dict], notify: dispatch_run.Notify, say: Say,
              popen: Callable = subprocess.Popen, run: Callable = subprocess.run,
              free: Callable = dispatch_job.free_gb,
              machine: Callable[[Config], Optional[str]] = dispatch_gate.machine_wait) -> None:
    """Retries each faulted item once while the start gate (dispatch_run.start_gate) is open: a slot free, memory readable and
    at min_free_gb, the machine gate (the GPU) open; a push-only retry and a block run with no gate. A second fault is blocked and reported; a faulted job whose pull request is merged or closed is settled, not retried."""
    hub = hub or Hub(cfg.github, acts=cfg.state_dir, host=cfg.github_host)
    release_held(cfg, records, notify, say)
    taken = _push_retries(cfg, records, notify, say, run)
    resumed = taken | dispatch_resume.resume_all(cfg, hub, [r for r in records if r["item"] not in taken], notify, say, popen,
                                                 run, free, machine)
    for rec in [*faulted(records), *paused(records)]:
        if rec["item"] in resumed:
            continue
        if rec["state"] in ENDS and dispatch_end.find_pull(cfg, hub, rec):
            say(f"{rec['item']}: its branch has pull request #{rec['pr']}, taken as the job's")
        if rec.get("pr") and _settled(cfg, hub, rec, notify, say, run, records):
            continue
        starts = not dispatch_batch_run.push_only(rec) and (bool(pause(rec)) or not retried(records, rec) or lock_due(rec))
        held = dispatch_run.start_gate(cfg, records, free, machine, job=rec) if starts else None
        if held:
            say(f"{rec['item']}: {_waits_line(cfg, held)}")
            continue
        try:
            say(start(cfg, hub, rec, records, notify, popen, run))
        except (JobError, OSError) as exc:
            say(f"{rec['item']}: no retry: {exc}")
    for rec, why in dispatch_late.stale(records):
        say(dispatch_late.drop(cfg, rec, why, notify))
    for rec in fix_due(records):
        try:
            say(dispatch_run.start_due(cfg, hub, rec, records, notify, popen))
        except (JobError, OSError) as exc:
            say(f"{rec['item']}: its kept fix round did not start: {exc}")


def _waits_line(cfg: Config, held: str) -> str:
    """The retry pass's line for the cause dispatch_run.start_gate named: a full job slot, free memory under min_free_gb, and
    any other cause (free memory unreadable, the stop-writes switch, the machine gate) with its own text."""
    if "job slots are in use" in held:
        return "its retry waits for a free job slot"
    if "is under min_free_gb" in held:
        return f"its retry waits for {cfg.min_free_gb:g} GB of free memory"
    return f"its retry waits: {held}"


def _push_retries(cfg: Config, records: List[dict], notify: dispatch_run.Notify, say: Say, run: Callable) -> set:
    """The items whose automatic retry round ran after a push-only block and ended with nothing past the blocked head: each
    finished as that push alone, one short try when precheck has no long run to make (dispatch_batch_run.recheck, under
    the start lock), and when the push still does not land, the retry round is blocked for a person with the reason and the
    `dispatch recheck` line and stamped `repushed`, so no later pass pushes it again; the items taken, which no later pass
    starts."""
    taken = set()
    for rec in dispatch_batch_run.push_retried(records):
        line = dispatch_batch_run.recheck(cfg, rec, run, dispatch_run._pushed, records)
        say(line)
        if rec["state"] == "dropped":
            taken.add(rec["item"])
        elif dispatch_batch_run.STILL in line:
            rec.update(state="blocked", transient=None, repushed=dispatch_state.stamp(),
                       note=f"{line}; no round started: {dispatch_batch_run.by_hand_line(rec['item'])}")
            dispatch_state.write(cfg.state_dir, rec)
            dispatch_run.notice(cfg, rec, notify)
            dispatch_state.write(cfg.state_dir, rec)
            taken.add(rec["item"])
    return taken


def fix_due(records: List[dict]) -> List[dict]:
    """The latest record of each item whose fix round the start gate refused, while its pull request is still the job's."""
    return [r for r in dispatch_state.latest_per_item(records)
            if r.get("fix_due") and r.get("pr") and r["state"] not in ("running", "merged", "closed", "dropped")]
