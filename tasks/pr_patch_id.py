"""A rebased head whose change has the reviewed head's patch-id keeps that head's review (ADR-0095); git only through the project's clone, GitHub only through pr_github's client."""

import copy
from typing import Optional, Tuple

from tasks import pr_route, text_stand_in
from tasks.board import Board, _now
from tasks.pr_github import GitHub
from tasks.pr_review import (
    COMMENT,
    REQUEST_CHANGES,
    _save,
    pr_records,
    record_path,
)
from tasks.projects import Project, ProjectError

PATCH_ID = "patch-id"
LISTED = {REQUEST_CHANGES: "CHANGES_REQUESTED", COMMENT: "COMMENTED"}
KEPT = ("labels", "task_id", "pair_task", "group_tasks", "group_earlier", "worker", "read", "round", "review", "standing",
        "earlier", "earlier_reads", "full_read", "frozen_from", "delta_from", "earlier_findings", "concern_files",
        "hosted")


def match(board: Board, proj: Project, repo: str, number: int, head: str, main: str
          ) -> Optional[Tuple[dict, str]]:
    """The latest record of this pull request with a posted review whose head
    changes the same files with the same git patch-id --stable as head, each
    over its own merge base with the base branch, with that patch-id; None
    on any doubt, and None when that record keeps a review held for its text
    (text_stand_in), which no rebase carries: the new head runs its own route."""
    try:
        want = proj.patch_id(proj.git("merge-base", main, head).strip(), head)
    except ProjectError:
        return None
    shown = (text_stand_in.as_posted(r) for _, r in pr_records(board, repo, number))
    posted = sorted((r for r in shown if r.get("review") and r.get("base") and r["head"] != head),
                    key=lambda r: r["review"]["posted_utc"], reverse=True)
    for record in posted:
        try:
            proj.git("merge-base", "--is-ancestor", record["base"], record["head"])
            if proj.patch_id(record["base"], record["head"]) == want:
                return (record, want[0]) if not text_stand_in.held(record) else None
        except ProjectError:
            continue
    return None


def keep(board: Board, proj: Project, gh: GitHub, number: int, head: str, base: str,
         prior: dict, patch_id: str) -> Optional[dict]:
    """The record at head that holds prior's REQUEST_CHANGES or COMMENT, its
    findings and its read, with nothing posted or read again; None when GitHub
    does not list that review as standing."""
    review = prior["review"]
    listed = next((r for r in gh.reviews(number) if r.get("id") == review.get("id")), None)
    if not listed or listed.get("state") != LISTED.get(review["event"]):
        return None
    record = {"repo": proj.github, "pr": number, "head": head, "base": base,
              "created_utc": _now(),
              **{k: copy.deepcopy(prior[k]) for k in KEPT if k in prior},
              "route": pr_route.of_head(board, proj, base, head, prior.get("labels") or [],
                                        read=bool(prior.get("task_id"))),
              "carried": {"rule": PATCH_ID, "from": prior["head"], "patch_id": patch_id}}
    _save(record_path(board, proj.github, number, head), record)
    return record
