"""Main's push runs watched for red streaks (ADR-0082): one inbox line when main turns red, one when it is green again; GitHub only through pr_github's client, read-only."""

import json
from pathlib import Path
from typing import Callable, Dict, List, Optional, Tuple

from agent_tools.ci import digest_job
from tasks import main_conflicts, main_precheck, pr_ci, pr_notify, pr_service
from tasks.board import Board, TaskError
from tasks.pr_github import PASSED_CHECKS, GitHub, newest_workflow_runs
from tasks.projects import ProjectError

BRANCH = "main"
KEPT = pr_ci.KEPT + ("display_title",)
LOGGED_JOBS = 3
LOG_TRIES = 3
UNDECIDED = {"cancelled"}
GREEN, RED = pr_ci.GREEN, pr_ci.RED


def _file(board: Board, project: str, suffix: str) -> Path:
    return board.dir.parent / "pr_watch" / f"{project}.{suffix}"


def state_path(board: Board, project: str) -> Path:
    return _file(board, project, "main_ci.json")


def commits(runs: List[dict]) -> List[Tuple[str, List[dict]]]:
    """Each commit with its newest run of each workflow, the latest push
    first; a commit's push time is its earliest run's created_at."""
    by: Dict[str, List[dict]] = {}
    for r in runs:
        if r.get("head_sha"):
            by.setdefault(r["head_sha"], []).append(r)
    pushed = {sha: min(r.get("created_at") or "" for r in rs) for sha, rs in by.items()}
    return [(sha, sorted(newest_workflow_runs(by[sha]).values(), key=lambda r: r.get("id") or 0))
            for sha in sorted(by, key=lambda s: pushed[s], reverse=True)]


def verdict(newest: List[dict]) -> Optional[str]:
    """Red or green once every run finished; None while one runs, when one
    was canceled (a later push cancels an earlier one's run) or none ran."""
    if not newest or any(r.get("status") != "completed" or r.get("conclusion") in UNDECIDED
                         for r in newest):
        return None
    return RED if any(r.get("conclusion") not in PASSED_CHECKS for r in newest) else GREEN


def streak(runs: List[dict]) -> Tuple[Optional[Tuple[str, str, List[dict]]], Optional[str]]:
    """The latest decided commit as (sha, verdict, runs) and, when it is red,
    the first red commit after the last green one the runs reach."""
    decided = [(sha, v, rs) for sha, rs in commits(runs) for v in [verdict(rs)] if v]
    if not decided:
        return None, None
    first = None
    for sha, v, _ in decided:
        if v == GREEN:
            break
        first = sha
    return decided[0], first


def red_jobs(gh: GitHub, newest: List[dict]) -> List[dict]:
    """The failed jobs of the runs that did not pass; a failed run with no
    failed job stands as {"name": "run <id> <conclusion>"}."""
    out = []
    for r in newest:
        if r.get("conclusion") not in PASSED_CHECKS:
            out += gh.red_jobs(r["id"]) or [{"name": f"run {r['id']} {r.get('conclusion')}"}]
    return out


def excerpts(gh: GitHub, jobs: List[dict]) -> Tuple[List[str], bool]:
    """Each failed job with its first telling line (agent_tools ci's reading
    of its log), for the first LOGGED_JOBS jobs; the rest counted; and whether
    a log could not be read."""
    names = [j.get("name") or "?" for j in jobs]
    out, unread = [], False
    for job in jobs[:LOGGED_JOBS]:
        if "id" not in job:
            out.append(job["name"])
            continue
        try:
            text = gh.job_log(job["id"])
        except TaskError:
            text = None
        unread = unread or not text
        others = [n for n in names if n != job.get("name")]
        out.append(f"{job.get('name') or '?'}: {digest_job(job, text, others).line}")
    more = len(jobs) - LOGGED_JOBS
    return out + ([f"+{more} more failed job{'s' * (more != 1)}"] if more > 0 else []), unread


def merged_by(gh: GitHub, sha: str) -> Optional[dict]:
    """The pull request whose merge made the commit, else a merged one GitHub
    associates with it."""
    pulls = gh.commit_pulls(sha)
    return (next((p for p in pulls if p.get("merge_commit_sha") == sha), None)
            or next((p for p in pulls if p.get("merged_at")), None))


def red_text(gh: GitHub, sha: str, newest: List[dict]) -> Tuple[str, bool]:
    pull = merged_by(gh, sha)
    if pull:
        source = f"#{pull.get('number')} {pull.get('title') or ''}".rstrip()
    else:
        title = next((r.get("display_title") for r in newest if r.get("display_title")), "")
        source = "a push with no pull request" + (f" ({title})" if title else "")
    lines, unread = excerpts(gh, red_jobs(gh, newest))
    return f"main red from {sha[:12]}, merged in {source}: " + "; ".join(lines), unread


