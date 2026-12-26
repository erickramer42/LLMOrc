"""A safety pull request's read held for the project's pool, which alone the safety gate counts (dispatch_cold)."""

from typing import List, Optional

from tasks import pr_pair
from tasks.board import DONE, Board
from tasks.pr_body import COMMENT
from tasks.projects import STDIO, Project, worker_matches


def label_of(proj: Project, labels) -> Optional[str]:
    """The project's coordination safety_label when the labels carry it and the project has a pool, else None."""
    rule = proj.coordination
    label = rule.safety_label if rule else None
    return label if proj.pool_workers and label and label in (labels or ()) else None


def hold(proj: Project, labels) -> Optional[List[str]]:
    """The worker patterns a read of a pull request with these labels is held for: the pool's, on a pull request
    carrying the project's safety label, the hold a shadow copy uses for its reader; None for any worker."""
    return [f"{proj.pool_workers}*"] if label_of(proj, labels) else None


def pool_reader(proj: Project, worker: str) -> bool:
    """Whether the safety gate counts the worker's read: a pool worker that is neither stdio nor a shadow reader."""
    return bool(worker and proj.pool_workers and worker_matches(worker, proj.pool_workers + "*")
                and not worker_matches(worker, STDIO)
                and not any(worker_matches(worker, p) for p in proj.shadow_readers))


def off_pool(board: Board, proj: Project, labels, record: dict) -> Optional[str]:
    """The worker of the head record's posted read when the safety gate never counts it: the pull request carries
    the project's safety label, the read was not held for the pool, and a worker outside the pool answered it with
    a COMMENT. None otherwise, also for a pair, for a REQUEST_CHANGES, which the author's next push reads again,
    and for an APPROVE, which stands on the pull request and is the owner's to dismiss."""
    if not label_of(proj, labels) or record.get("held_for") or record.get("pair_task") or not record.get("task_id"):
        return None
    if (record.get("review") or {}).get("event") != COMMENT:
        return None
    view = pr_pair.view(board, proj, record)
    worker = view.get("worker") or ""
    if view.get("state") != DONE or not worker or pool_reader(proj, worker):
        return None
    return worker
