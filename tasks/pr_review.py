"""Pull requests to board reads, and back as GitHub reviews, through gh only (ADR-0013)."""

import json
import os
import re
import subprocess
from pathlib import Path
from typing import Callable, Dict, Iterable, List, Optional, Tuple

from tasks import kinds
from tasks.board import DONE, FAILED, Board, TaskError, _now
from tasks.projects import Project, ProjectError, load_project

TOKEN_VAR = "LLMORC_GH_TOKEN"
APPROVE, REQUEST_CHANGES, COMMENT = "APPROVE", "REQUEST_CHANGES", "COMMENT"
QUESTION = "Pull request #{n}. Report the defects this change brings in."
MENTION = re.compile(r"@(?=[A-Za-z0-9])")


class GitHub:
    """One repository's pull requests, as the account whose token is in TOKEN_VAR."""

    def __init__(self, repo: str, token: Optional[str] = None, run=subprocess.run):
        token = os.environ.get(TOKEN_VAR, "") if token is None else token
        if not token.strip():
            raise TaskError(f"set {TOKEN_VAR} to the reviewing account's token")
        self.repo, self._token, self._run = repo, token, run

    def _api(self, path: str, method: str = "GET", body: Optional[dict] = None):
        env = {k: v for k, v in os.environ.items() if k != "GITHUB_TOKEN"}
        env["GH_TOKEN"] = self._token
        args = ["gh", "api", "-X", method, f"repos/{self.repo}/{path}"]
        data = None
        if body is not None:
            args += ["--input", "-"]
            data = json.dumps(body).encode("utf-8")
        try:
            out = self._run(args, input=data, capture_output=True, env=env, check=False)
        except OSError as exc:
            raise TaskError(f"gh could not run: {exc}") from None
        if out.returncode != 0:
            detail = (out.stderr or b"").decode("utf-8", "replace").strip()[:300]
            raise TaskError(f"gh api {method} {path} failed: {detail}")
        return json.loads((out.stdout or b"null").decode("utf-8") or "null")

    def pull(self, number: int) -> dict:
        data = self._api(f"pulls/{number}")
        return {"state": data["state"], "head": data["head"]["sha"], "base": data["base"]["sha"]}

    def post_review(self, number: int, commit: str, event: str, body: str):
        data = self._api(f"pulls/{number}/reviews", "POST",
                         {"commit_id": commit, "event": event, "body": body})
        return (data or {}).get("id")


def decide(view: dict, confirmed: Iterable[int] = ()) -> Tuple[Optional[str], str]:
    """The review event for a task's view and why, or (None, "") while it is
    unanswered. A confirmed finding is an unverified concern checked by hand."""
    if view["state"] == FAILED:
        return COMMENT, f"The read failed: {view.get('failure') or 'no reason given'}."
    if view["state"] != DONE:
        return None, ""
    result = view["result"]
    if result["blockers"]:
        return REQUEST_CHANGES, ""
    if {u["finding"] for u in result["unverified"]} - set(confirmed):
        return COMMENT, ("Not every quote could be checked against the code, "
                         "so this is not an approval.")
    if result.get("unread"):
        return COMMENT, ("The answer does not name these changed files as read: "
                         + ", ".join(result["unread"]) + ". This is not an approval.")
    if not result["concerns"] and not result.get("note", "").strip():
        return COMMENT, "Nothing in the answer shows the diff was read, so this is not an approval."
    return APPROVE, ""


def line_of(text: Optional[str], quote: str) -> Optional[int]:
    """The line where a quote starts in a file's text, or None."""
    if not text:
        return None
    at = text.find(quote)
    if at >= 0:
        return text.count("\n", 0, at) + 1
    first = next((q.strip() for q in quote.splitlines() if q.strip()), "")
    for n, line in enumerate(text.splitlines(), 1):
        if first and line.strip() == first:
            return n
    return None


def _fenced(text: str) -> str:
    runs = [len(r) for r in re.findall(r"`+", text)]
    fence = "`" * max(3, max(runs, default=0) + 1)
    return "\n".join("  " + line for line in [fence, *text.splitlines(), fence])


def _item(item: dict, show: Callable[[str], Optional[str]], with_quote: bool) -> str:
    line = line_of(show(item["file"]), item["quote"])
    where = f"{item['file']}:{line}" if line else item["file"]
    out = f"- `{where}`: {item['claim']}"
    return out + "\n\n" + _fenced(item["quote"]) if with_quote else out


def render(view: dict, event: str, why: str, show: Callable[[str], Optional[str]],
           confirmed: Iterable[Tuple[dict, str]] = ()) -> str:
    """The review's body: what was read, why, the blockers with their quotes,
    the concerns, and each unverified concern checked by hand with how."""
    diff = view.get("diff") or {}
    out = [f"Reviewed {view['commit'][:12]} against {str(diff.get('base', ''))[:12]}: "
           f"{diff.get('changed_lines')} changed lines in {diff.get('changed_files')} files."]
    if why:
        out += ["", why]
    result = view.get("result") or {}
    if result.get("blockers"):
        out += ["", "Blockers:", ""] + [_item(i, show, True) for i in result["blockers"]]
    if result.get("concerns"):
        out += ["", "Concerns:", ""] + [_item(i, show, False) for i in result["concerns"]]
    confirmed = list(confirmed)
    if confirmed:
        out += ["", "Concerns the board could not check, checked by hand at this head:", ""]
        out += [_item(i, show, False) + f" Checked: {how}" for i, how in confirmed]
    if event == APPROVE and not result.get("concerns") and not confirmed:
        out += ["", "No defects found."]
    return MENTION.sub("&#64;", "\n".join(out))


