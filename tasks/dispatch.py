"""`python -m tasks dispatch`: plan, fill, status, job, fix, drop, requeue, stop, built-on, m68 and nightly for a project's queued roadmap items."""

import argparse
import contextlib
import json
import subprocess
import sys
from datetime import datetime
from pathlib import Path
from typing import Callable, List, Optional

from agent_tools import brief_pr, capacity, followups, roadmap_stale
from tasks import (
    dispatch_admit,
    dispatch_batch,
    dispatch_batch_rebuild,
    dispatch_batch_run,
    dispatch_built_on,
    dispatch_canary,
    dispatch_cause,
    dispatch_config,
    dispatch_docs,
    dispatch_drop,
    dispatch_end,
    dispatch_env,
    dispatch_fill_holds,
    dispatch_fold,
    dispatch_gate,
    dispatch_hand_read,
    dispatch_hc,
    dispatch_hold,
    dispatch_hold_text,
    dispatch_job,
    dispatch_late,
    dispatch_list_check,
    dispatch_m68,
    dispatch_mark,
    dispatch_nightly,
    dispatch_one_list,
    dispatch_orphan,
    dispatch_own,
    dispatch_pace,
    dispatch_prepare,
    dispatch_preread,
    dispatch_prune,
    dispatch_queue,
    dispatch_quiet,
    dispatch_reprepare,
    dispatch_requeue,
    dispatch_resume,
    dispatch_retry,
    dispatch_run,
    dispatch_runtime,
    dispatch_safety_read,
    dispatch_saver,
    dispatch_settings,
    dispatch_share,
    dispatch_source,
    dispatch_stale,
    dispatch_state,
    dispatch_stop,
    dispatch_strand,
    dispatch_suggest,
    dispatch_usage,
    dispatch_wait,
    pr_check_pass,
    run_queue,
    stop_writes,
)
from tasks.board import Board, records_dir
from tasks.dispatch_config import Config, DispatchError
from tasks.dispatch_hub import Hub, HubError
from tasks.dispatch_notify import notifier
from tasks.projects import ProjectError, load_project

ACTIONS = ("plan", "fill", "status", "job", "fix", "drop", "requeue", "stop", "resume", "answer", "recheck", "mark", "m68", "nightly", "hold-arm", "hold-fill", "hold-text", "canary", "resume-lost", "prune", "safety-read", "pre-read", "read-list", "built-on", "saver", "pace", *dispatch_settings.ACTIONS, *dispatch_hand_read.ACTIONS)
Say = Callable[[str], None]
DRY_RUN_ACTIONS = ("fill", "fix", "drop", "requeue", "pre-read", "safety-read")
DRY_RUN_NAMES = "fill, fix, drop, requeue, pre-read, safety-read and stop --all"
WAIT_TEXT = {"slot": "on the build slot", "memory": "for memory", "test": "in the test line", "quiet": "in quiet hours"}
WAITING_NOW = {"slot": "the build slot, held by", "memory": "memory:", "test": "the test line, held by"}
ENDED = ("running", "merged", "closed", "dropped", "stale", "reported", "done")
PERSONS = ("blocked", "stopped", "failed", "lost", "unfinished", "question", "merged", "closed", "dropped", "stale")


def add_parser(sub) -> None:
    d = sub.add_parser("dispatch", help="Run queued roadmap items as headless jobs, each ending merge-ready (ADR-0143)")
    d.add_argument("action", choices=ACTIONS,
                   help="job: runs the item's running round as its runner (fill starts it; refused while that round's "
                        "runner is alive); status views the jobs")
    d.add_argument("target", nargs="?", help="job, resume, recheck, drop, requeue, stop: the item id; fix, safety-read, pre-read: the pull request number; hold-arm, hold-fill, saver: on, off or status; built-on: the commit (a bad merge) whose running and unmerged jobs are listed, each with the command that stops or rebases it; set: the settable key (`settings` lists them)")
    d.add_argument("value", nargs="?", help="set: the key's new value as JSON (a string in quotes, null to remove the key), checked by the dispatcher's own loader before the file is replaced")
    d.add_argument("--project", help="the project; every action needs it but stop --all, which without it stops every project's jobs")
    d.add_argument("--extra-round", "--extra", action="store_true",
                   help="fix: one round past fix_rounds or past the round cap, a person's call, counted in the record")
    d.add_argument("--apply", action="store_true", help="prune: delete what the dry run lists as deletable; without it prune only reports")
    d.add_argument("--only", action="append", default=[], metavar="FILE:LINE",
                   help="fix --extra-round: fix only this held item (repeat for more)")
    d.add_argument("--note", help="fix: text added to the brief; it starts a round by itself, the one past fix_rounds included; at most 3000 characters, carried whole; on a running job it waits for its next round; resume: text added to the resumed round's brief")
    d.add_argument("--note-file", help="fix, resume: the note read from this file (such as a safety read's draft once a person edited it and deleted its DRAFT line)")
    d.add_argument("--checklist", help="safety-read: the findings file the read checks (JSON from an earlier read, or any text); default the last read's")
    d.add_argument("--head", help="safety-read: the head the read was started for; it skips when the pull request moved on; hand-read-record: the full commit id the hand check read; hand-read-show: the head to show (default the newest); read-list: the head (a prefix of it) whose list is shown (default the job record's)")
    d.add_argument("--findings-file", help="hand-read-record: the coordinator's findings, JSON: a list of {file, line, claim, fix, severity}, [] for none")
    d.add_argument("--cost-usd", type=float, help="hand-read-record: what the coordinator's hand check cost, priced as the client prices tokens")
    d.add_argument("--finding", type=int, help="hand-read-miss: the number (from 1) of the serious finding in the coordinator's record at --head that the headless read did not make")
    d.add_argument("--labels", help="hand-read-report: the labels file (finding id to serious, minor or false, or {\"label\": ..., \"same\": id}); without it the list is printed for labeling")
    d.add_argument("--why", help="drop, requeue, stop: the reason, kept in the record; hold-arm on, hold-fill on, saver on: why the project holds or saves; hand-read-miss: why the finding counts as a miss; set: why the key changes, kept in the settings log (set-undo: optional)")
    d.add_argument("--until", help="saver on: when the saver ends, an ISO time such as 2026-12-31T21:00 (local time unless it has an offset); without it the weekly usage window's reset the dispatcher read, and with neither `saver on` is refused")
    d.add_argument("--body-file", help="hold-text: the file holding the reworded pull request body of the held batch (target), checked by the text rules")
    d.add_argument("--title", help="hold-text: the reworded pull request title; without it the drafted title is used")
    d.add_argument("--text", help="answer: the answer to the job's question, put in the next round's brief; on a running job it waits for its next round")
    d.add_argument("--since", default=dispatch_m68.SINCE, help="m68: the commit or ISO time the sample starts after")
    d.add_argument("--log", help=f"m68: the hand-step log, one JSON line per step (default: the file {dispatch_m68.LOG_ENV} names)")
    d.add_argument("--hours", type=int, default=dispatch_nightly.HOURS, help="nightly: how far back a job counts as touched")
    d.add_argument("--send", action="store_true", help="nightly: also send the report to report_to's inbox")
    d.add_argument("--all", action="store_true", help="status: every job, not only the running ones; stop: every running job of --project, or of every project without it")
    d.add_argument("--json", action="store_true", help="status: one JSON array of the records shown, nothing else on stdout")
    d.add_argument("--as", dest="mark_as", choices=dispatch_state.CAP_SKIPS,
                   help="mark: the job pull request is folded into another or held for merge order, and max_open does not count it")
    d.add_argument("--clear", action="store_true", help="mark: remove the mark")
    d.add_argument("--scheduled", action="store_true",
                   help="fill: the repeating task's run, which does nothing unless a queued item has a free slot")
    d.add_argument("--install", action="store_true",
                   help="resume-lost: print its job two minutes after logon (task XML, a systemd user timer with a "
                        "crontab line, or a launchd plist), run nothing; with --apply, register it on this machine")
    d.add_argument("--os", choices=("windows", "linux", "macos"), help="resume-lost --install: the target OS (default: this one)")
    d.add_argument("--close", action="store_true", help="drop: also close the job's open pull request (without it the pull request stays open)")
    d.add_argument("--dry-run", action="store_true", help="fill: print the plan and the command lines, start nothing; fix: print the job it would start, start nothing; pre-read: read and print the note, write and post nothing; safety-read: read and print, post and send nothing; drop, requeue: print what would change, write nothing; stop --all: name each job it would end, end none; every other command refuses it with exit 2")


