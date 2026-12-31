"""Pull request labels that ask pr-watch for a read or a hold (ADR-0101); GitHub only through pr_github's client."""

import json
from functools import partial
from pathlib import Path
from typing import Callable, Dict, List, Optional

from tasks import post_text, pr_ready, pr_reapprove, pr_review
from tasks.board import Board, TaskError
from tasks.pr_github import GitHub
from tasks.projects import PR_LABEL_ACTIONS, Project, ProjectError

CLOSED = "closed"
CLOSED_TEXT = "the pull request is closed, so nothing was done"
Hold = Callable[[Board, str, int, Optional[str]], Dict[int, str]]


def marks_path(board: Board) -> Path:
    return board.dir.parent / "pr_labels.json"


def _marks(board: Board) -> dict:
    path = marks_path(board)
    return json.loads(path.read_text(encoding="utf-8")) if path.is_file() else {}


def _store(board: Board, data: dict) -> None:
    path = marks_path(board)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data, indent=2, ensure_ascii=False), encoding="utf-8")


def _answer(board: Board, proj: Project, gh: GitHub, number: int, action: str, name: str,
            head: str, act: Callable[[], str]) -> str:
    """Acts once, comments once and takes the label off, keeping what was done in
    pr_labels.json until the label is gone, so a pass cut short at any point
    finishes the answer instead of repeating the act."""
    key = f"{number}:{action}"
    data = _marks(board)
    mark = data.get(proj.name, {}).get(key)
    if not mark or mark["head"] != head:
        mark = {"head": head, "text": act(), "commented": False}
        data.setdefault(proj.name, {})[key] = mark
        _store(board, data)
    if not mark["commented"]:
        where = "" if head == CLOSED else f" at {head[:12]}"
        text = f"pr-watch, label `{name}`{where}: {mark['text']}"
        post_text.check(f"the comment answering label {name}", text)
        gh.comment(number, text)
        post_text.sent(text)
        mark["commented"] = True
        _store(board, data)
    gh.remove_label(number, name)
    del data[proj.name][key]
    _store(board, data)
    return f"label {name}: {mark['text']}"


def _reread(board: Board, proj: Project, gh: GitHub, pull: dict, held: Dict[int, str],
            drafts: bool, full: bool) -> str:
    number, head = pull["number"], pull["head"]
    if number in held:
        return f"no read: held ({held[number]}); release it first"
    if pr_ready.skips(proj, pull, drafts):
        return "no read: a draft, which pr-watch skips"
    try:
        proj.resolve(head)
    except ProjectError:
        return f"no read: {head[:12]} is not in the clone"
    exists = pr_review.record_path(board, proj.github, number, head).is_file()
    since = None if full else pr_reapprove.delta_since_approval(board, proj, number, pull)
    try:
        record = pr_review.submit(board, proj.name, number, gh, fresh=exists, full=full,
                                  since=since, asked=True)
    except pr_review.NotReplaced as exc:
        return f"no read: {exc}"
    if record["task_id"] is None:
        return "posted a COMMENT, the change is over the review cap"
    return f"submitted read {record['task_id']} ({record['read']})"


def _act(board: Board, proj: Project, gh: GitHub, pull: dict, action: str, name: str,
         held: Dict[int, str], drafts: bool, hold: Hold, reads: bool = True) -> str:
    number = pull["number"]
    names = dict(proj.pr_labels)
    if action == "release":
        was = held.get(number)
        if was and not was.startswith("label "):
            return f"held by hand ({was}), a label cannot release it"
        held.clear()
        held.update(hold(board, proj.name, number, None))
        return f"released the hold ({was})" if was else "no hold was set"
    if action == "hold":
        if number in held:
            return f"already held ({held[number]})"
        held.clear()
        held.update(hold(board, proj.name, number, f"label {name}"))
        lift = f"; label {names['release']} lifts it" if "release" in names else ""
        return f"held, so pr-watch leaves it alone{lift}"
    if not reads:
        return "no read: this pull request's mode asks for no new read"
    return _reread(board, proj, gh, pull, held, drafts, action == "reread_full")


def handle(board: Board, proj: Project, gh: GitHub, pull: dict, held: Dict[int, str],
           drafts: bool, hold: Hold, reads: bool = True) -> str:
    """The pass's suffix for the configured labels on an open pull request: each is
    answered (release, hold, reread, reread_full, in that order, so a hold set
    here stops a read asked in the same pass), commented on and taken off; with no reads,
    a read label is refused with that reason."""
    names = dict(proj.pr_labels)
    waiting = [n for n in names.values() if n in pull["labels"]]
    if waiting and post_text.TEXT in held.get(pull["number"], ""):
        return f"; labels {', '.join(waiting)} wait: a held text holds every comment until a person releases it"
    out = []
    for action in PR_LABEL_ACTIONS:
        name = names.get(action)
        if name and name in pull["labels"]:
            try:
                out.append(_answer(board, proj, gh, pull["number"], action, name, pull["head"],
                                   partial(_act, board, proj, gh, pull, action, name, held,
                                           drafts, hold, reads)))
            except TaskError as exc:
                out.append(f"label {name} error: {exc}")
    return "".join(f"; {line}" for line in out)


def closed(board: Board, proj: Project, gh: GitHub) -> List[str]:
    """Takes each configured label off the closed and merged pull requests that
    still carry it, with one comment on each; a comment the text check holds is
    recorded (post_text) and its label stays on."""
    out = []
    for action, name in proj.pr_labels:
        for number in gh.closed_labeled(name):
            try:
                line = _answer(board, proj, gh, number, action, name, CLOSED,
                               partial(str, CLOSED_TEXT))
            except post_text.TextHeld as exc:
                post_text.record(board.dir.parent, proj.name, number, CLOSED, exc)
                line = post_text.reason(exc)
            out.append(f"#{number} {line}")
    return out
