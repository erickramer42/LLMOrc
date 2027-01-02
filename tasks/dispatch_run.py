"""The runner of one job, the event handler for a job pull request, and the start of a fix job."""

import json
import os
import subprocess
import sys
import time
from pathlib import Path
from typing import Callable, List, Optional

from agent_tools import build_lock, lane_config, lane_status
from tasks import (
    context_warn,
    dispatch_batch_areas,
    dispatch_batch_run,
    dispatch_budget,
    dispatch_cap,
    dispatch_cause,
    dispatch_ci_note,
    dispatch_clone_aids,
    dispatch_clone_inputs,
    dispatch_clone_precheck,
    dispatch_denials,
    dispatch_deny,
    dispatch_detach,
    dispatch_docs,
    dispatch_done,
    dispatch_end,
    dispatch_env,
    dispatch_fix_arm,
    dispatch_fix_left,
    dispatch_gate,
    dispatch_hc,
    dispatch_hold,
    dispatch_iso,
    dispatch_job,
    dispatch_job_lookup,
    dispatch_late,
    dispatch_leave,
    dispatch_list_check,
    dispatch_merge,
    dispatch_multi_read,
    dispatch_one_list,
    dispatch_pause,
    dispatch_plan_check,
    dispatch_prepare,
    dispatch_preread,
    dispatch_push_read,
    dispatch_quick,
    dispatch_round_push,
    dispatch_round_scope,
    dispatch_runtime,
    dispatch_saver,
    dispatch_scrub,
    dispatch_source,
    dispatch_state,
    dispatch_strand,
    dispatch_unfinished,
    dispatch_unpushed,
    dispatch_usage,
    dispatch_web,
    dispatch_wip,
    hidden_console,
    routes,
    scratch_run,
    stop_writes,
)
from tasks.board import records_dir
from tasks.dispatch_config import Config, DispatchError
from tasks.dispatch_hub import Hub, HubError
from tasks.dispatch_job import JobError
from tasks.dispatch_notify import UNSENT
from tasks.projects import Project

REPO_ROOT = Path(__file__).resolve().parent.parent
EFFORTS = ("low", "medium", "high", "xhigh", "max")
REPORTED = ("merge-ready", "blocked", "stopped", "unfinished", "question", "done")
MERGEABLE = ("conflict", "red")
KEEPS = ("draft", "ready", "held", "armed", "merge-ready")
Notify = Callable[[str, str], str]
NO_CLIENT = dispatch_job.Client(0, None, 0)
UNRUN = (dispatch_job.Transient, OSError, dispatch_prepare.Stale, JobError, dispatch_env.EnvError, dispatch_iso.IsoError, dispatch_scrub.SecretLeft)


def detach(cfg: Config, args: List[str], log: Path, popen: Callable = subprocess.Popen, root: Optional[Path] = None) -> int:
    """`python -m tasks dispatch <args>` as a detached process that writes to the log, run from root (this checkout by
    default); its pid. From another root it is told this process's projects file and records folder, which root has none of.
    A real start goes through a middle process that exits at once, so the process is outside the caller's tree."""
    log.parent.mkdir(parents=True, exist_ok=True)
    env = dispatch_env.process_env(cfg)
    if root is not None:
        env.setdefault("LLMORCH_PROJECTS_FILE", str(cfg.projects_file))
        env.setdefault("LLMORCH_RECORDS_DIR", str(records_dir()))
    argv = [sys.executable, "-m", "tasks", "dispatch", *args, "--project", cfg.project]
    if popen is subprocess.Popen:
        return dispatch_detach.start(argv, log, str(root or REPO_ROOT), env, hidden_console.flags(new_group=True, breakaway=True),
                                     hidden_console.flags(new_group=True))
    with log.open("ab") as out:
        def start(flags: int):
            return popen(argv, cwd=str(root or REPO_ROOT), stdin=subprocess.DEVNULL, stdout=out, stderr=subprocess.STDOUT,
                         creationflags=flags, close_fds=True, env=env, **dispatch_detach.session_keywords())
        try:
            proc = start(hidden_console.flags(new_group=True, breakaway=True))
        except PermissionError:
            proc = start(hidden_console.flags(new_group=True))
    return proc.pid


def pin_runtime(cfg: Config, rec: dict, popen: Callable = subprocess.Popen, pin: Optional[Callable[[Config], Path]] = None) -> Optional[Path]:
    """The job's runner snapshot pinned and kept in the record's `runtime` (in memory; the caller writes it), or None. A fake
    popen starts no process, so nothing is pinned for it unless the caller passes pin."""
    pin = pin or (dispatch_runtime.pin if popen is subprocess.Popen else None)
    root = pin(cfg) if pin else None
    if root is not None:
        rec["runtime"] = str(root)
    return root


def spawn(cfg: Config, rec: dict, popen: Callable = subprocess.Popen, pin: Optional[Callable[[Config], Path]] = None,
          root: Optional[Path] = None) -> int:
    """The runner for the job as a detached process from its pinned snapshot; its pid. A caller that has written the record
    after pinning passes the snapshot as root; without one the snapshot is pinned here, into the in-memory record only."""
    root = root or pin_runtime(cfg, rec, popen, pin)
    return detach(cfg, ["job", rec["item"]], cfg.state_dir / "logs" / f"{rec['item']}-{rec['round']}.runner.log", popen, root)


def launch(cfg: Config, rec: dict, popen: Callable = subprocess.Popen) -> bool:
    """The snapshot pinned and the record written as running, with the snapshot's path, before the runner is spawned from it
    (a runner that reads its record at start finds the path); a pin or spawn that fails ends the record
    blocked, and False; so does a fix round of a lineage at its round cap, whatever path built it. Called under the start
    lock, which every snapshot's make and prune runs under."""
    if rec["kind"] == "fix" and not rec.get("cap_extra") and rec.get("continued") != "fresh" and not rec.get("ci_round") and dispatch_cap.reached(cfg, dispatch_state.read_all(cfg.state_dir), rec["item"]):
        rec.update(state="blocked", stop=dispatch_state.ROUND_CAP, note=f"{dispatch_cap.reason(cfg)}: {dispatch_cap.hand(cfg, rec)}",
                   ended=dispatch_state.stamp(), client_started=False)
        dispatch_state.write(cfg.state_dir, rec)
        return False
    try:
        root = pin_runtime(cfg, rec, popen)
        dispatch_state.write(cfg.state_dir, rec)
        rec["runner_pid"] = spawn(cfg, rec, popen, root=root)
        rec["runner_start"] = lane_status.start_time(rec["runner_pid"])
    except OSError as exc:
        rec.update(state="blocked", note=f"the runner could not start: {exc}", ended=dispatch_state.stamp(), client_started=False,
                   **({"transient": True} if isinstance(exc, dispatch_runtime.PinError) else {}))
        dispatch_state.write(cfg.state_dir, rec)
        return False
    _write_pid(cfg, rec)
    if rec.get("runtime"):
        dispatch_runtime.prune(cfg, dispatch_state.read_all(cfg.state_dir), keep=[Path(rec["runtime"])])
    return True


def _write_pid(cfg: Config, rec: dict, alive: Optional[Callable[[dict], bool]] = None) -> None:
    """Launch's write of the spawned pid, under the claim lock as claim's check and write are: launch wrote the record with
    no runner pid, so a pid on disk now under a live runner is a claim made since (the spawned runner's own, or a hand-typed
    `dispatch job`'s), and the record is left as that runner wrote it, so the spawned runner meets the claim and refuses
    unless it is that runner. Only the copy in memory takes the claimed pid."""
    with dispatch_state.claim_lock(cfg.state_dir):
        now = dispatch_state.on_disk(cfg.state_dir, rec) or {}
        if now.get("state") == "running" and now.get("runner_pid") and (alive or dispatch_state.runner_alive)(now):
            rec.update(runner_pid=now["runner_pid"], runner_start=now.get("runner_start"))
            return
        dispatch_state.write(cfg.state_dir, rec)


