"""Every open pull request's head, checks, last recorded review, board hold and whose move, through gh read-only (ADR-0049)."""

import json
import subprocess
from dataclasses import dataclass
from pathlib import Path

from agent_tools import review
from agent_tools.logtext import shorten
from agent_tools.runlog import fit
from tasks import (
    dispatch_config,
    dispatch_state,
    github_host,
    post_text,
    pr_escalate,
    pr_pair,
    pr_watch,
    profile_pin,
    text_stand_in,
)
from tasks.board import FAILED, Board, TaskError, records_dir
from tasks.pr_actions import AUTHOR, CHECKS, OWNER, REVIEWER
from tasks.pr_github import Checks, GitHub
from tasks.pr_review import APPROVE, COMMENT, REQUEST_CHANGES, record_path
from tasks.projects import ProjectError, load_project, projects_path

MAX_PULLS = 100
RED_NAMES = 3
NAME_CHARS = 40
HOLD_CHARS = 60
FIX_RUNNING = "fix round running"


class PrsError(Exception):
    """gh, the records or the project could not answer."""


class Gh(GitHub):
    """GET only, through gh as the account it is logged in as (ADR-0027)."""

    def __init__(self, repo: str, run=None, host: str = github_host.DEFAULT_HOST):
        self.repo, self._token, self._run, self.read_bytes = repo, "", run or subprocess.run, 0
        self.host = host

    def _call(self, args, data=None, user=False):
        if data is not None or list(args[:2]) != ["-X", "GET"]:
            raise TaskError(f"prs only reads: refused gh api {' '.join(args[:3])}")
        try:
            out = self._run(["gh", "api", *args], capture_output=True, check=False, **github_host.gh_kwargs(self.host))
        except OSError as exc:
            raise TaskError(f"gh could not run: {exc}") from None
        self.read_bytes += len(out.stdout or b"")
        return out

    def open_pulls(self) -> list[dict]:
        """The open pull requests, lowest number first, each with its head,
        draft flag and mergeStateStatus."""
        args = ["gh", "pr", "list", "--repo", self.repo, "--state", "open", "--limit",
                str(MAX_PULLS), "--json",
                "number,headRefOid,headRefName,isDraft,mergeStateStatus,autoMergeRequest"]
        try:
            out = self._run(args, capture_output=True, check=False, **github_host.gh_kwargs(self.host))
        except OSError as exc:
            raise PrsError(f"gh could not run: {exc}") from None
        if out.returncode != 0:
            detail = (out.stderr or b"").decode("utf-8", "replace").strip()
            raise PrsError(f"gh pr list failed: {detail[:300] or out.returncode}")
        self.read_bytes += len(out.stdout or b"")
        return sorted(json.loads(out.stdout.decode("utf-8") or "[]"), key=lambda p: p["number"])


@dataclass
class Pull:
    number: int
    head: str
    draft: bool
    merge_state: str
    checks: Checks
    record: dict | None
    hold: str | None
    failed_read: bool = False
    auto_merge: bool = False
    move: str = ""
    fix_running: bool = False

    @property
    def at_head(self) -> bool:
        return bool(self.record) and self.record["head"] == self.head

    @property
    def text_held(self) -> bool:
        return self.at_head and bool(self.record["review"].get("text_held"))

    @property
    def event(self) -> str | None:
        if not self.record:
            return None
        if self.at_head and self.record.get("attribution_hold"):
            return REQUEST_CHANGES
        return self.record["review"]["event"]


@dataclass
class Report:
    repo: str
    project: str | None
    pulls: list[Pull]


def resolve(repo: str | None, name: str | None):
    """(github repository, project or None): --project's, --repo's with the
    project projects.json names for it if any, else the one with a github."""
    if not repo:
        try:
            proj = review.project(name)
        except review.ReviewError as exc:
            raise PrsError(str(exc)) from None
        return proj.github, proj
    path = projects_path()
    try:
        entries = (json.loads(profile_pin.read_path(path).read_text(encoding="utf-8")).get("projects", {})
                   if path.is_file() else {})
        names = [n for n, e in entries.items() if isinstance(e, dict) and e.get("github") == repo]
        return repo, (load_project(names[0]) if names else None)
    except (ProjectError, OSError, json.JSONDecodeError) as exc:
        raise PrsError(str(exc)) from None


def whose(pull: Pull) -> str:
    """Red, a draft or changes requested at the head is the author's move; a
    hold is the owner's when it is for the owner, else the reviewer's; an approval
    at the head is the owner's, or the checks' when auto-merge is set; a COMMENT
    at the head is the owner's when it gives the owner concerns, the reviewer's
    when its read failed or read in part, else the author's; then checks still
    running or none, then the reviewer."""
    if pull.draft or pull.checks.failed:
        return AUTHOR
    if pull.hold is not None:
        return OWNER if pull.hold.startswith(pr_escalate.HOLD) else REVIEWER
    if pull.text_held:
        return REVIEWER
    if pull.at_head:
        review_ = pull.record["review"]
        if pull.event == APPROVE:
            return CHECKS if pull.auto_merge else OWNER
        if pull.event == COMMENT and review_.get("for_owner"):
            return OWNER
        if pull.event == COMMENT and (review_.get("read_in_part") or pull.failed_read):
            return REVIEWER
        return AUTHOR
    if pull.checks.pending or not pull.checks.passed:
        return CHECKS
    return REVIEWER