def _runs(gh: GitHub, state: dict) -> List[dict]:
    etag, runs = gh.branch_runs(BRANCH, state.get("etag"), event="push")
    if runs is not None:
        state["etag"], state["runs"] = etag, [{k: r.get(k) for k in KEPT} for r in runs]
    return state.get("runs") or []


def _latest(gh: GitHub, state: dict, sha: str, said: str, newest: List[dict]) -> None:
    key = [[r.get("id"), r.get("run_attempt"), r.get("conclusion")] for r in newest]
    if (state.get("latest") or {}).get("key") == key:
        return
    jobs = red_jobs(gh, newest) if said == RED else []
    state["latest"] = {"sha": sha, "red": said == RED, "key": key,
                       "jobs": [j["name"] for j in jobs if "id" in j]}


def _send(state: dict, inbox: Optional[Path], text: str) -> List[str]:
    """Sends the text; returns its log line, or one line per change of the
    reason it went unsent."""
    why = pr_ci.send_texts(inbox, [text]) if inbox else "no notify.inbox_file"
    if not why:
        state["unsent"] = None
        return [f"sent: {text}"]
    said = f"main: unsent, {why}"
    old, state["unsent"] = state.get("unsent"), said
    return [] if old == said else [said]


def step(gh: GitHub, state: dict, runs: List[dict], inbox: Optional[Path]) -> List[str]:
    """Updates the state from main's runs and sends what a turn calls for."""
    latest, first = streak(runs)
    if latest is None:
        return []
    sha, said, newest = latest
    _latest(gh, state, sha, said, newest)
    was = state.get("streak") or {}
    if said == GREEN:
        lines = []
        if was.get("red") and was.get("announced"):
            lines = _send(state, inbox, f"main green again at {sha[:12]} "
                                        f"(red from {was['first'][:12]})")
            if not lines or not lines[0].startswith("sent: "):
                return lines
        state["streak"] = {"red": False, "sha": sha}
        return lines
    if not was.get("red"):
        was = state["streak"] = {"red": True, "first": first or sha, "announced": False}
    if was["announced"]:
        return []
    if not was.get("text"):
        runs_of = dict(commits(runs)).get(was["first"]) or newest
        text, unread = red_text(gh, was["first"], runs_of)
        was["tries"] = int(was.get("tries") or 0) + 1
        if unread and was["tries"] < LOG_TRIES:
            return []
        was["text"] = text
    lines = _send(state, inbox, was["text"])
    was["announced"] = bool(lines) and lines[0].startswith("sent: ")
    return lines


def _precheck(board: Board, project: str, github: Callable[[], GitHub], state: dict,
              runs: List[dict], inbox: Optional[Path]) -> List[str]:
    """Runs the open pull requests' cheap checks once for each new main commit (ADR-0078)."""
    newest = commits(runs)
    if not newest or state.get("prechecked") == newest[0][0]:
        return []
    sha = newest[0][0]
    try:
        lines = main_precheck.run(board, project, sha, github, inbox, conflict=main_conflicts.handle)
    except (TaskError, ProjectError, OSError) as exc:
        return [f"error: main precheck: {exc}"]
    state["prechecked"] = sha
    return lines


def poll(board: Board, project: str, github: Callable[[], GitHub]) -> List[str]:
    """One pass under the project's main lock: one conditional request for
    main's push runs, more only when the latest decided commit changes;
    raises pr_service.Busy when another pass runs."""
    with pr_service.lock(_file(board, project, "main_ci.lock")):
        where = state_path(board, project)
        state = pr_ci.read_json(where)
        try:
            gh, inbox = github(), pr_notify.inbox_file(board, project)
        except (TaskError, ProjectError) as exc:
            return [f"error: main: {exc}"]
        try:
            runs = _runs(gh, state)
            lines = step(gh, state, runs, inbox)
            lines += _precheck(board, project, github, state, runs, inbox)
        except TaskError as exc:
            lines = [f"error: main: {exc}"]
        pr_ci.write_file(where, json.dumps(state, indent=2, ensure_ascii=False))
    return lines


def red_on_main(board: Board, project: str) -> Optional[dict]:
    """Main's latest decided commit and its failed job names, when it is red."""
    latest = pr_ci.read_json(state_path(board, project)).get("latest") or {}
    if latest.get("red") and latest.get("sha"):
        return {"sha": latest["sha"], "jobs": list(latest.get("jobs") or [])}
    return None


def unsent_problem(board: Board, project: str) -> Optional[str]:
    """Why a main notice sits unsent, with the fix, else None."""
    why = pr_ci.read_json(state_path(board, project)).get("unsent")
    if not why:
        return None
    return (f"{why}; the inbox is stale: run python -m tasks pr-notify-inbox --project "
            f"{project} in the session")
