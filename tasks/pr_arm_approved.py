"""Arm on approval: pr-watch arms auto-merge on a non-safety pull request once the reviewer account's APPROVE stands at the head, every check passed and nothing holds it, so it waits for no sweep; where the project asks for a hand check (coordination.coordinator_hand_check) nothing holds it only once one stands at that head. The arm is the user's own login, as the dispatcher arms its own job pull requests, and is on the dispatcher's action record first and confirmed after, so ADR-0108 does not read it as a person's. When GitHub refuses the arm because the pull request is already clean, it merges now at the checked head instead, on the same record."""

import contextlib
import json
from typing import Callable

from tasks import (
    dispatch_acts,
    dispatch_config,
    dispatch_hand_read,
    dispatch_hold,
    dispatch_preread,
    pr_hand_check,
    pr_open_items,
    pr_review,
    pr_sweep_hold,
    stop_writes,
    text_stand_in,
)
from tasks.board import Board, TaskError, _now
from tasks.dispatch_config import Config, DispatchError, NoDispatch
from tasks.pr_github import GitHub
from tasks.projects import Project, _glob

SAFETY_LABELS = ("safety", "abi")
CLEAN = "is in clean status"
HAND_CHECK = "the project asks for a hand check (coordination.coordinator_hand_check) and none is recorded at"


class MergeUnread(TaskError):
    """gh pr merge failed or timed out and GitHub could not be read after it, so whether it merged is unknown."""


def _safety(cfg: Config, gh: GitHub, pull: dict) -> str:
    """Why the pull request counts as a safety one or may, or "" when it is none: a safety or abi label, the project's safety
    label, or a changed file matching its safety globs; files that cannot be listed may be safety."""
    labels = set(pull["labels"])
    if labels & set(SAFETY_LABELS) or (cfg.safety_label and cfg.safety_label in labels):
        return "it is a safety pull request"
    if not cfg.safety_globs:
        return ""
    files = gh.pull_files(pull["number"])
    if files is None:
        return "its changed files cannot be listed, so it may be a safety pull request"
    globs = [_glob(g) for g in cfg.safety_globs]
    if any(g.fullmatch(f) for f in files for g in globs):
        return "it changes a safety file"
    return ""


def unchecked(board: Board, proj: Project, cfg: Config, pull: dict) -> str:
    """Why a non-safety pull request is held for its hand check, or "" when none is asked for or one stands: with
    coordination.coordinator_hand_check on, an approval alone never arms or merges, so it holds until pr_hand_check.recorded
    finds a hand check at the head it has now, or the hosted hand read there counts as one (dispatch_hand_read.hand_check);
    a check at an older head does not count, so a new head holds again. Off, or with no coordination block, nothing holds."""
    rule = proj.coordination
    if not (rule and rule.coordinator_hand_check):
        return ""
    number, head = pull["number"], pull["head"]
    if pr_hand_check.recorded(board.dir.parent, proj.github, number, head):
        return ""
    read = dispatch_hand_read.hand_check(cfg, number, head)
    if read.kind == dispatch_hand_read.PASS:
        return ""
    told = f"; headless hand check: {read.why}" if read.kind == dispatch_hand_read.HOLD else ""
    return f"held: {HAND_CHECK} {head[:12]} (pr-hand-check){told}"


def pre_read_held(board: Board, proj: Project, cfg: Config, pull: dict) -> str:
    """Why a dispatcher pre-read blocker at the head, whose fix round has not run, holds the arm (dispatch_preread.state_held
    on the dispatcher's records), or ""."""
    return dispatch_preread.state_held(cfg.state_dir, board, proj.github, pull["number"], pull["head"]) or ""


def _why_not(board: Board, proj: Project, gh: GitHub, cfg: Config, pull: dict, record: dict) -> str:
    """Why this approved head is not armed, or "" when it is to be."""
    number, head = pull["number"], pull["head"]
    if pull["draft"]:
        return "a draft"
    held = pr_sweep_hold.why(board.dir.parent, proj.github, proj.name, pull) or pre_read_held(board, proj, cfg, pull)
    if held:
        return held
    held = dispatch_hold.arm_held(cfg)
    if held:
        return f"arming {held}"
    why = _safety(cfg, gh, pull)
    if why:
        return why
    held = unchecked(board, proj, cfg, pull)
    if held:
        return held
    checks = gh.checks(head, proj.unrun_cancels)
    if not checks.green:
        return checks.why(head)
    return pr_open_items.refusal(board, proj, gh, number, head)


def _arm(gh: GitHub, cfg: Config, number: int, head: str) -> None:
    """The arm on the record first, then GitHub's arm time read back onto a confirm line, which is what makes the arm the
    dispatcher's. A failed arm is confirmed when the read-back says it stands, voided when it says it does not, and left
    live and unconfirmed (unknown to a reader) when it cannot be read."""
    with dispatch_acts.arm_lock(cfg.state_dir, number):
        mark = dispatch_acts.record(cfg.state_dir, number, head, dispatch_acts.ARM)
        try:
            gh.arm(number, cfg.merge_method, head)
        except TaskError:
            with contextlib.suppress(TaskError):
                at = gh.armed_at(number)
                dispatch_acts.record(cfg.state_dir, number, head, dispatch_acts.CONFIRM if at else dispatch_acts.VOID,
                                     ref=mark, at=at)
            raise
        with contextlib.suppress(TaskError):
            at = gh.armed_at(number)
            if at:
                dispatch_acts.record(cfg.state_dir, number, head, dispatch_acts.CONFIRM, ref=mark, at=at)