def start_gate(cfg: Config, records: List[dict], free: Optional[Callable[[], Optional[float]]] = None,
               machine: Callable[[Config], Optional[str]] = dispatch_gate.machine_wait, job: Optional[dict] = None) -> Optional[str]:
    """Why a start waits (the stop-writes switch, no free job slot, memory under min_free_gb or unreadable under it, the GPU
    loaded or unreadable), or None. `job` is the record whose next round starts: a report job's takes no job slot, so it
    waits for none."""
    why = stop_writes.reason(project=cfg.project, repo=cfg.github)
    if why:
        return why
    if (job is None or dispatch_state.takes_slot(job)) and dispatch_state.slots_taken(records, dispatch_state.live) >= cfg.max_jobs:
        return f"all {cfg.max_jobs} job slots are in use"
    if cfg.min_free_gb:
        try:
            room = (free or dispatch_job.free_gb)()
        except (OSError, ValueError, AttributeError):
            room = None
        if not isinstance(room, (int, float)) or room != room:
            return (f"free memory cannot be read, so min_free_gb {cfg.min_free_gb:g} holds the start: fix the memory read "
                    "or set dispatch.min_free_gb to 0")
    if cfg.min_free_gb and room < cfg.min_free_gb:
        return f"free memory {room:.1f} GB is under min_free_gb {cfg.min_free_gb:g}"
    held = dispatch_usage.hold(cfg)
    if held and not (held.urgent_ok and (job or {}).get("urgent")):
        return held.why
    return machine(cfg)


def _pushed(tree: Path, branch: str, run: Callable) -> Optional[str]:
    """The branch head as the remote has it after a fetch: the sha the job last pushed."""
    run(["git", "-C", str(tree), "fetch", "--quiet", "origin", branch], capture_output=True, text=True, check=False)
    out = run(["git", "-C", str(tree), "rev-parse", f"origin/{branch}"], capture_output=True, text=True, check=False)
    return (out.stdout or "").strip() or None if out.returncode == 0 else None


def _finish(cfg: Config, hub: Hub, rec: dict, pushed: Optional[str], run: Callable = subprocess.run,
            denials: Optional[int] = None, notify: Optional[Notify] = None) -> dict:
    """The record's change at the client's exit: a task ends at a draft pull request (a batch member at the batch branch, with
    no pull request of its own), or done with its worktree let go when an answered round changed nothing (denials, the
    round's denied tools, unknown when None, which is never done), a fix at the pull request as the project leaves it, after
    dispatch_fix_left.at_end when it settled at its start head. Under dispatch.end_at_push the record keeps the pushed head
    in `ci_head` (a task's draft, a red one), and a fix round whose checks still run there waits on CI (dispatch_end.ci_wait)."""
    if rec["kind"] == "task" and rec.get("batch"):
        return dispatch_batch_run.finish(cfg, rec, pushed, run, _pushed)
    tree = Path(rec.get("worktree") or ".")
    empty = rec["kind"] == "task" and rec.get("answer") and rec.get("worktree") and rec.get("log") and dispatch_end.empty_answer(
        cfg, hub, rec, denials, pushed, tree, Path(rec["log"]), run)
    if empty:
        return {"state": "done", "note": _cleared(cfg, rec, tree, empty, run)}
    if rec["kind"] == "task":
        blocked = dispatch_end.open_safety(cfg, hub, rec, run) if rec["safety"] and pushed else None
        if blocked:
            return {**blocked, "head": pushed}
        found = dispatch_end.end_check(hub, rec)
        if found.get("head") and pushed and found["head"] != pushed:
            return {"state": "blocked", "pr": found["pr"], "head": pushed,
                    "note": f"moved: the branch head {found['head'][:7]} is not the job's last push {pushed[:7]}"}
        wrong_base = dispatch_end.base_check(cfg, hub, rec, found)
        if wrong_base:
            return {**wrong_base, "head": pushed or wrong_base.get("head")}
        if found["state"] == "unverified" and pushed:
            found["head"] = pushed
        if cfg.end_at_push and pushed and found["state"] == "draft" and found.get("head") == pushed:
            found.update(ci_head=pushed, note=found.get("note") or f"{dispatch_end.WAITING_CI} {pushed[:7]}")
        return dispatch_docs.refuse(cfg, rec, found, Path(rec["worktree"] or "."), run) or found
    before, rec["head"] = rec["head"], pushed or rec["head"]
    merged = {"merge_main": True} if pushed and pushed != before and rec.get("worktree") and dispatch_merge.trunk_only(cfg, Path(rec["worktree"]), before, run) else {}
    look = bool(rec.get("worktree")) and not rec.get("report") and dispatch_job.dirty(tree, run)
    left = dispatch_fix_left.at_end(cfg, hub, rec, pushed in (None, before) and not look, notify)
    waiting = None if rec.get("report") else dispatch_end.ci_wait(cfg, hub, rec, pushed)
    if waiting:
        return {**waiting, **left, **merged}
    open_others = dispatch_end.others(hub, dispatch_state.read_all(cfg.state_dir), rec)
    out = {"note": None, **left, **merged, **(dispatch_end.handle(cfg, hub, rec, open_others, look=look) or {"state": "draft"})}
    if cfg.end_at_push and pushed and (out.get("trouble") == "red" or out.get("note") == dispatch_end.RED_RUNNING):
        out["ci_head"] = pushed
    return out


def _reported(cfg: Config, rec: dict, tree: Path, log: Path, run: Callable) -> dict:
    """A report job's end: its final message kept whole in the state folder and the worktree removed; blocked when it said nothing or pushed its branch."""
    message = dispatch_job.final(cfg, log)
    if not message:
        return {"state": "blocked", "note": "the report job ended with no final message"}
    pushed = _pushed(tree, rec["branch"], run)
    if pushed:
        return {"state": "blocked", "head": pushed, "note": "a report job pushed its branch: nothing was reported"}
    path = cfg.state_dir / "reports" / f"{rec['item']}-{rec['round']}.txt"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("\n".join(message) + "\n", encoding="utf-8")
    note = f"report in {path}"
    try:
        dispatch_job.remove_worktree(cfg, rec, run)
    except JobError as exc:
        note += f" (worktree kept: {exc})"
    return {"state": "reported", "note": note, "report_file": str(path)}


def report_text(rec: dict, cfg: Config) -> str:
    """The report job's message for the coordinator, at most report_lines lines: its own lines, then a pointer to the whole file when they are cut."""
    try:
        message = Path(rec["report_file"]).read_text(encoding="utf-8").splitlines()
    except (KeyError, OSError):
        return f"{rec['item']} reported: {rec['note']}"
    lines = [f"{rec['item']} report:", *message]
    if len(lines) > cfg.report_lines:
        lines = [*lines[:cfg.report_lines - 1], f"(cut: {rec['report_file']})"]
    return "\n".join(lines)


def _question(line: str, pushed: Optional[str], tree: Path) -> dict:
    """A job that ended on a question: the line as the note, the pushed head kept, no pull request and no arming."""
    return {"state": "question", "question": line, "lean": dispatch_job.lean_of(line), "asked": dispatch_state.stamp(), "head": pushed,
            "note": line if pushed else f"{line} (nothing was pushed: the work is in {tree})"}


