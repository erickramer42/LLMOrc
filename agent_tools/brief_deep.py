"""What a dispatcher fix round reads past a lane's brief: a person's review at the head, each standing request for changes and the hand check in full, and each red job's step, failed tests and failing lines (ADR-0143); read-only, no model."""

import textwrap
from typing import NamedTuple

from agent_tools import brief_pr, ci, person_review, review
from agent_tools.logtext import shorten
from tasks import pr_hand_check
from tasks.board import Board

BYTES = 12000
WIDTH = 150
BODY_LINES = 40
COMMENT_LINES = 8
COMMENTS = 20
JOBS = 6
JOB_LINES = 14
TESTS = 12
TRACES = 4
STANDING = ("APPROVED", "CHANGES_REQUESTED", "DISMISSED")
ASKS = "CHANGES_REQUESTED"
REPRODUCE = ("reproduce each red job in this worktree before the push and see it pass; a job this machine cannot run "
             "is fixed from its log: agent_tools ci {pr} --errors")


def whole(label: str, text: str) -> list[str]:
    """The label, then the text's own lines, each wrapped to WIDTH and indented; past BODY_LINES the rest is counted."""
    rows = [row for line in text.splitlines() if line.strip() for row in textwrap.wrap(line.strip(), WIDTH)]
    if not rows:
        return []
    more = len(rows) - BODY_LINES
    return [label, *(f"  {row}" for row in rows[:BODY_LINES]), *([f"  ... {more} more lines on the pull request"] if more > 0 else [])]


def _reviews(proj, answer, run) -> tuple[list, list]:
    gh = ci.Gh(proj.github, run, proj.github_host)
    reviews = [r for r in gh.pages(f"pulls/{int(answer.pr)}/reviews") if isinstance(r, dict)]
    return reviews, gh.pages(f"pulls/{int(answer.pr)}/comments") if reviews else []


def person(proj, answer, reviews: list, comments: list) -> tuple[list[str], set]:
    """Each review the owner's login posted at the head that comments or asks for changes, its body whole and every inline
    comment with its file:line; and the ids shown."""
    login = getattr(proj, "owner", None)
    found = person_review.at_head(reviews, comments, login, answer.head) if login else []
    found = person_review.not_ours(found, review.posted(proj.github, answer.pr)) if found else []
    out = []
    for rev in found:
        out += whole("a person's review at the head:", rev["body"]) or ["a person's review at the head:"]
        out += person_review.comment_lines([rev], WIDTH, COMMENT_LINES, COMMENTS)
    return out, {rev["id"] for rev in found}


def asking(answer, reviews: list, shown: set) -> list[str]:
    """Each login's standing request for changes on GitHub, its body whole, with the head it was made at: a login's newest
    approval, request or dismissal decides, and a review already shown is left out."""
    latest = {(r.get("user") or {}).get("login"): r for r in reviews if r.get("state") in STANDING}
    out = []
    for login, rev in latest.items():
        if rev["state"] != ASKS or rev.get("id") in shown:
            continue
        at = "the head" if rev.get("commit_id") == answer.head else f"an earlier head, {str(rev.get('commit_id') or '?')[:8]}"
        out += whole(f"{login} asks for changes (at {at}):", rev.get("body") or "")
    return out


def said(proj, answer, run=None) -> list[str]:
    """What people and reviews wrote that the round must answer; a part that cannot be read says so."""
    out = []
    try:
        reviews, comments = _reviews(proj, answer, run)
        lines, shown = person(proj, answer, reviews, comments)
        out += lines + asking(answer, reviews, shown)
    except brief_pr.FAILS as exc:
        out.append(f"reviews on GitHub: not read ({brief_pr._why(exc)})")
    try:
        check = pr_hand_check.read(Board(), proj.github, answer.pr, answer.head)
        if check:
            out += whole("hand check at the head:", check.get("body") or "")
    except brief_pr.FAILS as exc:
        out.append(f"hand check text: not read ({brief_pr._why(exc)})")
    return out


def job_lines(job: ci.Job, mark: str) -> list[str]:
    """One red job: its kind, name, failed step and first error, then its failed tests, failing lines and the lines around the
    first error, JOB_LINES at most."""
    head = f"- [{job.kind}] {job.name}" + (f", step {job.step}" if job.step else "") + f": {shorten(job.line, WIDTH)}{mark}"
    rows = []
    if job.tests:
        more = f" and {len(job.tests) - TESTS} more" if len(job.tests) > TESTS else ""
        rows.append(f"    failed tests: {', '.join(job.tests[:TESTS])}{more}")
    rows += [f"    > {x}" for x in job.found if x not in head]
    rows += [f"    | {x}" for x in job.context if x not in job.found and x not in head]
    return [head, *rows[:JOB_LINES], *traces(job)]


def traces(job: ci.Job) -> list[str]:
    """Each failed test's first traceback, its last lines, for TRACES tests at most and the rest counted."""
    out = []
    for test, body in job.traces[:TRACES]:
        out += [f"    traceback of {test}:", *(f"      {x}" for x in body)]
    more = len(job.traces) - TRACES
    return out + ([f"    ... {more} more tracebacks in the job's log"] if more > 0 else [])


def red(proj, answer, run=None) -> list[str]:
    """The red jobs with what failed in each, marked when the same job is red on main, and the line that says to reproduce
    them; the lane brief's one line when nothing is red."""
    try:
        gh = ci.Gh(proj.github, run, proj.github_host)
        rep = ci.report(gh, answer.pr)
        flows = [f for f in rep.flows if f.red_now]
        if not flows:
            return [brief_pr.quiet(rep)]
        out, shown = ["ci red now:"], 0
        for flow in flows:
            try:
                names, sha = brief_pr._main_red(gh, flow)
                note = ""
            except brief_pr.FAILS as exc:
                names, sha, note = set(), "", f" (main not read: {brief_pr._why(exc)})"
            if not flow.jobs:
                out.append(f"- {flow.name} red, jobs not read{note}")
            for job in flow.jobs:
                shown += 1
                if shown <= JOBS:
                    out += job_lines(job, f" [also red on main at {sha}]" if job.name in names else note)
        if shown > JOBS:
            out.append(f"- ... {shown - JOBS} more red jobs")
        return [*out, REPRODUCE.format(pr=answer.pr)]
    except brief_pr.FAILS as exc:
        return [f"ci: not read ({brief_pr._why(exc)})"]


class Deep(NamedTuple):
    """The deep brief of a dispatcher fix round: `lead` lines go first, whole, and the task may take `bytes`."""
    lead: tuple = ()
    bytes: int = BYTES

    def lines(self, proj, answer, run=None) -> list[str]:
        return said(proj, answer, run) + red(proj, answer, run)
