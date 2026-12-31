"""At the low notify level, which green CI lines reach the coordinator: those whose pull request needs a hand check now (ADR-0191)."""

import json
import os
from pathlib import Path
from typing import Callable, List, Optional, Tuple

from tasks import dispatch_config, dispatch_preread, dispatch_state, notice_hold, notice_level, pr_hand_check, pr_notify
from tasks.board import Board, TaskError
from tasks.dispatch_config import DispatchError, NoDispatch
from tasks.dispatch_hub import HubError
from tasks.projects import ProjectError, projects_path

TRUNKS = ("main", "dev")
SENT, KEPT = notice_level.SENT, notice_level.KEPT
TRUNK, NO_PULL, CLOSED, MOVED, ARMED, SAFETY, JOB, READY, CHECKED, OVER = (
    "trunk", "no-pull", "closed", "not-newest", "armed", "safety", "job", "not-draft", "hand-checked", "rounds-over")
WORKING = ("running", "waiting", "held")
UNREAD = (TaskError, HubError, DispatchError, ProjectError, OSError, KeyError, TypeError, ValueError)


def low(board: Board, project: str) -> bool:
    return notice_level.level(pr_notify._entry(board, project)) == notice_level.LOW


def working(records: List[dict]) -> str:
    """Why a job still works on the pull request: a job record running, waiting or held, a fix round waiting (notes left
    for its next round, or one the start gate keeps), or a pre-read whose findings are not yet sent; "" when none."""
    for r in records:
        if r["state"] in WORKING:
            return f"its job {r['item']} round {r['round']} is {r['state']}"
        if r.get("late_notes") or r.get("fix_due"):
            return f"a fix round of {r['item']} waits"
        got = r.get("pre_read") or {}
        if got.get("state") == dispatch_preread.FINDINGS and "posted" not in got and r["state"] in dispatch_preread.OPEN:
            return f"the pre-read of {r['item']} waits to be sent"
    return ""


def facts(board: Board, project: str, github: Callable, branch: str, sha: str, pulls: Tuple[int, ...] = ()) -> Optional[dict]:
    """What the verdict reads for a green run of branch at sha: its pull request as GitHub has it, whether it is a safety one,
    what job works on it and whether a hand check is recorded at sha; None when any of it cannot be read."""
    if branch in TRUNKS:
        return {"trunk": True}
    try:
        gh = github()
        numbers = list(pulls) or [p["number"] for p in gh.commit_pulls(sha)
                                  if p.get("state") == "open" and (p.get("head") or {}).get("ref") == branch]
        if not numbers:
            return {"pull": None}
        pull = gh.pull(numbers[0])
        try:
            cfg = dispatch_config.load(project, Path(board.projects_file or projects_path()))
        except NoDispatch:
            cfg = None
        every = dispatch_state.read_all(cfg.state_dir) if cfg else []
        if any(r["state"] == "unreadable" for r in every):
            return None
        records = [r for r in dispatch_state.latest_per_item(every) if r.get("pr") == pull["number"] or r.get("branch") == branch]
        label = cfg.safety_label if cfg else None
        repo = cfg.github if cfg else gh.repo
        return {"pull": pull, "safety": any(r.get("safety") for r in records) or bool(label and label in pull["labels"]),
                "working": working(records),
                "checked": pr_hand_check.recorded(board.dir.parent, repo, pull["number"], sha)}
    except UNREAD:
        return None


def verdict(got: dict, sha: str) -> Tuple[str, str, str]:
    """(SENT or KEPT, the reason, what the sent line adds) for the facts of a green run at sha: sent for a safety pull request at
    its newest head and not armed, or a draft at that head that no job works on and no hand check is recorded at; else kept."""
    if got.get("trunk"):
        return KEPT, TRUNK, ""
    pull = got.get("pull")
    if not pull:
        return KEPT, NO_PULL, ""
    if pull.get("state") != "open":
        return KEPT, CLOSED, ""
    if pull.get("head") != sha:
        return KEPT, MOVED, ""
    if pull.get("auto_merge"):
        return KEPT, ARMED, ""
    if got.get("safety"):
        return SENT, SAFETY, f"#{pull['number']} green, a safety pull request: hand-check it"
    if got.get("working"):
        return KEPT, JOB, ""
    if not pull.get("draft"):
        return KEPT, READY, ""
    if got.get("checked"):
        return KEPT, CHECKED, ""
    return SENT, OVER, f"#{pull['number']} green, its rounds are over: hand-check it"