def _cleared(cfg: Config, rec: dict, tree: Path, note: str, run: Callable) -> str:
    """The note of a done job after its clean worktree is let go: unlocked first, and the reason said when git keeps it."""
    dispatch_job.release_worktree(cfg, tree, run)
    try:
        dispatch_job.remove_worktree(cfg, rec, run)
    except JobError as exc:
        return f"{note} (worktree kept: {exc})"
    return note


RELAY_NOTE = (
    "You run with no GitHub login and no remote, and git here carries the owner's name and email: commit as usual in this clone. "
    "The rules above that name git push, pr-create, ci-wait or the host's scripts are replaced by requests the runner outside "
    "answers; each prints its answer and exits 0 when it did the work. `llmorc-job ask \"$LLMORC_CLONE\" push` pushes your branch. "
    "Write the pull request body to .dispatch-body.md, then `llmorc-job ask \"$LLMORC_CLONE\" text \"<type(scope): verb ...>\"` pushes "
    "and opens the pull request as a draft or updates its text. `llmorc-job ask \"$LLMORC_CLONE\" wait` pushes and waits for CI on "
    "your head (exit 1 when it is red, with what failed); give that call the shell tool's longest timeout (86400000 ms), so one "
    "wait covers the whole CI run and is not cut off and asked again. A refusal names the rule it hit (the push guard, the text checks, the "
    "owner's name on every commit): fix that and ask again. Your commits on the branch are pushed when you end either way.")


def job_notes(cfg: Config, rec: dict, tree: Path) -> str:
    """The brief's closing notes: how to wait on CI and where scripts go (a pull request text is the job's own only when it
    opens the pull request); in a sandbox, the requests it makes of the runner (none for a report job, which pushes nothing)
    and where its clone holds its item's inputs (dispatch_clone_inputs). An armed dispatch.job_lookup task round ends in the
    files and symbols its item names at the tree's HEAD, its record gaining the pack's counts (ADR-0220). An armed multi_read
    job's line names the command where it runs: the runner's checkout, or under run_in its clone's copy run by python3. An
    armed dispatch.plan_check round 0 closes with the plan it writes before any code and the command that checks it (ADR-0241)."""
    if cfg.run_in:
        found = dispatch_multi_read.note(rec, dispatch_clone_aids.tools(cfg, tree), "python3") if rec.get(dispatch_multi_read.FIELD) else ""
        relay = "" if rec.get("report") else f"{RELAY_NOTE}\n\n{dispatch_clone_precheck.note(cfg, tree)}"
        return "\n\n".join(x for x in (relay, dispatch_clone_inputs.note(cfg, rec, tree), found, dispatch_job_lookup.note(rec, tree)) if x)
    opens = not (rec["safety"] or rec.get("batch") or rec["kind"] == "fix")
    scratch = "" if rec.get("report") else scratch_run.note(tree, opens, gated=dispatch_deny.pr_text_gated(cfg))
    found, looked = dispatch_multi_read.note(rec, dispatch_env.REPO_ROOT.as_posix()), dispatch_job_lookup.note(rec, tree)
    return "\n\n".join(x for x in (dispatch_ci_note.ci_note(cfg, rec), scratch, found, looked, dispatch_plan_check.note(cfg, rec)) if x)


def _context_warn(proj: Optional[Project], log: Path) -> Optional[str]:
    """The long-context line for a job whose stream ran past the project's highest turn threshold reached, also appended to the job's log as a system event; None when it did not or the project turns it off."""
    marks = getattr(getattr(proj, "coordination", None), "context_warn", None)
    marks = marks if isinstance(marks, tuple) else context_warn.DEFAULT_TURNS
    turns, cache = context_warn.turns_of(log)
    due = context_warn.crossed(turns, marks)
    if due is None:
        return None
    text = context_warn.line(turns, cache, due)
    try:
        with log.open("a", encoding="utf-8") as out:
            out.write(json.dumps({"type": "system", "subtype": "context_warn", "text": text}) + "\n")
    except OSError:
        pass
    return text


def build_holder(proj: Optional[Project]) -> Optional[str]:
    """The tree holding the build lock now and for how long, or None (also when the project has no verify folder)."""
    try:
        root = lane_status.verify_dir(proj) if proj else None
        return build_lock.live_holder(root, time.time()) or None if root else None
    except lane_config.LaneConfigError:
        return None


def _stopped(hub: Hub, rec: dict, trip: dispatch_budget.Trip, proj: Optional[Project] = None) -> dict:
    """A budget trip: stopped by kind, the pull request and head kept when the branch has one; a tool trip names the build-lock holder."""
    found = dispatch_end.end_check(hub, rec) if rec["kind"] == "task" else {}
    out = {"state": "stopped", "stop": trip.kind, "note": trip.text}
    if trip.kind == dispatch_budget.PERSON:
        out.update(stopped_by=dispatch_budget.SWITCH_BY, stopped_why=trip.text[len(dispatch_budget.SWITCH_NOTE):], fault=None)
    if trip.kind == "tool":
        out["holder"] = build_holder(proj)
        out["stop_call"] = trip.call
    out.update({k: found[k] for k in ("pr", "head") if found.get(k)})
    return out


def notice(cfg: Config, rec: dict, notify: Notify, whole: bool = False) -> None:
    """The line a record's state sends report_to. A handover the dispatcher continues by itself sends none (the round that
    starts is the news, and that sends none either); `whole` sends its report anyway, for the one that did not start. A report
    held back is stamped `held_report`, for the retry pass to send when the round does not come (`dispatch_retry.release_held`)."""
    key = f"dispatch:{rec['item']}:{rec['round']}:{rec['state']}"
    if not whole and dispatch_pause.continues(rec):
        rec.setdefault("held_report", dispatch_state.stamp())
        return
    if rec["state"] in REPORTED:
        text = dispatch_end.report(rec, cfg)
    elif rec["state"] == "reported":
        text = report_text(rec, cfg)
    elif rec["state"] == "draft":
        text = f"{rec['item']} #{rec['pr']} draft"
    elif rec["state"] == "ready" and (held := dispatch_hold.arm_held(cfg)):
        text = f"{rec['item']} #{rec['pr']} ready, " + ("check it" if held == dispatch_hold.DEFAULT["arm"] else f"not armed: arming {held}")
    else:
        return
    said = notify(key, text)
    rec["reported"] = dispatch_state.stamp()
    if str(said or "").startswith(UNSENT):
        rec["unsent"] = rec["state"]
        return
    rec.pop("unsent", None)
    if rec["state"] == "question":
        rec["told"] = rec["reported"]


def tell_asked(cfg: Config, records: List[dict], notify: Notify) -> None:
    """Each item's latest question that report_to was not yet told, and each latest line whose send failed (`unsent`), told
    now with the job, its text and the answer command; a send that fails is tried again on the next pass, and one that went
    through is never sent again. A record whose file changed state since it was read (a drop) is left as the file has it."""
    for rec in dispatch_state.latest_per_item(records):
        asked = rec["state"] == "question" and not rec.get("told") and not rec.get("queued")
        if asked or rec.get("unsent") == rec["state"]:
            now = dispatch_state.on_disk(cfg.state_dir, rec)
            if now is not None and now.get("state") != rec["state"]:
                continue
            notice(cfg, rec, notify, whole=bool(rec.get("unsent")))
            dispatch_state.write(cfg.state_dir, rec)


