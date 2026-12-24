"""The mode a pull request's label gives pr-watch (ADR-0129): check, threads_only or drive; GitHub only through pr_github's client, reads only."""

import json
from pathlib import Path
from typing import Dict, Optional

from tasks import pr_pair, pr_ready, pr_reread, pr_review, text_release
from tasks.board import CLAIMED, FAILED, OPEN, WITHDRAWN, Board
from tasks.pr_github import GitHub
from tasks.projects import Project, ProjectError

CHECK, THREADS_ONLY, DRIVE = "check", "threads_only", "drive"


def mode_of(proj: Project, labels: list) -> str:
    """The pull request's mode: drive with no mode label or only the drive label, the one mode
    a single mode label names, and check for two different mode labels."""
    names = {name.casefold(): mode for mode, name in proj.pr_modes}
    found = {names[label.casefold()] for label in labels if label.casefold() in names}
    if not found:
        return DRIVE
    mode = next(iter(found))
    return mode if len(found) == 1 and mode in (CHECK, THREADS_ONLY, DRIVE) else CHECK


def checks_path(board: Board) -> Path:
    return board.dir.parent / "pr_checks.json"


def _would(board: Board, proj: Project, gh: GitHub, pull: dict, held: Dict[int, str],
           drafts: bool) -> str:
    number, head = pull["number"], pull["head"]
    if number in held:
        return f"do nothing, held ({held[number]})"
    if pr_ready.skips(proj, pull, drafts):
        return "do nothing, a draft"
    path = pr_review.record_path(board, proj.github, number, head)
    if not path.is_file():
        try:
            proj.resolve(head)
        except ProjectError:
            return f"do nothing, {head[:12]} is not in the clone"
        return f"submit a read at {head[:12]}"
    record = json.loads(path.read_text(encoding="utf-8"))
    review = record["review"]
    if review:
        new = (pr_reread._new_replies(gh, number, record)
               if review["event"] in (pr_review.COMMENT, pr_review.REQUEST_CHANGES) else [])
        return (f"submit a re-read for {len(new)} new replies" if new
                else f"do nothing, {review['event']} stands at {head[:12]}")
    view = pr_pair.view(board, proj, record)
    if view["state"] in (OPEN, CLAIMED):
        return f"do nothing, read {record['task_id']} is {view['state']}"
    if view["state"] in (FAILED, WITHDRAWN):
        return f"replace or stop the read {record['task_id']} ({view['state']})"
    event, _ = pr_review.decide(view)
    return f"post {event} at {head[:12]}, before the verification and the checks"


def check(board: Board, proj: Project, gh: GitHub, pull: dict, held: Dict[int, str],
          drafts: bool) -> str:
    """The step of a pull request in check mode: what drive would do next, kept in
    pr_checks.json and returned, with no post to GitHub and no write to the board."""
    would = _would(board, proj, gh, pull, held, drafts)
    path = checks_path(board)
    data = json.loads(path.read_text(encoding="utf-8")) if path.is_file() else {}
    entry = {"head": pull["head"], "would": would}
    if data.get(proj.name, {}).get(str(pull["number"])) != entry:
        data.setdefault(proj.name, {})[str(pull["number"])] = entry
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(data, indent=2, ensure_ascii=False), encoding="utf-8")
    return f"check: would {would}; nothing posted"


def threads(board: Board, proj: Project, gh: GitHub, pull: dict, held: Dict[int, str],
            drafts: bool) -> str:
    """The step of a pull request in threads-only mode: the author's replies to a standing
    COMMENT or REQUEST_CHANGES answered as drive does, a held review a person released posted as
    drive posts it, and no read of a head, no dismissal and no other post."""
    number, head = pull["number"], pull["head"]
    if number in held:
        return f"held: {held[number]}"
    if pr_ready.skips(proj, pull, drafts):
        return "skipped: a draft"
    path = pr_review.record_path(board, proj.github, number, head)
    record: Optional[dict] = json.loads(path.read_text(encoding="utf-8")) if path.is_file() else None
    if not record or not record["review"]:
        return f"threads-only: no review stands at {head[:12]}, so no thread to answer"
    if pr_review.text_held(record):
        try:
            return text_release.step(board, proj, gh, number, head, path, record)
        except pr_review.Attributed as exc:
            return f"threads-only: the released review is not posted: {exc}"
    return pr_reread.step(board, proj, gh, number, path, record) or (
        f"threads-only: no new reply at {head[:12]}")