def _failed_read(board: Board, record: dict | None) -> bool:
    if not record or not record.get("task_id"):
        return False
    try:
        return pr_pair.state(board, record) == FAILED
    except TaskError:
        return False


def _held_at(board: Board, repo: str, number: int, head: str) -> dict | None:
    """The head's record with the review held for its text read in place of the posted one (text_stand_in), or
    None when the head keeps no such review."""
    path = record_path(board, repo, number, head)
    try:
        here = json.loads(path.read_text(encoding="utf-8")) if path.is_file() else None
    except (OSError, ValueError):
        return None
    return text_stand_in.as_posted(here) if text_stand_in.held(here) else None


def report(gh: Gh, proj, records: Path | None = None) -> Report:
    records = records or records_dir()
    board = Board(records / "tasks")
    holds = pr_watch.holds(board, proj.name) if proj else {}
    cancels = proj.unrun_cancels if proj else ()
    pulls = []
    busy = fixing(proj)
    for row in gh.open_pulls():
        number, head = int(row["number"]), row["headRefOid"]
        posted = review.posted(gh.repo, number, records / "pr_reviews")
        record = _held_at(board, gh.repo, number, head) or (posted[-1] if posted else None)
        pull = Pull(number, head, bool(row.get("isDraft")), row.get("mergeStateStatus") or "UNKNOWN",
                    gh.checks(head, cancels), record, _hold(records, proj, holds, number, head, record))
        pull.failed_read = pull.at_head and _failed_read(board, record)
        pull.auto_merge = bool(row.get("autoMergeRequest"))
        pull.fix_running = number in busy
        pull.move = whose(pull)
        pulls.append(pull)
    return Report(gh.repo, proj.name if proj else None, pulls)


def _hold(records: Path, proj, holds: dict, number: int, head: str, record: dict | None) -> str | None:
    """The board hold, else the text hold post_text.holding reads (a held text, or a released one not yet posted), a
    held-texts file that cannot be read counted as one."""
    if holds.get(number) or not proj:
        return holds.get(number)
    try:
        return post_text.holding(records, proj.name, number, head, record)
    except (OSError, ValueError) as exc:
        return f"{post_text.TEXT}the held texts cannot be read: {exc}"


def fixing(proj) -> set[int]:
    """The pull requests a live dispatch job is working on now, from the project's dispatch records."""
    if not proj:
        return set()
    try:
        recs = dispatch_state.read_all(dispatch_config.load(proj.name).state_dir)
    except (dispatch_config.DispatchError, OSError, ValueError, KeyError):
        return set()
    return {int(r["pr"]) for r in recs if r.get("pr") and dispatch_state.live(r)}


def _name(check: str) -> str:
    return check.rpartition("=")[0] or check


def _red(checks: Checks) -> str:
    names = list(dict.fromkeys(_name(c) for c in checks.failed))
    if not names:
        return "red 0"
    shown = ", ".join(shorten(n, NAME_CHARS) for n in names[:RED_NAMES])
    more = f" +{len(names) - RED_NAMES} more" if len(names) > RED_NAMES else ""
    return f"red {len(names)}: {shown}{more}"


def _review(pull: Pull) -> str:
    if not pull.record:
        return "no recorded review"
    if not pull.at_head:
        return f"review {pull.event} at {pull.record['head'][:8]} (not the head)"
    if pull.text_held:
        return f"review {pull.event} held for its text at the head, not posted"
    refused = " (refused text)" if pull.record.get("attribution_hold") else ""
    failed = " (read failed)" if pull.failed_read else ""
    return f"review {pull.event} at the head{refused}{failed}"


def line(pull: Pull) -> str:
    pending = f"{len(pull.checks.pending)} pending"
    if pull.checks.excused:
        pending += f", {len(pull.checks.excused)} excused"
    parts = [f"#{pull.number} {pull.head[:8]} move: {pull.move} {pull.merge_state}",
             _red(pull.checks), pending, _review(pull)]
    if pull.hold is not None:
        parts.append("hold: " + shorten(pull.hold, HOLD_CHARS))
    if pull.fix_running:
        parts.append(FIX_RUNNING)
    return " | ".join(parts)


def describe(rep: Report) -> list[str]:
    where = "" if rep.project else "; no project names it, so no holds and nothing excused"
    head = [f"prs {rep.repo}: {len(rep.pulls)} open{where}; reviews from the records only"]
    out, cut = fit(head, [line(p) for p in rep.pulls])
    if cut:
        out.append(f"... {cut} more pull requests: --json lists all")
    return out


def as_json(rep: Report) -> dict:
    return {"repo": rep.repo, "project": rep.project,
            "pulls": [{"pr": p.number, "head": p.head, "draft": p.draft,
                       "merge_state": p.merge_state, "move": p.move,
                       "red": p.checks.failed, "pending": p.checks.pending,
                       "excused": p.checks.excused, "hold": p.hold, "fix_running": p.fix_running,
                       "review": None if not p.record else {
                           "event": p.event, "head": p.record["head"], "at_head": p.at_head,
                           "posted_utc": p.record["review"]["posted_utc"],
                           "refused_text": p.at_head and bool(p.record.get("attribution_hold")),
                           "text_held": p.text_held,
                           "read_failed": p.failed_read}}
                      for p in rep.pulls]}