def lines_of(cfg: Config) -> List[str]:
    fcfg = followups.load_config(cfg.project)
    return followups.items(followups.roadmap_text(fcfg), fcfg)


def queue_of(cfg: Config) -> dispatch_source.Queue:
    """The queued items: the ready-tagged open items of the roadmap file with followups source roadmap, else the tagged lines."""
    if dispatch_source.from_roadmap(cfg.project):
        return dispatch_source.read(cfg.project)
    return dispatch_source.Queue(*dispatch_queue.parse(lines_of(cfg)))


def _usage_hold(cfg: Config) -> Optional[tuple]:
    """The client's hold on new jobs as the plan takes it: its words and whether an urgent item starts anyway; None when none.
    The token saver is the softer step before it (dispatch_saver.hold), in the same shape, and only on the plan: a running job's
    next round, a retry and a read start as the saver leaves them."""
    held = dispatch_usage.hold(cfg) or dispatch_saver.hold(cfg)
    return (held.why, held.urgent_ok) if held else None


def show_plan(cfg: Config, records: List[dict], say: Say, free: Optional[float],
              machine: Callable[[Config], Optional[str]] = dispatch_gate.machine_wait,
              admit: Optional[Callable] = None) -> List[dispatch_queue.Entry]:
    queue = queue_of(cfg)
    items, problems = queue.items, queue.problems
    entries, have = dispatch_queue.plan(items, records, cfg.max_jobs, cfg.max_open, free, cfg.min_free_gb,
                                        dispatch_state.live, machine(cfg), cfg.batch_max, admit, queue.known, queue.landed, cfg.areas(),
                                        dispatch_fold.caps(cfg), dispatch_fill_holds.read(cfg), _usage_hold(cfg), dispatch_pace.slots(cfg))
    for e in entries:
        tags = " ".join(w for w in ("trunk" if e.item.trunk else "", "safety" if e.item.safety else "", f"area={e.item.area}" if e.item.area else "",
                                           f"after={e.item.after}" if e.item.after else "", f"size={e.item.size}" if e.item.size else "") if w)
        say(f"{e.item.id}: {e.item.model} {e.item.effort} {tags}".rstrip() + (f" -> blocked: {e.blocker}" if e.blocker else " -> starts" + (f" in batch {e.batch}" if e.batch else "")))
        hint = dispatch_suggest.suggest(e.item, records)
        if hint:
            say(f"  suggestion (the tag stands): {hint}")
    for p in problems:
        say(f"not queued: item {p.line} ({p.text}): {p.fix}")
    if have:
        say("has a job: " + ", ".join(have))
    if not entries and not problems:
        say("nothing queued: " + ("tag an open roadmap item with roadmap ready <id> \"<model> <effort>\"" if queue.roadmap
                                  else "tag a follow-up line [ready: <model> <effort>]"))
    return entries


def fill(cfg: Config, say: Say, dry: bool = False, popen: Callable = subprocess.Popen,
         run: Callable = subprocess.run, free: Callable = dispatch_job.free_gb, hub: Optional[Hub] = None,
         notify: Optional[dispatch_run.Notify] = None,
         machine: Callable[[Config], Optional[str]] = dispatch_gate.machine_wait, scheduled: bool = False,
         admission: Optional[dispatch_admit.Admission] = None,
         queue_step: Callable[[str], List[str]] = lambda project: run_queue.step(Board(), project)) -> int:
    """A scheduled fill that is not a dry run first takes one pass over the project's queued local runs (queue_step), whether
    the fill is paused, held by usage or has no free slot, then starts the items (_fill_items)."""
    if scheduled and not dry:
        _run_queue(cfg, say, queue_step)
    return _fill_items(cfg, say, dry, popen, run, free, hub, notify, machine, scheduled, admission)


def _fill_items(cfg: Config, say: Say, dry: bool, popen: Callable, run: Callable, free: Callable, hub: Optional[Hub],
                notify: Optional[dispatch_run.Notify], machine: Callable[[Config], Optional[str]], scheduled: bool,
                admission: Optional[dispatch_admit.Admission]) -> int:
    """Starts a runner for each item that has a free slot and passes admission; returns the number started. A scheduled run
    reads the queue and the job records first; with no queued item in a free slot it still settles the records and runs the
    retries, restarts and resumes, and starts nothing."""
    admission = admission or dispatch_admit.Admission(cfg, hub)
    why = stop_writes.reason(project=cfg.project, repo=cfg.github)
    if why and not dry:
        say(f"fill starts nothing: {why}")
        return 0
    if scheduled and dispatch_hold.fill_paused(cfg):
        return 0
    idle, checked = scheduled and not slot_free(cfg), None if dry else _client_wait(cfg, say, popen, run, free, machine, hub, notify)
    with dispatch_state.start_lock(cfg.state_dir):
        records = dispatch_state.read_all(cfg.state_dir)
        if not dry:
            _settle_records(cfg, records, hub, notify, say, run)
            dispatch_runtime.prune(cfg, records, run)
            dispatch_retry.take_lean(cfg, records, notify or notifier(cfg), say)
            dispatch_run.tell_asked(cfg, records, notify or notifier(cfg))
            dispatch_wait.resume(cfg, records, say, popen, run, free, machine, checked)
            if dispatch_retry.start_queued(cfg, records, say, popen, run, free, machine):
                say("fill starts no new item: a kept answer or resume waits for the start gate")
                return 0
            dispatch_retry.retry_all(cfg, hub, records, notify or notifier(cfg), say, popen, run, free, machine)
            dispatch_reprepare.retry(cfg, hub, records, say, popen, run, free, machine)
            dispatch_reprepare.memory_retry(cfg, hub, records, say, popen, run, free, machine, notify or notifier(cfg))
            if idle:
                return 0
            queue = queue_of(cfg)
            dispatch_batch_run.settle(cfg, records, queue.items, hub, notify or notifier(cfg), say, _waits_retry(records),
                                      queue.landed, queue.known, admission.hold, run)
            _skip_stale(cfg, records, say, notify, run, free, machine, admission)
        free_now = free()
        entries = show_plan(cfg, records, say, free_now, machine, admission.hold)
        ready = _ready(cfg, entries, admission, None if dry else notify or notifier(cfg))
        if not ready:
            return 0
        try:
            dispatch_env.check(cfg, _new(cfg, ready[0].item, records, ready[0].batch), run)
        except dispatch_env.EnvError as exc:
            say(f"fill starts nothing: {exc}")
            return 0
        if dry:
            try:
                ready = dispatch_share.take(cfg, ready, records, free_now, others(cfg), say, dry=True)
            except DispatchError as exc:
                say(f"fill starts nothing: {exc}")
                return 0
            for e in ready:
                stale = dispatch_stale.reason(cfg, e.item, records, run) or admission.landed(e.item)
                if stale:
                    say(f"would skip {e.item.id}: stale, {stale}")
                    continue
                say(dispatch_job.would_run(cfg, _new(cfg, e.item, records, e.batch)))
            return 0
        try:
            dispatch_job.fetch(cfg, run=run)
        except dispatch_job.JobError as exc:
            say(f"fill starts nothing: the trunk could not be fetched ({exc})")
            return 0
        held = _start_gate(cfg, run, popen, notify or notifier(cfg))
        if held:
            ready = [e for e in ready if e.item.report]
            if not ready:
                say(f"fill starts nothing: {held}")
                return 0
            say(f"fill starts only report lines, which build nothing: {held}")
        rest = others(cfg)
        with dispatch_state.start_lock(dispatch_share.share_file().parent / "machine") if rest else contextlib.nullcontext():
            try:
                ready = dispatch_share.take(cfg, ready, records, free(), rest, say)
            except DispatchError as exc:
                say(f"fill starts nothing: {exc}")
                return 0
            return _launch(cfg, ready, records, say, popen)