def tell_unreadable(cfg: Config, records: List[dict], notify: Notify) -> None:
    """Tells report_to once per unreadable occurrence of a record file (read as `unreadable`, holding a slot and its item): the
    path, why it cannot be read (the record's own note) and what to do. The line's key names the path and the file's mtime, so
    the notifier sends it once, a file fixed and later unreadable again is told again, and a send that failed is tried again
    on the next fill; the file is never written. The records are read outside the start lock, so each such file is read again
    (dispatch_state.read_file) and told only when it is still there and still does not read as a job record: a healthy record
    caught while its runner replaced it, or one removed since, is left out."""
    for rec in records:
        if rec["state"] != "unreadable" or not rec.get("unreadable"):
            continue
        path = Path(rec["unreadable"])
        again = dispatch_state.read_file(path)
        try:
            stamp = path.stat().st_mtime_ns
        except OSError:
            continue
        if again["state"] == "unreadable" and again.get("unreadable"):
            notify(f"dispatch:unreadable:{path}:{stamp}",
                   f"{cfg.project}: job record {path} cannot be read, so it holds a job slot and its item {again['item']} until a "
                   f"person acts: {again['note']} (dispatch status lists it; the dispatcher never changes it).")


def _gone(hub: Hub, rec: dict) -> Optional[dict]:
    """The settled change when the job's pull request is already merged or closed, else None."""
    if not rec.get("pr"):
        return None
    try:
        state = hub.view(rec["pr"])["state"]
    except HubError:
        return None
    return {"state": state.lower(), "note": None, "stop": None, "holder": None} if state in ("MERGED", "CLOSED") else None


def _unfinished_note(changes: dict, tree: Path, then: str = "finish it there") -> str:
    """The note of a job that ended with uncommitted work: the state it ended in with its own note, or its stop, kept ahead of where the work is."""
    why = " ".join(str(changes.get("note") or "").split()) or changes.get("stop")
    was = f"{changes['state']} ({why})" if why else changes["state"]
    return f"{was} with uncommitted work in {tree}: {then}"


def _kept(cfg: Config, hub: Hub, rec: dict, changes: dict, tree: Path, run: Callable) -> dict:
    """The change for what a round left in its worktree: uncommitted work with no pull request is `unfinished`; with a pull
    request a round that ended at one of KEEPS is stopped on that work, its pull request disarmed first when it was armed
    (a safety job's is never disarmed or continued, a person sees it), so the next fill continues a non-safety one there
    once; the worktree is locked either way. A question keeps
    its worktree locked, and a reused or taken worktree left clean is unlocked; a job the stop-writes switch stopped keeps
    its worktree locked, clean or not. A round its client's outage ended (a waiting task, or a fix round held with its round
    kept in `fix_due`) keeps its worktree locked and its state, dirty or not: it is never stopped on its work, so nothing is
    disarmed and no continued round is opened (ADR-0201). A round whose hook-on push of its own commit failed
    (`round_push_failed`, dispatch_round_push), whatever its end, keeps its worktree locked and gets no rescue push: the
    rescue's --no-verify would put the commit the hook refused on origin's branch; so does a round that took an earlier
    round's refused commit origin still lacks (dispatch_strand.held_back). The untracked `.dispatch-*` files a job left
    at the worktree's root, its commit message file, are removed first, none of them work (dispatch_unpushed.clear); before
    that, a task that ended stopped or blocked with its branch on origin at the worktree's own head and no pull request
    gets its draft opened from its body file, saying the job did not finish (dispatch_unfinished.open_draft)."""
    if changes.get("wait"):
        dispatch_job.keep_worktree(cfg, tree, run)
        return {}
    out: dict = {}
    drafted = dispatch_unfinished.open_draft(cfg, hub, {**rec, **changes}, tree, changes.get("note"), run)
    changes.update(drafted)
    dispatch_unpushed.clear(tree, run)
    wip = dispatch_wip.save(cfg, rec, changes, tree, run)
    changes.update(wip)
    pr, mine = changes.get("pr") or rec.get("pr"), not rec.get("report")
    if mine and not pr and dispatch_job.dirty(tree, run):
        out = {"state": "unfinished", "note": _unfinished_note(changes, tree)}
    elif mine and pr and changes.get("state") in KEEPS and dispatch_job.dirty(tree, run):
        out = {"state": "stopped", "stop": dispatch_job.KEPT_STOP,
               "note": _unfinished_note(changes, tree, "kept there for one continued round or a fix round")}
        if not rec["safety"]:
            try:
                dispatch_end.disarm_confirmed(hub, pr)
            except dispatch_end.NotUnarmed as exc:
                out["note"] += f"; {exc}"
    if out and not wip and dispatch_unpushed.changed(tree, run):
        wip = dispatch_wip.save(cfg, rec, {**changes, **out}, tree, run)
        changes.update(wip)
    if changes.get("round_push_failed") or dispatch_strand.held_back(rec, tree, run):
        dispatch_job.keep_worktree(cfg, tree, run)
    elif mine and out.get("state", changes["state"]) in dispatch_strand.STRAND:
        wip = {**wip, **dispatch_strand.push(cfg, hub, rec, tree, run)}
    if out:
        dispatch_job.keep_worktree(cfg, tree, run)
    if out.get("state", changes["state"]) == "question":
        dispatch_job.keep_worktree(cfg, tree, run)
    elif (rec.get("retry") == "reuse" or rec.get("kept_work")) and not dispatch_job.dirty(tree, run):
        dispatch_job.release_worktree(cfg, tree, run)
    if changes.get("stopped_by") == dispatch_budget.SWITCH_BY:
        dispatch_job.keep_worktree(cfg, tree, run)
    return {**drafted, **wip, **out}


def switch_of(cfg: Config) -> Callable[[], Optional[str]]:
    """The job's read of its project's stop-writes switch: the reason while it is on, else None (ADR-0103)."""
    return lambda: stop_writes.reason(project=cfg.project, repo=cfg.github)


def _left(cfg: Config, hub: Hub, rec: dict, iso, client, tree: Path, run: Callable) -> Optional[dict]:
    """Under run_in, the end of a job whose clone holds work origin's branch lacks (dispatch_iso.left): blocked naming the
    clone, in place of every end that reads the host tree (no change, a report, a draft, _kept), since that tree stays at the
    job's start; its pull request kept and disarmed as _kept disarms over work left in a host tree, and the host tree locked.
    A switch's stop keeps its stop fields, so `stop-writes off` names it. None with no run_in or nothing left in the clone."""
    note = iso.left(_pushed(tree, rec["branch"], run)) if iso else None
    if not note:
        return None
    found = dispatch_end.end_check(hub, rec) if rec["kind"] == "task" else {}
    out = {"state": "blocked", "note": f"{client.stop.text}; {note}" if client.stop else note,
           **{k: found[k] for k in ("pr", "head") if found.get(k)}}
    if client.stop and client.stop.kind == dispatch_budget.PERSON:
        out.update(stop=client.stop.kind, stopped_by=dispatch_budget.SWITCH_BY,
                   stopped_why=client.stop.text[len(dispatch_budget.SWITCH_NOTE):])
    pr = out.get("pr") or rec.get("pr")
    if pr and not rec["safety"]:
        try:
            dispatch_end.disarm_confirmed(hub, pr)
        except dispatch_end.NotUnarmed as exc:
            out["note"] += f"; {exc}"
    dispatch_job.keep_worktree(cfg, tree, run)
    return out


def _close(cfg: Config, rec: dict, changes: dict, started: float, notify: Notify, fill: Callable[[], object],
           hub: Optional[Hub] = None, popen: Callable = subprocess.Popen) -> dict:
    changes["ended"] = dispatch_state.stamp()
    changes["wall_min"] = (time.monotonic() - started) / 60
    changes["client_started"] = bool(rec.get("client_pid")) and not changes.get("wait")
    dispatch_state.keep_marks(cfg.state_dir, rec)
    dispatch_end.update(cfg.state_dir, rec, changes)
    if rec["state"] in dispatch_source.NO_PULL and not rec.get("pr"):
        dispatch_source.settle(cfg, rec, rec["state"])
    notice(cfg, rec, notify)
    dispatch_state.write(cfg.state_dir, rec)
    if hub is not None:
        late_round(cfg, hub, rec, notify, popen)
    green_after(cfg, rec, notify)
    fill()
    return rec


