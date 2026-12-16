"""A pull request read's route record (ADR-0112): its diff class, the readers and the model it gets today; git through the project, no network."""

from typing import List, Optional, Tuple

from tasks import pr_moves, route_rules, router
from tasks.board import Board
from tasks.projects import Project, ProjectError

ANY_READER = "any"
NO_READER = "none"
UNCLASSIFIED = "unclassified"


def reader_of(proj: Project, sides: Optional[Tuple[Tuple[str, ...], ...]], read: bool = True) -> str:
    """The worker patterns a read goes to today: each side's of a pair joined by +, the
    pool's name prefix with a pool, else any worker; none when no read is posted."""
    if not read:
        return NO_READER
    if sides:
        return "+".join(",".join(side) for side in sides)
    return f"{proj.pool_workers}*" if proj.pool_workers else ANY_READER


def model_of(board: Board, proj: Project, changed: List[str], labels: List[str],
             read: bool = True) -> Optional[str]:
    """The model the pool picks for a read of the change (side A of a pair, the only side of
    a single read), or None with no readable pool or no read."""
    if not read:
        return None
    from tasks import pool_budget, worker_pool
    try:
        spec = pool_budget.pool_spec(board, proj.name)
    except ProjectError:
        return None
    return worker_pool.choose_model(changed, labels, spec)


def route(board: Board, proj: Project, text: str, changed: List[str], lines: int, files: int,
          labels: List[str], sides: Optional[Tuple[Tuple[str, ...], ...]] = None,
          read: bool = True) -> dict:
    """{class, reader, model} of a change from its diff text: what the router will choose
    from, and what the fixed choice is now; reader none and no model when no read is posted;
    router, the shadow pick beside it, only for a project that sets the router to shadow."""
    facts = route_rules.Facts(tuple(changed), lines, files, pr_moves.share(proj, text),
                              tuple(labels))
    out = {"class": route_rules.classify(proj.route or route_rules.default(), facts),
           "reader": reader_of(proj, sides, read),
           "model": model_of(board, proj, changed, labels, read)}
    if proj.router and proj.router.mode == "shadow":
        out["router"] = _shadow(board, proj, out, changed)
    return out


def _shadow(board: Board, proj: Project, now: dict, changed: List[str]) -> dict:
    """The router's pick beside the fixed choice in shadow mode; nothing it finds reaches the choice."""
    pool = f"{proj.pool_workers}*" if proj.pool_workers else None
    today = router.label_of(now["reader"], pool, now["model"])
    table = router.load_table(router.table_path(board.dir.parent, proj.name))
    try:
        return router.shadow(table, proj.router, now["class"], today, changed)
    except (KeyError, TypeError, ValueError):
        return {"mode": proj.router.mode, "reader": today, "today": today, "why": "table unreadable"}


def of_head(board: Board, proj: Project, base_ref: str, head: str, labels: List[str],
            sides: Optional[Tuple[Tuple[str, ...], ...]] = None, read: bool = True) -> dict:
    """route() of the change from the merge base of base_ref and head to head, read from
    the clone; class unclassified when git cannot show it."""
    try:
        base = proj.git("merge-base", proj.resolve(base_ref), head).strip()
        text, changed, lines, files = proj.diff(base, head)
    except ProjectError:
        return {"class": UNCLASSIFIED, "reader": reader_of(proj, sides, read), "model": None}
    return route(board, proj, text, changed, lines, files, labels, sides, read)