def _run_queue(cfg: Config, say: Say, queue_step: Callable[[str], List[str]]) -> None:
    """The run-queue pass, so a project with no pr-watch task still starts a queued local run that is due. It costs no usage, so
    no fill hold stops it; an error is one line and never stops the fill. pr-watch's pass shares its lock, so a run starts once."""
    try:
        lines = queue_step(cfg.project)
    except Exception as exc:  # noqa: BLE001 - nothing in the pass may stop the fill
        lines = [f"run-queue {cfg.project}: {exc}"]
    for line in lines:
        say(line)


def _ready(cfg: Config, entries: List[dispatch_queue.Entry], admission: dispatch_admit.Admission, notify: Optional[Callable]) -> List[dispatch_queue.Entry]:
    """The planned entries that can start. A real fill (notify given) also puts each item the plan holds on its premise
    among the fill holds `status` lists, and ends such a hold whose item the plan asked and found clear or that left the
    queue; an item the plan stopped before asking (full slots, memory, an area, a wait) keeps its hold."""
    if notify:
        held = {e.item.id: e.blocker for e in entries if e.blocker and admission.held.get(e.item.id) == e.blocker}
        unasked = frozenset(e.item.id for e in entries if e.item.id not in admission.asked)
        dispatch_fill_holds.premise(cfg, held, notify, unasked)
    return [e for e in entries if e.blocker is None]


def _client_wait(cfg: Config, say: Say, popen: Callable, run: Callable, free: Callable, machine: Callable,
                 hub: Optional[Hub], notify: Optional[Callable]) -> Optional[bool]:
    """The fill's pass over the client's outage, made before the start lock is taken, since each part may wait on the client
    for minutes while every start, end and event waits only 30 s for that lock: the usage file tended (the breaker closed
    when its window resets or a cheap check passes), the reads that could not run made again (each taking the lock only to
    claim its read and to write it), the safety reads that could not run started again, and the resume pass's cheap check
    made; each job record file read as `unreadable` (it does not parse or is not a job record) is told to report_to once
    (dispatch_run.tell_unreadable). Its answer, None when no waiting job needs one; the resume itself runs under the lock."""
    notify, records = notify or notifier(cfg), dispatch_state.read_all(cfg.state_dir)
    dispatch_run.tell_unreadable(cfg, records, notify)
    dispatch_usage.tend(cfg, records, notify, say)
    dispatch_pace.tend(cfg, notify)
    settle = lambda number: handle_pull(cfg, number, say, hub, notify, popen)  # noqa: E731
    dispatch_wait.reread(cfg, say, run, settle)
    dispatch_wait.safety_again(cfg, say, lambda args, log: dispatch_run.detach(cfg, args, log), settle, hub)
    dispatch_one_list.sweep(cfg, say, lambda number: list_post(cfg, number, say, hub, notify, popen))
    return dispatch_wait.look(cfg, free, machine)


def _start_gate(cfg: Config, run: Callable, popen: Callable, notify: Callable) -> Optional[str]:
    """Why a fill starts nothing, from prepare or its canary, or None. A lost or failed canary that keeps fills held is a
    fill hold: shown in status and told to the coordinator once (dispatch_fill_holds)."""
    held = dispatch_prepare.check(cfg, run)
    if held:
        return held
    held = dispatch_canary.gate(cfg, run, popen)
    dispatch_fill_holds.canary(cfg, held, dispatch_canary.read(cfg), notify)
    return held


def _launch(cfg: Config, ready: List[dispatch_queue.Entry], records: List[dict], say: Say, popen: Callable) -> int:
    started = 0
    for e in ready:
        rec = _new(cfg, e.item, records, e.batch)
        refused = dispatch_source.take(cfg, rec)
        if refused:
            say(f"{rec['item']} not started: {refused}")
            continue
        records.append(rec)
        if dispatch_run.launch(cfg, rec, popen):
            started += 1
            say(f"started {rec['item']} as {rec['lane']}")
        else:
            say(f"{rec['item']} blocked: {rec['note']}")
    return started


OTHER_FAILS = (DispatchError, ProjectError, followups.FollowupsError, OSError, ValueError, KeyError, TimeoutError)


def others(cfg: Config) -> List[dispatch_share.Other]:
    """Each other project of the projects file with a dispatch block whose automatic fill runs: its queued items that have a
    slot of their own and its job records. A project the file does not name shares with none; one that cannot be read has
    no queued work."""
    found = dispatch_share.names(cfg.projects_file)
    out = []
    for name in found if cfg.project in found else []:
        if name == cfg.project:
            continue
        records: List[dict] = []
        try:
            other = dispatch_config.load(name, cfg.projects_file)
            records = dispatch_state.read_all(other.state_dir)
            if stop_writes.reason(project=name, repo=other.github) or dispatch_hold.fill_paused(other):
                out.append(dispatch_share.Other(name, (), tuple(records)))
                continue
            queue = queue_of(other)
            entries, _ = dispatch_queue.plan(queue.items, records, other.max_jobs, other.max_open, None, 0.0, dispatch_state.live,
                                             None, other.batch_max, dispatch_admit.Admission(other).hold, queue.known,
                                             queue.landed, other.areas())
        except OTHER_FAILS:
            out.append(dispatch_share.Other(name, (), tuple(records)))
            continue
        out.append(dispatch_share.Other(name, tuple(e for e in entries if e.blocker is None), tuple(records)))
    return out


def slot_free(cfg: Config) -> bool:
    """Whether a queued item has a job slot, an open-pull-request slot, a free area and what admission asks of its line, or a
    batch has a member to take out or a pull request to open; the machine and memory gates and admission's reads are left to fill."""
    queue = queue_of(cfg)
    items = queue.items
    records = dispatch_state.read_all(cfg.state_dir)
    entries, _ = dispatch_queue.plan(items, records, cfg.max_jobs, cfg.max_open, None, 0.0, dispatch_state.live, None, cfg.batch_max,
                                     dispatch_admit.Admission(cfg).hold, queue.known, queue.landed, cfg.areas(),
                                     dispatch_fold.caps(cfg), None, _usage_hold(cfg), dispatch_pace.slots(cfg))
    return (bool(dispatch_retry.queued(records) or dispatch_retry.fix_due(records)) or bool(dispatch_retry.lean_due(cfg, records))
            or bool(dispatch_wait.waiting(records) or dispatch_wait.held_reads(records) or dispatch_usage.read(cfg)["breaker"])
            or any(e.blocker is None for e in entries) or dispatch_batch_rebuild.due(records)
            or dispatch_batch.due(records, items, cfg.batch_max, _waits_retry(records), dispatch_state.live, queue.landed,
                                  dispatch_fold.caps(cfg), known=queue.known, per_area=cfg.areas(),
                                  admit=dispatch_admit.Admission(cfg).hold, age_h=cfg.batch_age_h))