def green_after(cfg: Config, rec: dict, notify: Notify, board=None, github: Optional[Callable] = None) -> List[str]:
    """The green CI lines the low notify level kept while this job worked on its pull request's head, sent now that it ended
    when the head needs a hand check (ci_green.after_end); nothing for a job with no pull request."""
    if not rec.get("pr"):
        return []
    from tasks import ci_green, pr_github
    from tasks.board import Board
    try:
        return ci_green.after_end(board or Board(), cfg.project, github or (lambda: pr_github.GitHub(cfg.github, user=True, host=cfg.github_host)),
                                  rec["pr"], notify)
    except (OSError, ValueError) as exc:
        return [f"green line after the job: {exc}"]


def late_round(cfg: Config, hub: Hub, rec: dict, notify: Notify, popen: Callable) -> str:
    """The notes a person left on a running job (dispatch_late) that ended with its pull request open start the next fix round,
    as `dispatch fix --note` would under the same round_cap (the arm waits, start_fix disarms it); a safety job's go to
    report_to, and a job with no pull request carries them in its resume or retry brief. Empty when nothing was waiting."""
    notes = rec.get("late_notes") or []
    if not notes or not rec.get("pr") or rec["state"] not in KEEPS:
        return ""
    key = f"dispatch:{rec['item']}:{rec['round']}:late-notes"
    if rec["safety"]:
        notify(key, f"{rec['item']} #{rec['pr']} ended with notes left on it: " + "; ".join(notes))
        return "told"
    try:
        said = start_fix(cfg, hub, rec, dispatch_state.read_all(cfg.state_dir), "held: an extra round on the note, no item holds",
                         notify, popen, {"only": [], "note": ""})
    except (DispatchError, HubError, JobError, OSError) as exc:
        said = f"no fix job for #{rec['pr']}: {exc}"
    if not said.startswith("fix job"):
        notify(key, f"{rec['item']} #{rec['pr']} ended with notes left on it and no round started: {said}")
    return said


class RunnerTaken(DispatchError):
    """A `dispatch job` start for a record whose round another live runner already runs."""


def claim(cfg: Config, rec: dict, alive: Optional[Callable[[dict], bool]] = None) -> None:
    """The record written as running under this process, the check and the write one step under the claim lock
    (dispatch_state.claim_lock, which waits on no start lock); RunnerTaken, with the record and the logs unchanged, when the
    record on disk is running under another live runner (alive). The normal start passes: launch writes the record with no
    runner pid and then, under the same lock, the pid spawn gave unless a live runner claimed the record first (_write_pid).
    That pid names this process, or a launcher parent of it when sys.executable re-executes Python (a venv `python.exe`
    shim), which is why os.getppid() is exempt too. A dead runner's record passes too."""
    me = os.getpid()
    with dispatch_state.claim_lock(cfg.state_dir):
        now = dispatch_state.on_disk(cfg.state_dir, rec) or {}
        pid = now.get("runner_pid")
        if now.get("state") == "running" and pid and pid not in (me, os.getppid()) and (alive or dispatch_state.runner_alive)(now):
            raise RunnerTaken(f"{rec['item']} round {rec['round']} is already running under runner pid {pid}: `dispatch job` "
                              f"runs the round and is started by `fill`; view a job with `dispatch status --project {cfg.project}`")
        rec.update(runner_pid=me, runner_start=lane_status.start_time(me), state="running")
        dispatch_state.write(cfg.state_dir, rec)


def _memory_gate(cfg: Config) -> None:
    """Transient when min_free_gb is set and free memory cannot be read, or free memory is under it."""
    free = dispatch_job.free_gb()
    if cfg.min_free_gb and (not isinstance(free, (int, float)) or free != free):
        raise dispatch_job.Transient(f"memory: free memory cannot be read, so min_free_gb {cfg.min_free_gb:g} holds the start")
    if free is not None and free < cfg.min_free_gb:
        raise dispatch_job.Transient(f"memory: {free:.1f} GB free is under min_free_gb {cfg.min_free_gb:g}")


def run_job(cfg: Config, proj: Project, rec: dict, hub: Hub, notify: Notify, run: Callable = subprocess.run,
            popen: Callable = subprocess.Popen, contain: Callable = lambda proc: None,
            fill: Callable[[], object] = lambda: None) -> dict:
    """One job from worktree to the end check; the record is claimed first (claim: RunnerTaken while another live runner
    runs the round), written at each step, and the next item is filled last. A lost round's pass end (`pass_end`, which
    dispatch_resume.end_one set when it started this runner) starts no client: its end is read from the lost round's stream
    log in its worktree (_end_round). The round's stream log, named on the record and made empty at the claim (a pass
    end's is the lost round's, kept as it is), is kept fresh from the claim to the close (dispatch_job.Beat)."""
    started = time.monotonic()
    if not rec.get("pass_end"):
        rec["log"] = str(cfg.state_dir / "logs" / f"{rec['item']}-{rec['round']}.stream.log")
    claim(cfg, rec)
    if not rec.get("pass_end"):
        dispatch_job.empty_log(Path(rec["log"]))
    with dispatch_job.Beat(Path(rec["log"])):
        return _round(cfg, proj, rec, hub, notify, run, popen, contain, fill, started)


def _round(cfg: Config, proj: Project, rec: dict, hub: Hub, notify: Notify, run: Callable, popen: Callable,
           contain: Callable, fill: Callable[[], object], started: float) -> dict:
    """The claimed round from its start to its close (run_job)."""
    tree, log = None, Path(rec["log"])
    gone = _gone(hub, rec) if rec["kind"] == "fix" else None
    if gone:
        return _close(cfg, rec, gone, started, notify, fill)
    if rec.get("pass_end"):
        return _end_round(cfg, proj, hub, rec, Path(rec["worktree"]), log, None, notify, run, popen, fill, started)
    try:
        dispatch_job.route_check(cfg, rec)
        _memory_gate(cfg)
        files = dispatch_env.build(cfg, rec, run)
        tree = dispatch_job.make_worktree(cfg, rec, run)
        rec.update(worktree=str(tree), log=str(log))
        dispatch_state.write(cfg.state_dir, rec)
        dispatch_env.guard(cfg, tree, dispatch_quick.with_mode(cfg, proj, rec, hub, files, tree), run, rec)
        said = dispatch_leave.rebase(cfg, rec, tree, dispatch_state.read_all(cfg.state_dir), run)
        if said:
            dispatch_state.write(cfg.state_dir, rec)
            print(f"dispatch: {said}", file=sys.stderr)
        if rec.get("batch") and rec.get("base"):
            dispatch_state.hand_over(cfg.state_dir, dispatch_state.read_all(cfg.state_dir), str(tree), rec)
        dispatch_prepare.prepare(cfg, proj, rec, tree, run)
        text = dispatch_job.prompt(dispatch_job.footer(proj, cfg, rec, rec["lane"], tree,
                                                       rec["pr"] if rec["kind"] == "fix" else None),
                                     cfg.state_env, rec.get("avoid_call"), job_notes(cfg, rec, tree))
        pause = dispatch_pause.Pause(cfg, rec, files.deny, hub)
        iso = dispatch_iso.Isolate(cfg, rec, tree, popen, dispatch_budget.kill_tree, run, hub, files.hooks) if cfg.run_in else None
        rec.update(start_head=dispatch_strand.tree_head(tree, run), **dispatch_fix_left.start(rec, tree))
        dispatch_state.write(cfg.state_dir, rec)
        client = dispatch_job.run_client(cfg, rec, rec["lane"], tree, text, log, files, contain=contain,
                                         on_start=lambda pid: rec.update(client_pid=pid), waiting=dispatch_gate.probe(proj, str(tree)),
                                         pause=pause, switch=switch_of(cfg),
                                         fresh=dispatch_pause.fresh_for(cfg, rec, dispatch_state.read_all(cfg.state_dir)), **(iso.client_args() if iso else {"popen": popen}))
    except UNRUN as exc:
        if tree is None:
            dispatch_strand.keep_before(rec, dispatch_state.read_all(cfg.state_dir))
        return _close(cfg, rec, _ending(cfg, hub, rec, _unrun(cfg, exc, tree, run), tree, run), started, notify, fill, hub, popen)
    return _end_round(cfg, proj, hub, rec, tree, log, client, notify, run, popen, fill, started, pause, iso)