def step(board: Board, proj: Project, gh: GitHub, pull: dict) -> str:
    """The pass's suffix for an approved head with no auto-merge: arms it once under the user's own login when the project has a
    dispatcher whose arm is not held, the pull request is no draft and no safety one, every check passed and no review
    item is open, recorded on the dispatcher's action record and on the head's review record so it is never armed twice;
    merges it now instead when GitHub refuses the arm as clean (_merge_now); says nothing for a project with no dispatcher, an armed pull request or a head the reviewer account does not
    approve. The hold of pr_sweep_hold (a person's, or a sweep's pull request with no hand check at its head), that of a
    dispatcher pre-read blocker whose fix round has not run (pre_read_held) and, with
    coordination.coordinator_hand_check on, the hold of every pull request with no hand check at its head (unchecked) are
    read again from the files just before the arm and before the merge, on the pull request GitHub shows then, so a hold set
    since the pass began stops them."""
    if pull.get("auto_merge"):
        return ""
    number, head = pull["number"], pull["head"]

    def still(now: dict) -> str:
        return (pr_sweep_hold.why(board.dir.parent, proj.github, proj.name, now) or pre_read_held(board, proj, cfg, now)
                or unchecked(board, proj, cfg, now))
    path = pr_review.record_path(board, proj.github, number, head)
    record = json.loads(path.read_text(encoding="utf-8")) if path.is_file() else {}
    if (record.get("review") or {}).get("event") != pr_review.APPROVE or record.get("attribution_hold") \
            or text_stand_in.held(record):
        return ""
    try:
        cfg = dispatch_config.load(proj.name, board.projects_file)
    except NoDispatch:
        return ""
    except DispatchError as exc:
        return f"; not armed: the dispatch block does not load: {exc}"
    if record.get("armed_on_approval"):
        return f"; arm: armed at {head[:12]} once already, left alone"
    try:
        why = _why_not(board, proj, gh, cfg, pull, record)
        if why:
            return f"; not armed: {why}"
        stop_writes.check("pr arm", proj.name, proj.github)
        fresh = gh.pull(number)
        if fresh["state"] != "open" or fresh["draft"] or fresh["head"] != head or fresh["auto_merge"]:
            return "; not armed: the pull request moved while it was checked"
        held = still(fresh)
        if held:
            return f"; not armed: {held}"
        _arm(gh, cfg, number, head)
    except stop_writes.WritesStopped as exc:
        return f"; not armed: writes stopped: {exc}"
    except OSError as exc:
        return f"; not armed: the arm could not be put on the dispatcher's action record: {exc}"
    except TaskError as exc:
        return _merge_now(gh, cfg, number, head, path, record, still) if CLEAN in str(exc) else f"; not armed: {exc}"
    record["armed_on_approval"] = {"utc": _now(), "head": head}
    pr_review._save(path, record)
    return f"; armed: auto-merge armed at {head[:12]} on approval"


def _merge_now(gh: GitHub, cfg: Config, number: int, head: str, path, record: dict, still: Callable[[dict], str]) -> str:
    """GitHub refused the arm because every requirement is already met (clean status) after every check above passed at
    this head, so the pull request merges now with the project's merge method, only while the head is still the one checked,
    the merge on the dispatcher's action record first like an arm. A head that moved since, or any gh error, merges
    nothing: the merge line is voided unless GitHub reads the pull request merged, and left live when it cannot be read;
    a gh error or timeout after which GitHub reads it merged is a merge."""
    refused = "GitHub refused the arm as clean"
    try:
        stop_writes.check("pr merge", cfg.project, gh.repo)
        fresh = gh.pull(number)
        if fresh["state"] != "open" or fresh["draft"] or fresh["head"] != head or fresh["auto_merge"]:
            return f"; not merged: {refused}, and the pull request moved while it was checked"
        held = still(fresh)
        if held:
            return f"; not merged: {refused}, and the pull request is {held}"
        with dispatch_acts.arm_lock(cfg.state_dir, number):
            mark = dispatch_acts.record(cfg.state_dir, number, head, dispatch_acts.MERGE)
            try:
                gh.merge(number, cfg.merge_method, head)
            except TaskError as exc:
                try:
                    landed = gh.pull(number)["merged"]
                except TaskError as unread:
                    raise MergeUnread(f"{exc}; whether it merged cannot be read ({unread}), so the merge line stays live") from None
                if not landed:
                    dispatch_acts.record(cfg.state_dir, number, head, dispatch_acts.VOID, ref=mark)
                    raise
    except stop_writes.WritesStopped as exc:
        return f"; not merged: {refused}; writes stopped: {exc}"
    except OSError as exc:
        return f"; not merged: {refused}; the merge could not be put on the dispatcher's action record: {exc}"
    except MergeUnread as exc:
        return f"; merge unread: {refused}; {exc}"
    except TaskError as exc:
        return f"; not merged: {refused}; {exc}"
    record["merged_on_approval"] = {"utc": _now(), "head": head}
    pr_review._save(path, record)
    return f"; merged: {refused}, so {head[:12]} merged now with {cfg.merge_method} on approval"