def _record_path(board: Board, repo: str, number: int, head: str) -> Path:
    name = f"{repo.replace('/', '__')}_pr{number}_{head[:12]}.json"
    return board.dir.parent / "pr_reviews" / name


def _save(path: Path, record: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(record, indent=2, ensure_ascii=False), encoding="utf-8")


def _post(gh: GitHub, proj: Project, number: int, head: str, event: str, body: str) -> dict:
    if any(p.search(body) for p in proj.deny_patterns()):
        raise TaskError(f"the review matches {proj.name}'s denylist; nothing was posted")
    review_id = gh.post_review(number, head, event, body)
    return {"event": event, "id": review_id, "posted_utc": _now(), "body": body}


def _open_pull(gh: GitHub, number: int) -> dict:
    pull = gh.pull(number)
    if pull["state"] != "open":
        raise TaskError(f"pull request #{number} is {pull['state']}")
    return pull


def _project(board: Board, name: str) -> Project:
    try:
        proj = load_project(name, board.projects_file)
    except ProjectError as exc:
        raise TaskError(str(exc)) from None
    if not proj.github:
        raise TaskError(f"project {name!r} names no github repository in projects.json")
    return proj


def submit(board: Board, project: str, number: int, gh: Optional[GitHub] = None) -> dict:
    """Posts a large_diff_read of the pull request's change at its head, or a
    COMMENT when the change is over the kind's cap."""
    proj = _project(board, project)
    gh = gh or GitHub(proj.github)
    pull = _open_pull(gh, number)
    path = _record_path(board, proj.github, number, pull["head"])
    if path.is_file():
        raise TaskError(f"#{number} at {pull['head'][:12]} already has a read: {path.name}")
    try:
        head = proj.resolve(pull["head"])
        base = proj.git("merge-base", proj.resolve(pull["base"]), head).strip()
        lines, files = proj.diff(base, head)[2:]
    except ProjectError as exc:
        raise TaskError(f"{exc}; fetch the pull request's head and base into the clone") from None
    record = {"repo": proj.github, "pr": number, "head": head, "base": base,
              "created_utc": _now(), "task_id": None, "review": None}
    if lines > kinds.MAX_DIFF_LINES or files > kinds.MAX_DIFF_FILES:
        body = (f"Not reviewed: {lines} changed lines in {files} files, over the review cap of "
                f"{kinds.MAX_DIFF_LINES} lines and {kinds.MAX_DIFF_FILES} files. "
                "Split the change to get a review.")
        record["review"] = _post(gh, proj, number, head, COMMENT, body)
    else:
        out = board.submit(kinds.LARGE_DIFF_READ, project, head,
                           {"base": base, "files": [], "question": QUESTION.format(n=number)},
                           caller=f"pr-{number}")
        record["task_id"] = out["task_id"]
    _save(path, record)
    return record


def _confirmations(board: Board, view: dict, confirmed: Dict[int, str]) -> List[Tuple[dict, str]]:
    unverified = {u["finding"] for u in (view.get("result") or {}).get("unverified", [])}
    out = []
    for finding, how in sorted(confirmed.items()):
        item = board.sent_item(view["task_id"], finding) if finding in unverified else None
        if item is None:
            raise TaskError(f"finding {finding} is not unverified in this read")
        if item.get("severity") != "concern":
            raise TaskError(f"finding {finding} was sent as a {item.get('severity')}; "
                            "only an unverified concern can be confirmed by hand")
        if not how.strip():
            raise TaskError(f"finding {finding}: say how it was checked")
        out.append((item, how.strip()))
    return out


def review(board: Board, project: str, number: int, gh: Optional[GitHub] = None,
           wait: float = 0, confirmed: Optional[Dict[int, str]] = None) -> dict:
    """Posts the review of the pull request's head once its task is answered;
    before that, returns the task's state. Confirmed findings replace a
    COMMENT posted for them."""
    proj = _project(board, project)
    gh = gh or GitHub(proj.github)
    head = _open_pull(gh, number)["head"]
    path = _record_path(board, proj.github, number, head)
    if not path.is_file():
        raise TaskError(f"no read of #{number} at its head {head[:12]}: run pr-submit")
    record = json.loads(path.read_text(encoding="utf-8"))
    if record["review"] and not confirmed:
        return record
    if record["review"] and record["review"]["event"] != COMMENT:
        raise TaskError(f"#{number} at {head[:12]} already has a {record['review']['event']} review")
    if wait:
        board.wait(record["task_id"], wait)
    view = board.get(record["task_id"])
    checked = _confirmations(board, view, confirmed or {})
    event, why = decide(view, (confirmed or {}).keys())
    if event is None:
        return {**record, "state": view["state"]}
    if checked and event != APPROVE:
        raise TaskError(f"the confirmations leave this review a {event}: {why}")

    def show(file: str) -> Optional[str]:
        try:
            return proj.show(head, file)
        except ProjectError:
            return None
    if record["review"]:
        record.setdefault("earlier", []).append(record["review"])
    record["review"] = _post(gh, proj, number, head, event, render(view, event, why, show, checked))
    _save(path, record)
    return record