def _unrun(cfg: Config, exc: Exception, tree: Optional[Path], run: Callable) -> dict:
    """The change of a round that could not run or end for `exc`, one of UNRUN: blocked, as transient for a Transient or
    OSError and as a config cause for an EnvError, or unfinished with its worktree kept when its prepare went stale."""
    if isinstance(exc, (dispatch_job.Transient, OSError)):
        return {"state": "blocked", "note": f"the job could not run: {exc}", "transient": True}
    if isinstance(exc, dispatch_prepare.Stale):
        dispatch_job.keep_worktree(cfg, tree, run)
        return {"state": "unfinished", "note": str(exc), "prepare_stale": True}
    return {"state": "blocked", "note": f"the job could not run: {exc}", "config": isinstance(exc, dispatch_env.EnvError),
            **dispatch_prepare.failed_fields(exc)}


def _end_round(cfg: Config, proj: Project, hub: Hub, rec: dict, tree: Path, log: Path, client: Optional[dispatch_job.Client],
               notify: Notify, run: Callable, popen: Callable, fill: Callable[[], object], started: float, pause=None,
               iso=None) -> dict:
    """The end of a round from its client's exit to the record's write, the one end of a client's round and of a lost
    round's pass end (client None, no model round, ADR-0143): the exit read from the round's stream log and its worktree
    (_exit), the last change (_ending: the web fields under dispatch.web_guard, the settle of a pull request merged or
    closed meanwhile, else the pre-read when one is due) and the close (_close: the marks kept, the update, the settle of a
    no-pull end, the notice, the write, the late round and the fill), so a step added to any of them reaches both. A pass
    end's `client_started` reads true from the lost round's client pid, so the round counts as spent, and its wall time is
    this runner's, since the lost round's died with its runner; what its exit reads differently is named in _exit. A
    client's round writes `log_at`, its log's change time at the client's exit, first, since the beat keeps touching the
    log to the close, a pre-read's minutes included (dispatch_usage.recent_logs); a pass end's is end_one's."""
    if client is not None:
        rec["log_at"] = time.time()
        dispatch_state.write(cfg.state_dir, rec)
    try:
        changes = _exit(cfg, proj, hub, rec, tree, log, client, pause, iso, notify, run)
    except UNRUN as exc:
        changes = _unrun(cfg, exc, tree, run)
    return _close(cfg, rec, _ending(cfg, hub, rec, changes, tree, run), started, notify, fill, hub, popen)


def _exit(cfg: Config, proj: Project, hub: Hub, rec: dict, tree: Path, log: Path, client: Optional[dispatch_job.Client],
          pause, iso, notify: Notify, run: Callable) -> dict:
    """The record's change at the client's exit: its usage, denials and end read from its stream log, then what it left in
    its worktree (_kept). Before the end is read, a commit the round made that origin's branch lacks is pushed with its
    pre-push hook on, so the end reads the pushed head (dispatch_round_push; not under run_in, whose clone _left reads). A
    push that fails keeps `round_push_failed` and `round_push_note` (git's reason) on the record in every end, and _kept
    then locks the worktree and sends no rescue push of that head; a client stop (a budget trip or a person's), its cost
    cap and its outage keep their own end (stopped, waiting or held, so the outage still counts toward the breaker and a
    task still gets its resume, ADR-0201), and only a round that ended by itself ends blocked with that reason, never
    draft. A pass end (client None) reads as a client that exited 0 with nothing of its own (NO_CLIENT), told
    no pause, and its log's usage windows and outage streak are not observed (only its outage is read): the dead round's
    events would put older windows over newer ones and clear a streak counted since."""
    dispatch_job.restore_mutants(tree)
    tokens, cache, cost, done = dispatch_job.usage(cfg, log)
    outage = _observed(cfg, log) if client is not None else dispatch_job.outage(cfg, log)
    client = client or NO_CLIENT
    changes = {"tokens": max(tokens, client.tokens), "cache_read_tokens": max(cache, client.cache_read), "cost": cost}
    changes.update(dispatch_denials.denial_record(cfg, log), context_warn=_context_warn(proj, log))
    changes.update(dispatch_done.test_claim(cfg, log, tree))
    changes.update(waits=client.waited or {}, wait_min=round(sum((client.waited or {}).values()), 1))
    if client.ledger_error:
        changes["ledger_error"] = client.ledger_error
    if not done and client.cost_est is not None:
        changes.update(cost=round(client.cost_est, 4), cost_est=True)
    left = _left(cfg, hub, rec, iso, client, tree, run)
    own = {} if left or iso or not tree else dispatch_round_push.push(cfg, rec, tree, run)
    changes.update({k: v for k, v in own.items() if k not in ("state", "note")})
    if left:
        changes.update(left)
    elif client.stop:
        changes.update(_stopped(hub, rec, client.stop, proj))
    elif dispatch_job.capped(cfg, log):
        changes.update(_stopped(hub, rec, dispatch_budget.Trip("cost", "cost: the client stopped at its own max_cost_usd")))
    elif outage is not None:
        changes.update(_waiting(cfg, rec, outage, notify))
    elif own.get("round_push_failed"):
        changes.update(own)
    elif client.code != 0 and not done:
        changes.update(state="failed", fault="failed", note=f"the client exited {client.code} with no result")
    elif dispatch_job.wrong_model(cfg, log, rec["model"]):
        changes.update(state="failed", fault="failed", note=dispatch_job.wrong_model(cfg, log, rec["model"]))
    elif pause is not None and pause.told and dispatch_pause.left(cfg, log, pause.told):
        changes.update(dispatch_pause.ended(hub, rec, pause.told, dispatch_pause.left(cfg, log, pause.told), _pushed(tree, rec["branch"], run),
                                            cfg, run))
    elif rec.get("report"):
        changes.update(_reported(cfg, rec, tree, log, run))
    elif rec["kind"] == "task" and dispatch_job.asked(cfg, log, cfg.report_to, rec["branch"]) and dispatch_end.end_check(hub, rec)["note"] == dispatch_done.NO_PULL:
        changes.update(_question(dispatch_job.asked(cfg, log, cfg.report_to, rec["branch"]), _pushed(tree, rec["branch"], run), tree))
    else:
        pushed = _pushed(tree, rec["branch"], run)
        changes.update(_finish(cfg, hub, rec, pushed, run, changes["denials"], notify))
        said = dispatch_done.no_change(cfg, rec, changes, pushed, tree, log, run)
        if said:
            changes.update(state="done", note=_cleared(cfg, rec, tree, said, run))
        elif changes.get("state") == "blocked" and changes.get("note") == dispatch_done.NO_PULL:
            changes["note"] = dispatch_done.no_pull_hint(cfg, rec, pushed, tree, run)
    if tree and not left:
        changes.update(_kept(cfg, hub, rec, changes, tree, run))
    return changes


