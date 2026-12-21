"""The independent cold read of a safety pull request, counted only from pr-watch's own record at the head and the pool ledger, never from the body."""

import fnmatch
import json
from typing import List, NamedTuple, Optional

from agent_tools import review
from tasks import pool_budget, pr_pair, pr_review
from tasks.board import DONE, Board
from tasks.dispatch_config import Config
from tasks.dispatch_hub import Pull
from tasks.projects import STDIO, load_project, worker_matches

READ_ERRORS = (OSError, ValueError, KeyError, TypeError, review.ReviewError)


class Evidence(NamedTuple):
    head: str
    labels: List[str]
    read: str
    event: Optional[str]
    clean_draft: bool
    done: bool
    in_part: List[str]
    worker: Optional[str]
    model: Optional[str]
    pool: Optional[str]
    shadow: List[str]
    for_owner: int


class Verdict(NamedTuple):
    line: Optional[str]
    gap: Optional[str]
    waiting: bool
    reader: Optional[str] = None


def evidence(cfg: Config, pull: Pull) -> Optional[Evidence]:
    """pr-watch's record at the pull request's head, its view and its ledger row; None when no record is there."""
    board = Board()
    proj = load_project(cfg.project, cfg.projects_file)
    path = pr_review.record_path(board, cfg.github, pull["number"], pull["head"])
    if not path.is_file():
        return None
    record = json.loads(path.read_text(encoding="utf-8"))
    posted = record.get("review") or {}
    view = pr_pair.view(board, proj, record)
    done = view.get("state") == DONE
    rows = pool_budget.entries(pool_budget.ledger_path(board, cfg.project))
    model = next((e.get("model") for e in rows if e.get("task_id") == record.get("task_id")), None)
    return Evidence(head=record.get("head", ""), labels=list(record.get("labels") or []), read=str(record.get("read")),
                    event=posted.get("event"), clean_draft=pr_review.draft_clean(record.get("review")), done=done,
                    in_part=pr_review._read_in_part(view) if done else [], worker=view.get("worker"), model=model,
                    pool=proj.pool_workers, shadow=list(proj.shadow_readers), for_owner=len(posted.get("for_owner") or []))


def _wait(why: str) -> Verdict:
    return Verdict(None, why, True)


def _stop(why: str) -> Verdict:
    return Verdict(None, why, False)


def judge(cfg: Config, rec: dict, pull: Pull, ev: Optional[Evidence]) -> Verdict:
    """The cold-read line the handler may write, or the named gap and whether it clears by waiting for pr-watch."""
    head = pull["head"][:7]
    if ev is None or ev.head != pull["head"]:
        return _wait(f"no pr-watch read at {head}")
    if not (cfg.safety_label and cfg.safety_label in ev.labels):
        return _stop(f"cold read at {head} was not a labeled read: ask for a full re-read")
    if ev.read != "full":
        return _stop(f"cold read at {head} was a {ev.read} read, not a full read")
    if not ev.event:
        return _wait(f"no pr-watch review posted at {head}")
    if ev.event == pr_review.REQUEST_CHANGES:
        return _stop(f"the cold read at {head} requested changes")
    if ev.event == pr_review.COMMENT and not ev.clean_draft:
        owner = f"{ev.for_owner} concerns to the owner (pr-decide)" if ev.for_owner else "its review is a comment, not a clean read"
        return _wait(f"cold read at {head}: {owner}")
    if pull["draft"] != (ev.event == pr_review.COMMENT):
        return _wait(f"no {'clean draft read' if pull['draft'] else 'approval'} posted at {head}")
    if not ev.done or ev.in_part:
        return _stop(f"cold read at {head} left {', '.join(ev.in_part) or 'the read unfinished'} unread in full")
    worker = ev.worker or ""
    if not worker or not ev.pool or not fnmatch.fnmatchcase(worker, ev.pool + "*"):
        return _stop(f"reader {worker or 'none'} at {head} is not a pool reader")
    if worker_matches(worker, STDIO) or any(worker_matches(worker, p) for p in ev.shadow):
        return _stop(f"reader {worker} at {head} is a shadow reader and never counts")
    if not ev.model:
        return _stop(f"no pool ledger row names the model of the read at {head}")
    line = (f"Cold read: pr-watch {worker} ({ev.model}), full read of every changed file at {pull['head'][:12]}, "
            f"no blocker; written by {rec['lane']} ({rec['model']})")
    return Verdict(line, None, False, f"{worker}/{ev.model}")


def check(cfg: Config, rec: dict, pull: Pull) -> Verdict:
    """The verdict on the cold read at the pull request's head; an unreadable record is a wait."""
    try:
        return judge(cfg, rec, pull, evidence(cfg, pull))
    except READ_ERRORS as exc:
        return _wait(f"the pr-watch record could not be read: {exc}")