def _waits_retry(records: List[dict]) -> tuple:
    """The records whose automatic retry or continued round is still due, and each member blocked on its push alone, which
    waits for a person's `dispatch recheck` in its batch: a batch waits for them."""
    return (*dispatch_retry.faulted(records), *dispatch_retry.paused(records), *dispatch_batch_run.push_blocked(records))


def _skip_stale(cfg: Config, records: List[dict], say: Say, notify, run: Callable, free: Callable, machine: Callable,
                admission: dispatch_admit.Admission) -> None:
    """Each item about to start that is stale, or that the trunk took since its line's date, is recorded stale and told once; the
    plan is read again after each, so its slot goes to the next item."""
    while True:
        queue = queue_of(cfg)
        entries, _ = dispatch_queue.plan(queue.items, records, cfg.max_jobs, cfg.max_open, free(), cfg.min_free_gb, dispatch_state.live,
                                         machine(cfg), cfg.batch_max, admission.hold, queue.known, queue.landed, cfg.areas(), dispatch_fold.caps(cfg),
                                         dispatch_fill_holds.read(cfg), _usage_hold(cfg), dispatch_pace.slots(cfg))
        hit = next(((e.item, why) for e in entries if e.blocker is None
                    and (why := dispatch_stale.reason(cfg, e.item, records, run) or admission.landed(e.item))), None)
        if hit is None:
            return
        records.append(dispatch_stale.skip(cfg, hit[0], hit[1], notify or notifier(cfg)))
        say(f"{hit[0].id} not started, stale: {hit[1]}")


def _settle_records(cfg: Config, records: List[dict], hub: Optional[Hub], notify, say: Say, run: Callable) -> None:
    for lost in dispatch_state.reap_lost(cfg, records):
        say(f"{lost['item']} lost: its runner died; the worktree and branch are kept")
        if notify:
            notify(f"dispatch:{lost['item']}:{lost['round']}:lost", f"{lost['item']} lost: its runner died; the worktree and branch are kept")
    sweep(cfg, records, hub, notify, say, run)
    dispatch_strand.sweep(cfg, records, hub, say, run)
    if hub is not None and dispatch_prune.due(cfg):
        dispatch_prune.apply(cfg, records, hub, say, run)


def _new(cfg: Config, item: dispatch_queue.Item, records: List[dict], batch: Optional[str] = None) -> dict:
    rec = dispatch_state.new_record(item.id, "task", item.text, item.model, item.effort, item.safety, item.area, intent=item.intent, report=item.report, docs=item.docs)
    rec["lane"] = f"{cfg.lane_name}{dispatch_state.lane_number(records)}"
    if item.key:
        rec["roadmap"] = item.key
    if item.urgent:
        rec["urgent"] = True
    if item.release:
        rec["release"] = item.release
    rec["branch"] = dispatch_state.branch_for(item.id, records)
    return dispatch_batch.enter(rec, batch or "", records)


def read_pulls(hub: Hub, records: List[dict]) -> dict:
    """The state GitHub gives each pull request of the records a sweep would read (None when it cannot be read)."""
    seen: dict = {}
    for rec in records:
        if rec["state"] not in ENDED and rec.get("pr") and rec["pr"] not in seen:
            try:
                seen[rec["pr"]] = hub.view(rec["pr"])["state"]
            except HubError:
                seen[rec["pr"]] = None
    return seen


def sweep(cfg: Config, records: List[dict], hub: Optional[Hub], notify: Optional[dispatch_run.Notify], say: Say,
          run: Callable = subprocess.run, read: Optional[dict] = None) -> None:
    """A merged or closed pull request lets its worktree go and is reported as landed, also one a job's own check or an event
    marked merged or closed; a pull request is read once however many records share it, and no branch is deleted.
    `read` is the states read earlier, outside a lock: with it the sweep makes no GitHub call, and a pull request not in it is
    left for the next sweep."""
    seen: dict = {} if read is None else dict(read)
    for rec in records:
        if rec.get("undisposed") and rec["state"] in ("merged", "closed") and notify:
            dispatch_retry.dispose(cfg, rec, rec["state"], notify, say, run, records)
        elif hub is not None and rec["state"] not in ENDED and rec.get("pr"):
            if rec["pr"] not in seen and read is not None:
                seen[rec["pr"]] = None
            if rec["pr"] not in seen:
                try:
                    seen[rec["pr"]] = hub.view(rec["pr"])["state"]
                except HubError:
                    seen[rec["pr"]] = None
            if seen[rec["pr"]] in ("MERGED", "CLOSED"):
                dispatch_retry.dispose(cfg, rec, seen[rec["pr"]].lower(), notify, say, run, records)


def _waits(rec: dict, waiting: Callable) -> str:
    """What a job's line says of waiting: the live wait with its holder when it runs, the minutes it waited once they are in the record."""
    now = waiting(rec) if rec["state"] == "running" else None
    parts = [f"waiting on {WAITING_NOW[now.kind]} {now.holder}"] if now else []
    if rec.get("wait_min"):
        parts.append("waited " + ", ".join(f"{rec['waits'][k]:g}m {WAIT_TEXT[k]}" for k in WAIT_TEXT if k in rec["waits"]))
    return "; " + "; ".join(parts) if parts else ""


def _on_ci(rec: dict) -> bool:
    """Whether the job ended at its push (dispatch.end_at_push) and its pushed head still waits on CI: no slot, not lost."""
    return bool(rec.get("ci_head")) and rec["ci_head"] == rec.get("head") and rec["state"] in ("draft", "ready")