def _observed(cfg: Config, log: Path):
    """Why the round's client could not go on (dispatch_job.outage), None when it could; the log's usage windows kept, and the
    streak of outage ends cleared by a round that ended in a result of its own with no outage, clean or not."""
    outage = dispatch_job.outage(cfg, log)
    dispatch_usage.observe(cfg, [log], done=outage is None and dispatch_job.ended(cfg, log))
    return outage


def _waiting(cfg: Config, rec: dict, found, notify: Notify) -> dict:
    """The change for a round the client's outage ended (an authentication, usage, rate or server error, dispatch_usage): not
    failed, no retry or fix round spent, its worktree kept, and the outage counted toward the breaker, which two in a row across
    jobs open (one line to report_to). A task waits for a fill's resume pass (dispatch_wait); a fix round holds its pull request
    with the round kept (`fix_due`), which the start gate refuses while the usage hold is on. An item whose rounds ended so
    more than dispatch_usage.WAITS_MAX times running (dispatch_usage.waiting_fields) fails instead, with one line to
    report_to, so no round waits for good."""
    fields = dispatch_usage.waiting_fields(rec, found, dispatch_state.read_all(cfg.state_dir))
    try:
        dispatch_usage.strike(cfg, rec, found, notify)
    except OSError:
        fields["note"] += "; the usage file could not be written, so this end did not count toward the breaker"
    if fields["wait"]["ends"] > dispatch_usage.WAITS_MAX:
        note = (f"failed: its client ended on an outage {fields['wait']['ends']} rounds running, past the cap of "
                f"{dispatch_usage.WAITS_MAX} waits ({found.kind}: {fields['wait']['why']})")
        notify(f"dispatch:{rec['item']}:waits:{rec['round']}", f"{cfg.project}: {rec['item']} {note}; it waits no more, "
               "check the client and its last log, then retry or drop it")
        return {"state": "failed", "fault": "failed", "note": note}
    if rec["kind"] == "fix":
        return {"state": "held", "fix_due": rec.get("due") or "held: its fix round waits for the client", **fields}
    return {"state": "waiting", **fields}


def _ending(cfg: Config, hub: Hub, rec: dict, changes: dict, tree: Optional[Path], run: Callable) -> dict:
    """The round's last change: settled when its pull request was merged or closed meanwhile, else with the pre-read when
    one is due (dispatch_preread), made before the record leaves running so the report has it; under dispatch.web_guard with the round's
    web use and its diff's flags first (dispatch_web), which the pre-read's brief carries; an armed plan_check round 0's plan read (dispatch_plan_check)."""
    changes = {**changes, **dispatch_web.fields(cfg, rec, tree, run), **dispatch_push_read.fields(cfg, rec), **dispatch_plan_check.fields(cfg, rec)}
    gone = _gone(hub, {**rec, "pr": changes.get("pr") or rec.get("pr")})
    return {**changes, **(gone or {**dispatch_preread.fields(cfg, rec, changes, tree, run),
                                   **dispatch_list_check.fields(cfg, rec, changes, tree, run)})}


def _raised(effort: str, rnd: int, safety: bool = False) -> str:
    """A fix round's effort from the item's first round: one level higher from the second fix round on, never more; the lift stops
    at high unless the item is a safety one, and a first round already above high keeps its level."""
    top = len(EFFORTS) - 1 if safety else EFFORTS.index("high")
    index = EFFORTS.index(effort) if effort in EFFORTS else len(EFFORTS) - 1
    return EFFORTS[max(index, min(index + (rnd >= 2), top))]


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
    if changes.get("head") and rec.get("head") and changes["head"] != rec["head"] and rec["kind"] == "task":
        changes = {"state": "blocked", "note": f"moved: the branch head {changes['head'][:7]} is not the job's last "
                                               f"push {rec['head'][:7]}"}
    changes = (dispatch_end.base_check(cfg, hub, rec, changes) if rec["kind"] == "task" else None) or changes
    if changes.get("trouble"):
        rec["state"] = "held"
        dispatch_state.write(cfg.state_dir, rec)
        return start_fix(cfg, hub, rec, records, str(changes["trouble"]), notify, popen, failed=changes.get("red_jobs"))
    changes.pop("trouble", None)
    changes.pop("red_jobs", None)
    before = rec["state"]
    dispatch_end.update(cfg.state_dir, rec, changes or {"note": rec.get("note")})
    if rec["state"] != before:
        notice(cfg, rec, notify)
        dispatch_state.write(cfg.state_dir, rec)
    return f"{rec['item']}: {rec['state']} after end recheck {rec['rechecks']}"


def start_fix(cfg: Config, hub: Hub, rec: dict, records: List[dict], problem: str, notify: Notify,
              popen: Callable = subprocess.Popen, extra: Optional[dict] = None, asked: bool = False,
              failed: Optional[List[dict]] = None) -> str:
    """One fix job for a job pull request that is red, held or in conflict: what happened, said in a line. A safety pull
    request gets its rounds too, under the cap, and is never armed by the dispatcher.
    extra (only, note) is a person's one round past fix_rounds, scoped to the held items it names; asked is a person's
    `dispatch fix`, whose round is marked `fix_asked` for m68. failed is the red read's failing jobs and steps
    (dispatch_end.red_jobs), which a red round records beside its cause (dispatch_cause)."""
    with dispatch_state.start_lock(cfg.state_dir):
        return _fix_locked(cfg, hub, rec, records, problem, notify, popen, extra, asked, failed=failed)


def _unneeded(cfg: Config, hub: Hub, rec: dict, problem: str) -> Optional[dict]:
    """The settled change when the pull request is merged or closed, or its held review items no longer hold at an unchanged head; else None."""
    try:
        pull = hub.view(rec["pr"])
        if pull["state"] in ("MERGED", "CLOSED"):
            return {"state": pull["state"].lower(), "note": None}
        if not problem.startswith("held") or pull["head"] != rec["head"] or dispatch_end.trouble_now(hub, pull) or dispatch_end.held_items(cfg, pull):
            return None
    except (HubError, dispatch_end.ReviewUnread):
        return None
    changes = dispatch_end.handle(cfg, hub, rec, [])
    return None if changes.get("trouble") else changes


def start_due(cfg: Config, hub: Hub, rec: dict, records: List[dict], notify: Notify, popen: Callable) -> str:
    """The fix round the start gate refused for this record, tried again with the note kept on it; the caller holds the start
    lock. A kept note whose pull request merged or closed meanwhile, or that the round refuses (_fix_locked), is dropped and
    said so. A first start the gate refused keeps its cause and failing jobs (dispatch_late.FIRST); any other round is a resend."""
    if rec.get(dispatch_late.KEPT):
        try:
            state = hub.view(rec["pr"])["state"]
        except HubError:
            state = None
        if state in ("MERGED", "CLOSED"):
            return dispatch_late.drop(cfg, rec, f"its pull request #{rec['pr']} is {state.lower()}", notify)
    return _fix_locked(cfg, hub, rec, records, rec["fix_due"], notify, popen, None, bool(rec.get("fix_due_asked")),
                       rec.get(dispatch_late.FIRST) or None, resent=dispatch_late.FIRST not in rec)


