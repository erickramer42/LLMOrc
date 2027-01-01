"""The task text of a lane's brief for fixing a pull request, from gh, git and the review records, read-only (ADR-0070)."""

import json
import textwrap

from agent_tools import ci, lane_config, owner, person_review, review
from agent_tools.logtext import shorten
from agent_tools.runlog import fit
from tasks import pr_hand_check
from tasks.board import Board, TaskError

TASK_BYTES = 3200
CUT_NOTE_BYTES = 110
ITEMS_SHOWN = 8
JOBS_SHOWN = 4
CLAIM_CHARS = 90
ERROR_CHARS = 150
FIX_CHARS = 230
NOTE_LIMIT = 3000
NOTE_CHARS = NOTE_LIMIT + 1000
SAID_LINES = 4
SAID_WIDTH = 150
COMMENT_LINES = 3
REQUEST_CHANGES = "REQUEST_CHANGES"
MAIN = "main"
FAILS = (ci.CiError, review.ReviewError, owner.OwnerError, lane_config.LaneConfigError, TaskError,
         OSError, ValueError, KeyError, TypeError, json.JSONDecodeError)


def _why(exc: Exception) -> str:
    return shorten(" ".join(str(exc).split()), 100)


def item_lines(proj, answer: owner.Answer, only: list[str] | None = None) -> list[str]:
    """The review items that hold at the head: severity, file:line and the claim's first words;
    only (file:line names) keeps just those."""
    try:
        rep = review.report(proj.github, answer.pr, answer.state, review.repo_at(proj, answer.head))
    except FAILS as exc:
        return [f"review items: not read ({_why(exc)})"]
    held = sorted((i for i in rep.items if i.state == review.HOLDS and (not only or f"{i.file}:{i.line}" in only)),
                  key=lambda i: i.severity != "blocker")
    lines = [f"- {i.severity} {i.file}:{i.line}: {shorten(i.claim, CLAIM_CHARS)}" for i in held]
    try:
        hand = pr_hand_check.blocker_lines(pr_hand_check.open_blockers(Board(), proj.github, answer.pr, answer.head), CLAIM_CHARS)
    except FAILS as exc:
        hand = [f"hand check blockers: not read ({_why(exc)})"]
    lines = [f"- {h}" for h in hand if not only or any(f" {n}:" in f" {h}" for n in only)] + lines
    if not lines:
        return ["review items: none hold at the head"]
    out = [f"review items holding at the head ({len(lines)}):"]
    out += lines[:ITEMS_SHOWN]
    if len(lines) > ITEMS_SHOWN:
        out.append(f"- ... {len(lines) - ITEMS_SHOWN} more: agent_tools review {answer.pr}")
    return out


def _said(label: str, text: str) -> list[str]:
    lines = textwrap.wrap(" ".join(text.split()), SAID_WIDTH)
    if not lines:
        return []
    more = len(lines) > SAID_LINES
    lines = lines[:SAID_LINES]
    if more:
        lines[-1] = shorten(lines[-1], SAID_WIDTH - 3) + "..."
    return [f"{label}:", *(f"  {ln}" for ln in lines)]


def person_lines(proj, answer: owner.Answer, run=None) -> list[str]:
    """What the owner's login wrote in a review on GitHub at the head: each body, then each inline comment with its file:line."""
    login = getattr(proj, "owner", None)
    if not login:
        return []
    gh = ci.Gh(proj.github, run, proj.github_host)
    base = f"pulls/{int(answer.pr)}"
    reviews = gh.pages(f"{base}/reviews")
    if not person_review.at_head(reviews, [], login, answer.head):
        return []
    found = person_review.at_head(reviews, gh.pages(f"{base}/comments"), login, answer.head)
    found = person_review.not_ours(found, review.posted(proj.github, answer.pr))
    if not found:
        return []
    said = [ln for rev in found for ln in _said("", rev["body"])[1:]]
    return ["a person's review at the head:", *said, *person_review.comment_lines(found, SAID_WIDTH, COMMENT_LINES)]


def said_lines(proj, answer: owner.Answer, run=None) -> list[str]:
    """The text a person wrote: the body of the latest posted review that asked for changes, the hand check's body at the head and
    the owner's own review on GitHub at the head with its inline comments."""
    out = []
    try:
        out += person_lines(proj, answer, run)
    except FAILS as exc:
        out.append(f"a person's review: not read ({_why(exc)})")
    try:
        asked = [r for r in review.posted(proj.github, answer.pr) if (r.get("review") or {}).get("event") == REQUEST_CHANGES]
        if asked:
            out += _said("latest review asked for changes", asked[-1]["review"].get("body") or "")
    except FAILS as exc:
        out.append(f"review text: not read ({_why(exc)})")
    try:
        check = pr_hand_check.read(Board(), proj.github, answer.pr, answer.head)
        if check:
            out += _said("hand check at the head", check.get("body") or "")
    except FAILS as exc:
        out.append(f"hand check text: not read ({_why(exc)})")
    return out