def pending_path(board: Board, project: str) -> Path:
    """The green lines kept while a job works on their head, sent when it ends."""
    return pr_notify.sent_path(board, project).with_name(f"{project}.green_kept.json")


def pending_lock(board: Board, project: str) -> Path:
    """The lock the webhook's judge and the dispatcher's after_end hold around each read, change and write of the pending file."""
    return pending_path(board, project).with_name(f"{project}.green_kept.lock")


def _pending(board: Board, project: str) -> List[dict]:
    try:
        got = json.loads(pending_path(board, project).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return []
    return [e for e in got if isinstance(e, dict)] if isinstance(got, list) else []


def _write(board: Board, project: str, entries: List[dict]) -> None:
    where = pending_path(board, project)
    where.parent.mkdir(parents=True, exist_ok=True)
    part = where.with_name(where.name + ".part")
    part.write_text(json.dumps(entries, indent=2), encoding="utf-8")
    os.replace(part, where)


def _kept(board: Board, project: str, key: str, why: str, text: str) -> str:
    """The kept line, under the batch's lock when the project has one, since the noted store is shared with its senders."""
    store = pr_notify.noted_path(board, project)
    if notice_level.batch_min(pr_notify._entry(board, project)) is None:
        return pr_notify._kept(board, project, store, [key], f"green-{why}", text)
    try:
        with notice_hold.locked(pr_notify.lock_path(board, project)):
            return pr_notify._kept(board, project, store, [key], f"green-{why}", text)
    except TimeoutError as exc:
        return f"notify: the line for {key} is unsent, {exc}"


def judge(board: Board, project: str, github: Callable, run: tuple, key: str, said: str) -> Tuple[Optional[str], str]:
    """(the text to send, or None when the line is kept; the pass's line when kept) for a green run's line at the low level.
    A state that cannot be read sends the line as it is; a line kept while a job works on its head waits in the pending file."""
    branch, sha = run[1], run[2]
    got = facts(board, project, github, branch, sha, tuple(run[6]) if len(run) > 6 else ())
    if got is None:
        return said, ""
    sent, why, add = verdict(got, sha)
    if sent == SENT:
        return f"{said}; {add}", ""
    if why == JOB:
        try:
            with notice_hold.locked(pending_lock(board, project)):
                entries = [e for e in _pending(board, project) if e.get("key") != key]
                _write(board, project, entries + [{"key": key, "pr": got["pull"]["number"], "branch": branch, "sha": sha,
                                                  "said": said}])
                again = facts(board, project, github, branch, sha, tuple(run[6]) if len(run) > 6 else ())
                if again is None or not again.get("working"):
                    _write(board, project, entries)
                    if again is None:
                        return said, ""
                    sent, why, add = verdict(again, sha)
                    got = again
                    if sent == SENT:
                        return f"{said}; {add}", ""
        except TimeoutError as exc:
            return None, f"notify: the line for {key} is unsent, {exc}"
    return None, _kept(board, project, key, why, f"{said} ({got.get('working') or why})")


def after_end(board: Board, project: str, github: Callable, number: int, notify: Callable[[str, str], str]) -> List[str]:
    """Sends, through notify, each green line kept while a job worked on the pull request's head, now that the job ended and
    the head needs a hand check; one whose head moved, was armed or another job took is dropped from the pending file or kept
    there, and one whose state cannot be read is sent as it is. The pass's lines; the pending file is left as it was, and the
    pass says so, while the webhook's judge holds its lock past the wait. With no line for the pull request, nothing is
    locked or written."""
    if not any(e.get("pr") == number for e in _pending(board, project)):
        return []
    try:
        with notice_hold.locked(pending_lock(board, project)):
            return _after_end(board, project, github, number, notify)
    except TimeoutError as exc:
        return [f"notify: the green lines kept for #{number} are unsent, {exc}"]


def _after_end(board: Board, project: str, github: Callable, number: int, notify: Callable[[str, str], str]) -> List[str]:
    entries = _pending(board, project)
    mine = [e for e in entries if e.get("pr") == number]
    if not mine:
        return []
    out, left = [], [e for e in entries if e.get("pr") != number]
    for e in mine:
        got = facts(board, project, github, e["branch"], e["sha"], (number,))
        sent, why, add = verdict(got, e["sha"]) if got is not None else (SENT, "", "")
        if sent == KEPT:
            if why == JOB:
                left.append(e)
            continue
        said = notify(f"{e['key']} after its job", f"{e['said']}; {add}" if add else e["said"])
        if pr_notify.unsent(said) or said.startswith("notify:"):
            left.append(e)
        if said:
            out.append(said)
    _write(board, project, left)
    return out