def _fix_locked(cfg: Config, hub: Hub, rec: dict, records: List[dict], problem: str, notify: Notify,
                popen: Callable, extra: Optional[dict], asked: bool = False, failed: Optional[List[dict]] = None, resent: bool = False) -> str:
    disk = dispatch_state.read_all(cfg.state_dir)
    if any(r["kind"] == "fix" and r.get("pr") == rec["pr"] and dispatch_state.live(r) for r in disk):
        return f"#{rec['pr']}: a fix job is already running"
    fresh = dispatch_state.latest(disk, rec["item"])
    if fresh is not None and fresh["round"] != rec["round"]:
        return f"no fix job for #{rec['pr']}: {rec['item']} moved to round {fresh['round']} {fresh['state']} since round {rec['round']} was read"
    prior = rec.get(dispatch_late.KEPT)
    extra = dispatch_late.gated(rec, extra)
    asked = asked or bool(extra and extra.get("asked"))
    if problem in MERGEABLE and not extra:
        clean = dispatch_merge.clean(cfg, hub, rec)
        if clean:
            return clean
        merged = dispatch_merge.merge(cfg, hub, rec)
        if merged:
            return merged
    first = None if resent else list(failed or [])
    waits = start_gate(cfg, disk, job=rec) or dispatch_usage.wait_left(rec)
    if waits:
        return dispatch_round_scope.gated(cfg, rec, problem, extra, asked, first, waits)
    due = dispatch_late.due_taken(cfg, rec, problem, first)
    known = {(r["item"], r["round"]): r for r in [*records, *disk]}.values()
    fixes = [r for r in known if dispatch_batch_areas.same(rec, r) and r["kind"] == "fix" and not r.get("retry") and not r.get("config")
             and not r.get("merge_main") and not r.get("ci_round") and dispatch_state.spent(r)]
    ci = ci_round(rec, problem)
    capped = not ci and dispatch_cap.reached(cfg, list(known), rec["item"])
    scope = dispatch_round_scope.scoped(cfg, hub, rec, fixes, extra, capped, asked and not (extra or {}).get("by"), prior, notify, due)
    settled = None if scope or extra else _unneeded(cfg, hub, rec, problem)
    if settled:
        dispatch_end.update(cfg.state_dir, rec, settled)
        return f"#{rec['pr']}: nothing to fix, {rec['state']}"
    if capped and not scope and not extra:
        scope = dispatch_cap.red_round(cfg, hub, rec, list(known), problem)
    if capped and not scope:
        again = problem == "red" and cfg.red_past_cap and dispatch_cap.red_ran(list(known), rec)
        return dispatch_round_scope.refused(cfg, rec, prior, f"no fix job for #{rec['pr']}: " + dispatch_cap.block(cfg, rec, notify, hub, again), notify)
    hand = {} if extra or asked or scope else dispatch_hc.fields(cfg, hub, rec, list(known), fixes, problem)
    if isinstance(hand, str):
        return _hand_held(cfg, rec, hand)
    if len(fixes) >= cfg.fix_rounds and not scope and not hand.get("extra_round") and not ci:
        rec.update(state="blocked", stop="fix_rounds", note=f"{problem} after {cfg.fix_rounds} fix rounds")
        dispatch_state.write(cfg.state_dir, rec)
        notice(cfg, rec, notify)
        return f"#{rec['pr']} blocked: {problem} after {cfg.fix_rounds} fix rounds"
    try:
        dispatch_end.disarm_confirmed(hub, rec["pr"])
    except dispatch_end.NotUnarmed as exc:
        line = f"no fix job for #{rec['pr']}: {exc}"
        return dispatch_round_scope.rekept(cfg, rec, problem, extra, asked, line, first) if prior else line
    rnd = len(fixes) + 1
    who = _fold_member(cfg, hub, rec, list(known), problem, scope)
    first = min((r for r in known if r["item"] == who["item"]), key=lambda r: r["round"], default=who)
    model, armed = dispatch_fix_arm.pick(cfg, who, rec, list(known), failed, lambda: _held_now(cfg, hub, rec, problem), first["model"], rnd)
    model, effort = dispatch_saver.pick(cfg, who["safety"], model, _raised(first["effort"], rnd, bool(who["safety"])))
    refused = routes.client_refused(cfg, model)
    if refused:
        return f"no fix job for #{rec['pr']}: {refused}"
    new = dispatch_state.new_record(who["item"], "fix", who["text"], model, effort,
                                    who["safety"], who["area"], who["round"] + 1, who.get("intent"))
    dispatch_state.carry(new, rec, lineage=who)
    if who is not rec:
        new["fold"] = who["fold"]
    dispatch_docs.turn_to_code(rec, new)
    listed = dispatch_one_list.carried(cfg, rec) if problem.startswith(("red", "conflict")) and not (extra or asked or scope) else {}
    why = dispatch_cause.fields(problem, scope, hand, extra, asked, resent, failed)
    new.update(pr=rec["pr"], head=rec["head"], lane=rec["lane"], note=problem, due=problem, prev_worktree=rec.get("worktree"),
               **scope, **hand, **dispatch_one_list.taking(cfg, rec, listed, scope), **({"fix_asked": True} if asked and not scope else {}),
               **why, **({"ci_round": True} if ci else {}), **armed)
    records.append(new)
    if not launch(cfg, new, popen):
        return f"no fix job for #{rec['pr']}: {new['note']}"
    if listed:
        dispatch_one_list.keep_carried(cfg, rec, why["start_cause"])
    on = f" on {model}" if model != rec["model"] else ""
    how = (" as the extra round" if new.get("extra_round") else "") + (" on a posted hand check" if hand else "")
    how += f" as {who['item']}, whose files hold what is held" if who is not rec else ""
    how += f", moved off the fix model arm on {armed[dispatch_fix_arm.SIGN]}" if armed else ""
    return f"fix job {rnd} for #{rec['pr']} started{on}{how}: {problem}"


def ci_round(rec: dict, problem: str) -> bool:
    """Whether a red round stands for the CI wait the job no longer runs in its session (dispatch.end_at_push): the record it
    starts from ended at its push with CI red at that head, and is not itself such a round. Like a wait that ended red in
    the session, it is left out of fix_rounds and the round cap; its cost still counts."""
    return problem == "red" and bool(rec.get("ci_head")) and rec["ci_head"] == rec.get("head") and not rec.get("ci_round")


def _fold_member(cfg: Config, hub: Hub, rec: dict, known: List[dict], problem: str, scope: dict) -> dict:
    """The record a fix round starts from: `rec`, or for batches closed as one pull request (ADR-0189) the member whose files
    hold every item a person named or the review holds; a red or conflicting pull request, or items that cannot be read,
    stay one job for all."""
    if not rec.get("fold"):
        return rec
    held = [f"{name}:" for name in scope.get("only") or []]
    if not held and problem.startswith("held"):
        try:
            held = dispatch_end.held_items(cfg, hub.view(rec["pr"]))
        except (HubError, dispatch_end.ReviewUnread):
            return rec
    return dispatch_batch_areas.owner(rec, known, held)


def _held_now(cfg: Config, hub: Hub, rec: dict, problem: str) -> List[str]:
    """The pull request's held review items when the round is for a hold (dispatch_end.held_items), for the fix model arm's
    serious-finding sign; none for any other problem or when the review cannot be read."""
    if not problem.startswith("held"):
        return []
    try:
        return dispatch_end.held_items(cfg, hub.view(rec["pr"]))
    except (HubError, dispatch_end.ReviewUnread):
        return []


def _hand_held(cfg: Config, rec: dict, why: str) -> str:
    """A round whose only cause is a hand check that starts none: the record is held for a person, written once."""
    if (rec["state"], rec.get("note")) != ("held", why) and rec["state"] not in ("blocked", "stopped"):
        rec.update(state="held", note=why)
        dispatch_state.write(cfg.state_dir, rec)
    return f"no fix job for #{rec['pr']}: {why}"