def _main_red(gh: ci.Gh, flow: ci.Flow) -> tuple[set[str], str]:
    """The failing job names of the workflow's newest push run on main when it is red, and its sha8."""
    runs = (gh.json(f"actions/runs?branch={MAIN}&event=push&per_page=30") or {}).get("workflow_runs") or []
    on_main = next((f for f in ci.flows(runs) if f.name == flow.name), None)
    if on_main is None or not on_main.red_now:
        return set(), ""
    jobs, _ = ci.run_jobs(gh, on_main.newest)
    return {j.name for j in jobs}, (on_main.newest.get("head_sha") or "")[:8]


def quiet(rep: ci.Report) -> str:
    """The one line for a pull request with no red job now."""
    running = any(f.newest.get("status") != "completed" for f in rep.flows)
    return "ci: " + ("running, nothing red now" if running else "green" if rep.flows else "no runs yet")


def ci_lines(proj, answer: owner.Answer, run=None) -> list[str]:
    """The red jobs with their first error, each marked when the same job is red on main."""
    try:
        gh = ci.Gh(proj.github, run, proj.github_host)
        rep = ci.report(gh, answer.pr)
        red = [f for f in rep.flows if f.red_now]
        if not red:
            return [quiet(rep)]
        out, shown = ["ci red now:"], 0
        for flow in red:
            try:
                names, sha = _main_red(gh, flow)
                note = ""
            except FAILS as exc:
                names, sha, note = set(), "", f" (main not read: {_why(exc)})"
            jobs = flow.jobs or [None]
            for job in jobs:
                shown += 1
                if shown > JOBS_SHOWN:
                    continue
                text = (f"{job.name}: {job.line}" if job else f"{flow.name} red, jobs not read")
                mark = f" [also red on main at {sha}]" if job and job.name in names else note
                out.append(f"- {shorten(text, ERROR_CHARS)}{mark}")
        if shown > JOBS_SHOWN:
            out.append(f"- ... {shown - JOBS_SHOWN} more: agent_tools ci {answer.pr}")
        return out
    except FAILS as exc:
        return [f"ci: not read ({_why(exc)})"]


def note_lines(note: str) -> list[str]:
    """A person's note whole with its lines kept (an item a line); blank lines and runs of spaces drop. NOTE_CHARS is the
    room for the note and the project's task note together; `dispatch fix --note` refuses a note over NOTE_LIMIT."""
    rows = [" ".join(row.split()) for row in note.splitlines()]
    rows = [row for row in rows if row]
    if not rows:
        return []
    text = shorten("\n".join([f"note: {rows[0]}", *(f"  {row}" for row in rows[1:])]), NOTE_CHARS)
    return text.split("\n")


def task(proj, number: int, run=None, only: list[str] | None = None, note: str = "", deep=None) -> str:
    """The pull request's facts as a task for the lane that fixes it; a part that cannot be read says so. `deep`
    (brief_deep.Deep) is a dispatcher fix round's brief: its lead lines, what was written in full and each red job's lines."""
    try:
        answer = owner.find(proj, number, run, run)
    except FAILS as exc:
        raise lane_config.LaneConfigError(f"cannot read pull request #{number}: {_why(exc)}") from None
    if answer.state != "open":
        raise lane_config.LaneConfigError(f"pull request #{number} is {answer.state}: there is nothing to fix")
    head = [f"fix pull request #{number} {shorten(answer.title, 100)} (branch {answer.branch}, head {answer.head[:8]}).",
            f"worktree: {owner.where(answer)}"]
    if any(h.how == "branch" for h in answer.holders) and not answer.cross_repo:
        head.append(f"fix: {shorten(owner.fix(answer), FIX_CHARS)}")
    if note:
        head += note_lines(note)
    if only:
        head.append("scope: fix only the review items below; leave every other item and check alone")
    if deep is not None:
        head += [line for line in deep.lead if line]
        more = deep.lines(proj, answer, run)
    else:
        more = said_lines(proj, answer, run) + ci_lines(proj, answer, run)
    body = item_lines(proj, answer, only) + ([] if only else more)
    out, cut = fit(head, body, (TASK_BYTES if deep is None else deep.bytes) - CUT_NOTE_BYTES)
    if cut:
        out.append(f"... {cut} more lines: agent_tools review {number} and ci {number}")
    return "\n".join(out)