def status(cfg: Config, say: Say, alive: Callable = dispatch_state.alive_pid, every: bool = False,
           hub: Optional[Hub] = None, run: Callable = subprocess.run, waiting: Optional[Callable] = None,
           as_json: bool = False) -> None:
    """The job lines; as_json prints one JSON array of the records those lines are about (each with age_min and restart) and
    sends what the sweep says to stderr, so stdout parses. GitHub is read before the start lock (a start waits on that lock
    only 30 s); the records are read again under it and the sweep disposes from those, so a fix round started meanwhile is in
    the records that decide whether a worktree is in use, and no write comes from the earlier read."""
    pulls = read_pulls(hub, dispatch_state.read_all(cfg.state_dir)) if hub else None
    with dispatch_state.start_lock(cfg.state_dir) if hub else contextlib.nullcontext():
        records = dispatch_state.read_all(cfg.state_dir)
        dispatch_state.reap_lost(cfg, records, alive)
        if hub:
            sweep(cfg, records, hub, None, (lambda text: print(text, file=sys.stderr)) if as_json else say, run, pulls)
    now = datetime.now().astimezone()
    waiting = waiting or dispatch_gate.reader(cfg)
    stuck = {id(r) for r in records if (r["state"] in ("blocked", "stopped", "question") or (r["state"] == "unfinished" and r.get("prepare_stale")))
             and r is dispatch_state.latest(records, r["item"])}
    orphans = {id(r) for r in records if r.get("orphan") and Path(r["orphan"]).exists()}
    due = {id(r) for r in dispatch_retry.fix_due(records)}
    on_ci = {id(r) for r in records if _on_ci(r) and r is dispatch_state.latest(records, r["item"])}
    shown = [r for r in records if every or r["state"] in ("running", "unreadable") or id(r) in stuck or id(r) in orphans
             or id(r) in due or id(r) in on_ci or (r["state"] == "waiting" and r is dispatch_state.latest(records, r["item"]))]
    if as_json:
        say(json.dumps([{**r, "age_min": int((now - datetime.fromisoformat(r["started"])).total_seconds() // 60),
                         "restart": dispatch_retry.restart_command(cfg, r) if id(r) in stuck else ""} for r in shown],
                       indent=1, sort_keys=True))
        return
    for r in shown:
        age = now - datetime.fromisoformat(r["started"])
        restart = dispatch_retry.restart_command(cfg, r) if id(r) in stuck else ""
        say(f"{r['item']} {r['kind']}{r['round']} {r['state']} {'#' + str(r['pr']) if r.get('pr') else '-'} "
            f"{int(age.total_seconds() // 60)}m" + (f" denied {r['denials']}" if r.get("denials") else "")
            + (f"; {r['context_warn']}" if r.get("context_warn") else "")
            + _waits(r, waiting)
            + (f"; {dispatch_end.WAITING_CI} {r['ci_head'][:7]}" if _on_ci(r) else "")
            + dispatch_late.pending(r)
            + (f"; {r['note']}" if r["state"] in ("unreadable", "waiting") else "")
            + (f"; readied by {r['readied_by']}" if r.get("readied_by") else "")
            + (pr_check_pass.shown(records_dir(), cfg.project, r["pr"], r.get("head"), pr_check_pass.RECORD_HEAD)
               if r.get("pr") else "")
            + (f"; {r['cap_skip']}: max_open does not count it" if r.get("cap_skip") and r.get("pr") else "")
            + (f"; orphan folder {r['orphan']}: check it, then delete it" if id(r) in orphans else "")
            + (f"; {dispatch_retry.reason(cfg, r)}" if id(r) in stuck and dispatch_retry.reason(cfg, r) else "")
            + (f"; restart: {restart}" if restart else ""))
    for line in dispatch_batch.lines(records, cfg.batch_max) + dispatch_batch_rebuild.lines(records):
        say(line)
    slots = dispatch_gate.slots_line(cfg)
    if slots:
        say(slots)
    for line in dispatch_hold.lines(cfg) + dispatch_saver.lines(cfg) + dispatch_settings.lines(cfg) + dispatch_hand_read.lines(cfg):
        say(line)
    for line in dispatch_fill_holds.lines(cfg) + dispatch_hold_text.lines(cfg) + dispatch_usage.lines(cfg) + dispatch_pace.lines(cfg):
        say(line)
    if cfg.pause_fill:
        say(f"fills paused: dispatch.pause_fill is on, so {dispatch_hold.EFFECT['fill']}")
    if quiet := dispatch_quiet.why(cfg.quiet_hours, datetime.now()):
        say(f"fills held: {quiet}; a running job's next build-slot claim waits too")
    if held := dispatch_prepare.barred(cfg):
        say(f"fills held: {held}")
    if canary := dispatch_canary.line(cfg):
        say(canary)
    say(("counts: " + dispatch_state.counts(records)) if records else "no jobs")
    if denied := dispatch_state.denial_line(records):
        say(denied)


def handle_pull(cfg: Config, number: int, say: Say, hub: Optional[Hub] = None, notify=None, popen=subprocess.Popen,
                extra: Optional[dict] = None, asked: bool = False, dry: bool = False, *, again: bool = False) -> int:
    """The event handler for a job pull request: settle it, or start its fix job; 1 when it is not a job's.
    A note for a job that still runs waits for its next round (dispatch_late); when the job ends as the note comes, the
    record is read again (again) and the note goes to the round that ended, and when it cannot be kept either way, 1.
    dry (`fix --dry-run`) says what would start and starts and writes nothing.
    extra (only, note) is a person's one round past fix_rounds. asked is `dispatch fix` itself, which takes the pull request
    of any ended job: a fix round when it has trouble or a note, else the record takes the pull request's state, and a head
    the job did not push is adopted, a rewrite too. A job a person stopped takes the fix round there and stays stopped
    otherwise. An event takes an ended job's pull request only when someone carried it on after the job's run ended short.
    A pull request no record holds is adopted only when asked and a review item holds at its head (dispatch_orphan)."""
    hub = hub or Hub(cfg.github, acts=cfg.state_dir, host=cfg.github_host)
    notify = notify or notifier(cfg)
    records = dispatch_state.read_all(cfg.state_dir)
    if not dry:
        dispatch_state.reap_lost(cfg, records)
    rec = _pull_job(cfg, hub, records, number, say, asked, dry, extra)
    if rec is None:
        return 1
    if rec["state"] == "running":
        return _running(cfg, rec, number, say, (hub, notify, popen), extra, asked, dry, again)
    spent = rec["state"] == "blocked" and dispatch_retry.retried(records, rec)
    if dry and not spent and any(r is rec for r in dispatch_retry.faulted(records)):
        say(f"#{number}: dry run: would recover the faulted job, nothing started")
        return 0
    if not spent and any(r is rec for r in dispatch_retry.faulted(records)):
        return _recover(cfg, hub, number, say, notify, popen, asked)
    reread = rec["state"] == "blocked" and not extra and dispatch_end.rereadable(rec)
    takes = asked and not reread and dispatch_own.takes(rec)
    carried = not asked and not extra and dispatch_own.carried_on(hub, rec)
    if rec["state"] in PERSONS and not (extra and rec["state"] == "blocked") and not (reread or takes or carried):
        say(f"#{number}: {rec['state']}: a person or the retry decides, no fix job"
            + (f"; `dispatch fix {number} --project {cfg.project}` takes it" if dispatch_own.takes(rec) else "")
            + (_dropped_next(cfg, records, rec, number) if rec["state"] == "dropped" else ""))
        return 0
    extra = _with_blocker(rec, extra)
    others = dispatch_end.others(hub, records, rec)
    recheck = rec["state"] == "unverified" and not (takes and dispatch_own.reads(hub, rec["pr"]))
    if dry and (reread or carried or recheck):
        say(f"#{number}: dry run: would read the pull request again, nothing started or written")
        return 0
    if reread or carried:
        return _reread(cfg, hub, rec, others, number, say, notify, asked, records, popen)
    if recheck:
        say(dispatch_run.recheck(cfg, hub, rec, records, others, notify, popen))
        return 0
    if dry and asked and dispatch_docs.not_docs_only(rec):
        say(f"#{number}: dry run: would start a fix job: {dispatch_docs.turn_to_code(rec, {})}")
        return 0
    if asked and dispatch_docs.not_docs_only(rec):
        say(dispatch_run.start_fix(cfg, hub, rec, records, dispatch_docs.turn_to_code(rec, {}), notify, popen, extra, asked))
        return 0
    changes = dispatch_end.handle(cfg, hub, rec, others, asked, dry or takes and dispatch_own.stays(rec))
    problem = changes.get("trouble") or ("held: an extra round on the note, no item holds" if extra and extra["note"] and not extra["only"] else None)
    if dry:
        say(f"#{number}: dry run: " + (f"would start a fix job: {problem}" if problem else "nothing to fix, nothing started or written"))
        return 0
    if problem:
        say(dispatch_run.start_fix(cfg, hub, rec, records, str(problem), notify, popen, extra, asked, changes.get("red_jobs")))
        return 0
    if extra:
        say(f"#{number}: nothing to fix, no extra round started")
        return 0
    if takes and dispatch_own.stays(rec) and changes.get("state") not in ("merged", "closed"):
        say(f"#{number}: nothing to fix, the stopped job stays stopped")
        return 0
    if changes:
        before = rec["state"]
        dispatch_end.update(cfg.state_dir, rec, dispatch_own.lifted(rec, changes, True) if takes else changes)
        if rec["state"] != before:
            dispatch_run.notice(cfg, rec, notify)
            dispatch_state.write(cfg.state_dir, rec)
        if changes.get("cold_wait"):
            notify(f"dispatch:{rec['item']}:{rec['round']}:cold-wait", f"{rec['item']} #{number} draft: {rec['note']}")
        dispatch_hand_read.tell_sampled(rec, changes, notify)
        say(f"#{number}: {rec['state']}" + (f" ({rec['note']})" if rec.get("note") else ""))
    else:
        say(f"#{number}: nothing to do")
    return 0


def _dropped_next(cfg: Config, records: List[dict], rec: dict, number: int) -> str:
    """For a dropped job's pull request: the retry state (queued, used or none) and the command for each choice."""
    mine = [r for r in records if r["item"] == rec["item"]]
    state = "used" if any(r.get("retry") in dispatch_state.AUTO_RETRIES for r in mine) else "queued" if rec.get("queued") else "none"
    item, proj = rec["item"], cfg.project
    return (f"; retry {state}; next: `dispatch requeue {item} --why <text> --project {proj}` runs the item again, "
            f"or close #{number} (`gh pr close {number}`), or fix by hand on {rec['branch']}")


def _reread(cfg: Config, hub: Hub, rec: dict, others: list, number: int, say: Say, notify, asked: bool = False,
            records: Optional[List[dict]] = None, popen: Callable = subprocess.Popen) -> int:
    """An ended job's pull request read again, when its block is one the pull request can lift or someone carried it on after
    the job's run ended short: with no trouble left the record takes the state the handler finds (a draft, ready, armed,
    merged or closed); otherwise it stays as it ended for a person, and no fix job starts. A rewritten head is adopted
    only when a person asked. A job blocked at the fix_rounds cap takes the one round past it from a posted hand check."""
    was = rec["state"]
    changes = dispatch_end.handle(cfg, hub, rec, others, asked)
    hand = rec.get("stop") == "fix_rounds" and not asked and changes.get("trouble")
    if hand and dispatch_hc.due(cfg, hub, rec, records or []):
        say(dispatch_run.start_fix(cfg, hub, rec, records or [], str(changes["trouble"]), notify, popen, failed=changes.get("red_jobs")))
        return 0
    if changes.get("state") not in dispatch_end.LIFTED:
        say(f"#{number}: {was}: a person decides, no fix job")
        return 0
    dispatch_end.update(cfg.state_dir, rec, dispatch_own.lifted(rec, changes))
    dispatch_run.notice(cfg, rec, notify)
    dispatch_state.write(cfg.state_dir, rec)
    say(f"#{number}: {rec['state']}, no longer {was}" + (f" ({rec['note']})" if rec.get("note") else ""))
    return 0


def _running(cfg: Config, rec: dict, number: int, say: Say, via: tuple, extra: Optional[dict], asked: bool, dry: bool,
             again: bool) -> int:
    """handle_pull on a job that still runs: a note kept for its next round; when the job ended meanwhile, handle_pull
    again on the record read anew; 1 when the note is kept neither way. via is handle_pull's hub, notify and popen."""
    noted = bool(extra and extra["note"] and not dry)
    kept = dispatch_late.add(cfg, rec, extra["note"]) if noted else ""
    if kept or not noted:
        say(f"#{number}: its job is still running" + (f"; {kept}" if kept else ""))
        return 0
    if not again:
        # trap: the job ended between the read and the add, so the record is read again and the note goes to the round
        return handle_pull(cfg, number, say, *via, extra, asked, dry, again=True)
    say(f"#{number}: the note was not kept: its job ended as the note came; run the command again")
    return 1


def _pull_job(cfg: Config, hub: Hub, records: List[dict], number: int, say: Say, asked: bool, dry: bool,
              extra: Optional[dict] = None) -> Optional[dict]:
    """The record that holds this pull request, or with `dispatch fix` the one that adopts it (dispatch_orphan); else None,
    the line saying why said. A round pr-watch's stale fix asks for (its note's `by`) is adopted on that note when no
    review item holds."""
    rec = dispatch_state.for_pr(records, number) or _unverified_task(hub, records, number) or _branch_job(cfg, hub, records, number)
    if rec is None and asked:
        stale = extra and extra.get("by") == dispatch_orphan.STALE_BY
        rec = dispatch_orphan.adopt(cfg, hub, records, number, write=not dry, cause=extra["note"] if stale else None)
        if isinstance(rec, str):
            say(rec)
            return None
        if rec is not None:
            records.append(rec)
    if rec is None:
        say(f"#{number} is not a dispatcher job's pull request" + (", and no review item holds at its head" if asked else ""))
    return rec


def _branch_job(cfg: Config, hub: Hub, records: List[dict], number: int) -> Optional[dict]:
    """The ended job whose branch this open pull request is on, when no record holds the number: its newest record takes it."""
    try:
        pull = hub.view(number)
    except HubError:
        return None
    rec = dispatch_own.by_branch(cfg, hub, records, pull["branch"])
    return rec if rec and rec["pr"] == number else None


def _with_blocker(rec: dict, extra: Optional[dict]) -> Optional[dict]:
    """An extra round on a blocked job with no note and no named item carries the job's own blocker as its brief, except a fix_rounds stop, which the held items already state."""
    if extra and rec["state"] == "blocked" and rec.get("note") and rec.get("stop") != "fix_rounds" \
            and not extra["note"] and not extra["only"]:
        return {**extra, "note": f"the job ended blocked: {rec['note']}"}
    return extra


def _recover(cfg: Config, hub: Hub, number: int, say: Say, notify, popen: Callable, asked: bool = False) -> int:
    """A lost, failed or transiently blocked job at an event for its pull request: its one automatic retry, under the start lock.
    An event obeys the fill hold (`dispatch hold-fill`) as the scheduled, webhook and exit fills do: it starts and pushes
    nothing, but still settles the job's own record when its pull request is merged or closed. `dispatch fix` by hand (asked)
    does not obey the hold."""
    stopped = stop_writes.reason(project=cfg.project, repo=cfg.github)
    why = stopped or (None if asked else dispatch_hold.fill_paused(cfg))
    if why:
        if not stopped:
            with dispatch_state.start_lock(cfg.state_dir):
                if dispatch_retry.settle_pull(cfg, hub, dispatch_state.read_all(cfg.state_dir), number, notify, say):
                    return 0
        say(f"#{number}: no retry: {why}")
        return 0
    with dispatch_state.start_lock(cfg.state_dir):
        dispatch_retry.retry_all(cfg, hub, dispatch_state.read_all(cfg.state_dir), notify, say, popen)
    return 0


def _unverified_task(hub: Hub, records: List[dict], number: int) -> Optional[dict]:
    """The unverified task job with no pull request on record whose branch has this pull request on GitHub."""
    for rec in records:
        if rec["state"] == "unverified" and not rec.get("pr"):
            try:
                if number in hub.for_branch(rec["branch"]):
                    rec["pr"] = number
                    return rec
            except HubError:
                continue
    return None


def hold_command(cfg: Config, kind: str, verb: Optional[str], why: str, say: Say) -> None:
    """`hold-<kind> on|off|status` for one project, with the live settle and disarm calls."""
    dispatch_hold.command(cfg, kind, verb, why, say, lambda number: handle_pull(cfg, number, say),
                          lambda: dispatch_end.disarm_held(cfg, Hub(cfg.github, acts=cfg.state_dir, host=cfg.github_host), say))


def note_of(text: Optional[str], path: Optional[str]) -> str:
    """The fix note of --note or --note-file, stripped; refused over the note limit, with both given, and while it holds a
    safety read draft's DRAFT line, which only a person's edit deletes."""
    if text and path:
        raise DispatchError("give --note or --note-file, not both")
    note = (Path(path).read_text(encoding="utf-8") if path else text or "").strip()
    if dispatch_safety_read.MARK in note:
        raise DispatchError("the note is a safety read's draft with its DRAFT line still in it: a person edits it and "
                            "deletes that line before it is sent")
    if len(note) > brief_pr.NOTE_LIMIT:
        raise DispatchError(f"the note is {len(note)} characters, over the limit of {brief_pr.NOTE_LIMIT}: "
                            "shorten it, or put the rest in a pull request comment")
    return note


def stop_all_command(args: argparse.Namespace, say: Say = print) -> int:
    """`dispatch stop --all [--project P] --why TEXT [--dry-run]`: every running job of P, or of each project with a dispatch
    block when no --project is given."""
    from tasks import services_install
    names = [args.project] if args.project else services_install.dispatch_projects()
    return dispatch_stop.stop_all(names, dispatch_config.load, args.why or "", say, args.dry_run)


def fix_command(cfg: Config, args: argparse.Namespace, say: Say) -> int:
    """`dispatch fix N [--extra-round [--only ...]] [--note ...]`: the pull request handled once by hand."""
    if args.only and not args.extra_round:
        raise DispatchError("--only goes with --extra-round")
    note = note_of(args.note, getattr(args, "note_file", None))
    extra = {"only": args.only, "note": note} if args.extra_round or note else None
    return handle_pull(cfg, int(args.target), say, extra=extra, asked=True, dry=args.dry_run)


def nightly_command(cfg: Config, args: argparse.Namespace, say: Say) -> None:
    """`dispatch nightly`: with --send, each merge or end left unsettled on the roadmap settled again first; then the report,
    and in a new ISO week the project's check candidates when its check_candidates.weekly is on."""
    stamp = datetime.now().astimezone()
    hub = Hub(cfg.github, acts=cfg.state_dir, host=cfg.github_host)
    if args.send:
        for row in dispatch_source.retry(cfg, dispatch_state.read_all(cfg.state_dir), hub):
            say(f"settled again: {row}")
    dispatch_nightly.report(cfg, say, notifier(cfg) if args.send else None, args.hours, hub, args.log,
                            stamp, capacity.live_day(cfg, stamp, args.hours), roadmap_stale.lines(cfg.project, hub))
    dispatch_nightly.sweep_notes(cfg.project, stamp, say)
    from agent_tools import check_candidates

    check_candidates.weekly(cfg, notifier(cfg) if args.send else None, stamp, say)


def command(args: argparse.Namespace, say: Say = print) -> int:
    try:
        if getattr(args, "value", None) is not None and args.action != "set":
            raise DispatchError(f"dispatch {args.action} takes no second word ({args.value!r}); only `dispatch set <key> <JSON value>` does")
        if getattr(args, "dry_run", False) and args.action not in DRY_RUN_ACTIONS and not (args.action == "stop" and getattr(args, "all", False)):
            print(f"dispatch {args.action}: --dry-run is not honored here and nothing was run; it goes with {DRY_RUN_NAMES}", file=sys.stderr)
            return 2
        if args.action == "stop" and getattr(args, "all", False):
            return stop_all_command(args, say)
        if not args.project:
            print("dispatch: --project is required (only stop --all runs without it, over every project)", file=sys.stderr)
            return 2
        cfg = dispatch_config.load(args.project)
        dispatch_env.apply(cfg)
        if args.action == "plan":
            records = dispatch_state.read_all(cfg.state_dir)
            show_plan(cfg, records, say, dispatch_job.free_gb(), admit=dispatch_admit.Admission(cfg, Hub(cfg.github, acts=cfg.state_dir, host=cfg.github_host)).hold)
        elif args.action == "fill":
            fill(cfg, say, args.dry_run, hub=Hub(cfg.github, acts=cfg.state_dir, host=cfg.github_host), notify=notifier(cfg), scheduled=args.scheduled)
        elif args.action == "status":
            status(cfg, say, every=args.all, hub=Hub(cfg.github, acts=cfg.state_dir, host=cfg.github_host), as_json=args.json)
        elif args.action == "fix":
            return fix_command(cfg, args, say)
        elif args.action in ("safety-read", "read-list", *dispatch_hand_read.ACTIONS):
            return read_command(cfg, args, say)
        elif args.action == "resume":
            say(dispatch_retry.resume(cfg, args.target or "", dispatch_state.read_all(cfg.state_dir), note=note_of(args.note, args.note_file)))
        elif args.action == "answer":
            say(dispatch_retry.answer(cfg, args.target or "", args.text or "", dispatch_state.read_all(cfg.state_dir)))
        elif args.action == "recheck":
            line = dispatch_batch_run.by_hand(cfg, args.target or "", subprocess.run, dispatch_run._pushed)
            if line is None:
                raise DispatchError(f"no job record for {args.target!r}")
            say(line)
        elif args.action == "mark":
            dispatch_mark.mark(cfg, args.target or "", args.mark_as, args.why or "", args.clear, say)
        elif args.action == "m68":
            dispatch_m68.report(cfg, say, args.since, args.log, Hub(cfg.github, acts=cfg.state_dir, host=cfg.github_host))
        elif args.action == "nightly":
            nightly_command(cfg, args, say)
        elif args.action in ("hold-arm", "hold-fill"):
            hold_command(cfg, args.action[5:], args.target, args.why or "", say)
        elif args.action == "pace":
            dispatch_pace.command(cfg, say)
        elif args.action == "saver":
            dispatch_saver.command(cfg, args.target, args.until, args.why or "", say, guard=dispatch_settings.guard)
        elif args.action in dispatch_settings.ACTIONS:
            return dispatch_settings.command(cfg, args.action, args.target, args.value, args.why or "", say)
        elif args.action == "hold-text":
            dispatch_hold_text.command(cfg, args.target or "", args.body_file, args.title, say)
        elif args.action == "drop":
            dispatch_drop.drop(cfg, args.target or "", args.why or "", say, Hub(cfg.github, acts=cfg.state_dir, host=cfg.github_host), args.dry_run, args.close)
        elif args.action == "requeue":
            dispatch_requeue.requeue(cfg, args.target or "", args.why or "", say, args.dry_run)
        elif args.action == "stop":
            dispatch_stop.stop(cfg, args.target or "", args.why or "", say)
        elif args.action == "prune":
            hub = Hub(cfg.github, acts=cfg.state_dir, host=cfg.github_host)
            records = dispatch_state.read_all(cfg.state_dir)
            if args.apply:
                dispatch_prune.apply(cfg, records, hub, say)
            else:
                dispatch_prune.report(dispatch_prune.plan(cfg, records, hub), say)
        elif args.action == "resume-lost":
            return dispatch_resume.command(cfg, say, args.install, apply=args.apply, os_name=args.os)
        elif args.action == "pre-read":
            return pre_read(cfg, int(args.target or 0), say, args.dry_run)
        elif args.action == "built-on":
            return dispatch_built_on.command(cfg, args.target or "", say)
        elif args.action == "canary":
            return 0 if dispatch_canary.run_canary(cfg, load_project(cfg.project))["state"] == "passed" else 1
        else:
            return _runner(cfg, args.target)
    except (DispatchError, ProjectError, followups.FollowupsError, dispatch_job.JobError, HubError, OSError,
            TimeoutError, ValueError) as exc:
        print(f"dispatch: {exc}", file=sys.stderr)
        return 1
    return 0


def _runner(cfg: Config, item_id: Optional[str]) -> int:
    records = dispatch_state.read_all(cfg.state_dir)
    rec = dispatch_state.latest(records, item_id or "")
    if rec is None or rec["state"] != "running":
        raise DispatchError(f"no running job record for {item_id!r}: `job` is started by `fill`, not by hand")
    dispatch_run.claim(cfg, rec)
    dispatch_stop.honor(cfg, rec)
    contain = (lambda proc: None)
    if sys.platform == "win32":
        from tasks.job_object import KillOnClose
        contain = KillOnClose().assign
    hub = Hub(cfg.github, acts=cfg.state_dir, host=cfg.github_host)
    notify = notifier(cfg)

    def next_item() -> None:
        if dispatch_hold.fill_paused(cfg):
            return
        try:
            fill(cfg, lambda text: None, hub=hub, notify=notify)
        except followups.FollowupsError as exc:
            print(f"dispatch: the next item did not start: {exc}", file=sys.stderr)

    done = dispatch_run.run_job(cfg, load_project(cfg.project), rec, hub, notify, contain=contain, fill=next_item)
    if isinstance(done, dict):
        if not cfg.one_list:
            dispatch_preread.post(cfg, done, lambda note: pre_fix(cfg, done["pr"], note, hub, notify), notify)
        line = dispatch_hand_read.after_round(cfg, done, notify)
        if line:
            print(f"dispatch: {line}", file=sys.stderr)
        if cfg.one_list and done.get("pr"):
            dispatch_list_check.tell(done, notify)
            said = list_post(cfg, done["pr"], lambda text: None, hub, notify, subprocess.Popen)
            if said:
                print(f"dispatch: #{done['pr']}: {said}", file=sys.stderr)
    return 0


def list_post(cfg: Config, number: int, say: Say, hub: Optional[Hub] = None, notify=None, popen: Callable = subprocess.Popen,
              tell_fix: Optional[Callable[[str], str]] = None) -> Optional[str]:
    """The head's one list of a job pull request sent as a fix round's note once every read due at it has ended
    (dispatch_one_list.post; behind dispatch.one_list), the line it said, or None. The head is checked live through `hub`."""
    if not cfg.one_list:
        return None
    rec = dispatch_state.for_pr(dispatch_state.read_all(cfg.state_dir), number)
    if rec is None or rec["state"] == "running" or not rec.get("head"):
        return None
    hub = hub or Hub(cfg.github, acts=cfg.state_dir, host=cfg.github_host)
    return dispatch_one_list.post(cfg, rec, tell_fix or (lambda note: pre_fix(cfg, number, note, hub, notify, popen, by=dispatch_cause.LIST_BY)),
                                  notify or notifier(cfg), lambda: hub.view(number)["head"])


def read_command(cfg: Config, args: argparse.Namespace, say: Say) -> int:
    """`safety-read`, `read-list` and the hand-read actions; after a read that ends (not a dry run), the head's list is sent
    if that read was the last one due (behind dispatch.one_list)."""
    number = int(args.target or 0)
    if args.action == "read-list":
        return dispatch_one_list.command(cfg, number, args.head, say)
    if args.action == "safety-read":
        code = dispatch_safety_read.command(cfg, number, args.head, args.checklist, args.dry_run, say,
                                            notify=None if args.dry_run else notifier(cfg))
        ended = not args.dry_run
    else:
        code = dispatch_hand_read.command(cfg, args.action, number, args.head, say, args.findings_file, args.cost_usd, args.labels,
                                          notifier(cfg), finding=args.finding, why=args.why or "")
        ended = args.action in ("hand-read", "hand-read-record") and number > 0
    if ended:
        _say_list(cfg, number, say)
    return code


def _say_list(cfg: Config, number: int, say: Say) -> None:
    """After a command that ends a read: the list sent, if that read was the last one due (behind dispatch.one_list)."""
    said = list_post(cfg, number, say)
    if said:
        say(f"#{number}: {said}")


def pre_fix(cfg: Config, number: int, note: str, hub: Optional[Hub] = None, notify=None, popen: Callable = subprocess.Popen,
            by: str = dispatch_preread.BY) -> str:
    """`dispatch fix <pr> --note <the pre-read's findings, or the ready check's errors>`, its round marked started_by by
    (pre-read, or ready-check); what it said.
    DispatchError with those words when handle_pull returns 1 (the note was not kept, or the pull request is not a job's)
    or the note was refused (a cap, a moved round: no round started, the start gate did not keep it and no running job
    holds it), so the send is kept as not posted."""
    said: List[str] = []
    code = handle_pull(cfg, number, said.append, hub, notify, popen,
                       extra={"only": [], "note": note, "by": by}, asked=True)
    if code or not dispatch_late.taken("; ".join(said)):
        raise DispatchError("; ".join(said) or f"#{number}: dispatch fix --note returned {code}")
    return "; ".join(said)


def pre_read(cfg: Config, number: int, say: Say, dry: bool = False, run: Callable = subprocess.run,
             client: Optional[dispatch_preread.Client] = None, fix: Optional[Callable[[str], str]] = None,
             tell: Optional[Callable[[str, str], str]] = None) -> int:
    """`dispatch pre-read <pr>`: the pull request's newest job round read again by hand at its head in its worktree, whatever
    pre_read.on says; the record and the fix note (on a safety job, the line to report_to) as at a round's end. Findings
    kept at the record's head and not posted yet (a send that failed) are sent again with no new read. dry reads and
    prints the note, writes and posts nothing."""
    if cfg.pre_read is None:
        raise DispatchError(f"project {cfg.project!r}: dispatch.pre_read is not set, so no model is named for the read")
    rec = dispatch_state.for_pr(dispatch_state.read_all(cfg.state_dir), number)
    if rec is None or rec["state"] == "running" or not rec.get("head") or not rec.get("worktree"):
        say(f"#{number}: no ended job round with a head and a worktree holds it, nothing read")
        return 1
    def send() -> Optional[str]:
        if cfg.one_list:
            return list_post(cfg, number, say, None, tell, tell_fix=fix)
        return dispatch_preread.post(cfg, rec, fix or (lambda note: pre_fix(cfg, number, note)), tell or notifier(cfg))
    old = rec.get("pre_read") or {}
    if (not dry and not cfg.one_list and old.get("state") == dispatch_preread.FINDINGS and old.get("head") == rec["head"]
            and "posted" not in old):
        said = send()
        say(f"#{number}: the findings kept at {rec['head'][:7]} sent again, no new read: "
            + (said or "nothing sent: the pull request is not open or another send holds them"))
        return 0 if said and not said.startswith("not posted") else 1
    got = dispatch_preread.read(cfg, rec, number, rec["head"], Path(rec["worktree"]), run, client)
    say(f"#{number}: pre-read {got['note']}, ${got['cost']:.2f}")
    if dry:
        if got["state"] == dispatch_preread.FINDINGS:
            say(dispatch_preread.note(got["findings"], got["model"], got["head"]))
        return 0
    if dispatch_preread.keep(cfg, rec, got) is None:
        say(f"#{number}: the job record is gone (requeued?), the read is not kept and nothing is sent")
        return 1
    said = send()
    if said:
        say(f"#{number}: {said}")
    return 0
