"""Main's push runs watched (ADR-0082): one inbox line for each decided push, the red streak's start and end named, one rerun of a run that failed only on infrastructure; GitHub only through pr_github's client."""

import json
from pathlib import Path
from typing import Callable, Dict, List, Optional, Tuple

from agent_tools.ci import digest_job
from tasks import (
    flake_rerun,
    infra_rerun,
    lane_merge,
    main_conflicts,
    main_precheck,
    no_runner,
    pr_ci,
    pr_notify,
    pr_service,
)
from tasks.board import Board, TaskError
from tasks.pr_github import PASSED_CHECKS, GitHub, newest_workflow_runs
from tasks.projects import ProjectError

BRANCH = "main"
KEPT = pr_ci.KEPT + ("display_title",)
LOGGED_JOBS = 3
LOG_TRIES = 3
CATCH_UP = 5
UNDECIDED = {"cancelled"}
JOBS_CANCELLED = "jobs_cancelled"
CANCELED_TWICE = "jobs_cancelled_twice"
UNSTARTED = "unstarted"
MARKS_KEPT = 200
GREEN, RED = pr_ci.GREEN, pr_ci.RED
PRECHECK_LOCK = "main_precheck.lock"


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
    was canceled (a later push cancels an earlier one's run), when no run
    failed but one that failed had only canceled jobs, or none ran."""
    if not newest or any(r.get("status") != "completed" or r.get("conclusion") in UNDECIDED
                         for r in newest):
        return None
    if any(r.get("conclusion") not in PASSED_CHECKS | {JOBS_CANCELLED} for r in newest):
        return RED
    return None if any(r.get("conclusion") == JOBS_CANCELLED for r in newest) else GREEN


def decide(runs: List[dict]) -> List[Tuple[str, str, List[dict]]]:
    """Each decided commit as (sha, verdict, runs), the latest push first."""
    return [(sha, v, rs) for sha, rs in commits(runs) for v in [verdict(rs)] if v]


def start(decided: List[Tuple[str, str, List[dict]]], i: int = 0) -> Optional[str]:
    """The first red commit after the last green one below decided[i], else
    None when decided[i] is green."""
    first = None
    for sha, v, _ in decided[i:]:
        if v == GREEN:
            break
        first = sha
    return first


def streak(runs: List[dict]) -> Tuple[Optional[Tuple[str, str, List[dict]]], Optional[str]]:
    """The latest decided commit as (sha, verdict, runs) and, when it is red,
    the first red commit after the last green one the runs reach."""
    decided = decide(runs)
    return (decided[0], start(decided)) if decided else (None, None)


def mark(gh: GitHub, state: dict, runs: List[dict]) -> List[dict]:
    """The runs with each failed run whose jobs were all canceled concluded
    JOBS_CANCELLED, or CANCELED_TWICE on a rerun's attempt (a job that hit its
    timeout reads the same, so a repeat is red); a run whose jobs cannot be
    read stays failed. A run whose failed jobs ran no step (no_runner.not_judged,
    ci-ok beside them) is JOBS_CANCELLED on any attempt, whether they ended
    canceled or failed: no runner took them, so nothing is judged."""
    seen = state.setdefault("jobs_cancelled", {})
    out = []
    for r in runs:
        if r.get("status") == "completed" and r.get("conclusion") == "failure":
            key = f"{r.get('id')}:{r.get('run_attempt') or 1}"
            if key not in seen:
                try:
                    jobs = gh.red_jobs(r["id"])
                    seen[key] = UNSTARTED if no_runner.not_judged(jobs) else pr_ci.undecided([r], {r["id"]: jobs})
                except TaskError:
                    seen[key] = None
            if seen[key]:
                twice = pr_ci.repeated([r]) and seen[key] != UNSTARTED
                r = {**r, "conclusion": CANCELED_TWICE if twice else JOBS_CANCELLED}
        out.append(r)
    for key in [k for k, v in seen.items() if v is None]:
        del seen[key]
    for old in list(seen)[:-MARKS_KEPT]:
        del seen[old]
    return out


def red_jobs(gh: GitHub, newest: List[dict]) -> List[dict]:
    """The failed jobs of the runs that did not pass; a failed run with no
    failed job stands as {"name": "run <id> <conclusion>"}."""
    out = []
    for r in newest:
        if r.get("conclusion") not in PASSED_CHECKS | {JOBS_CANCELLED}:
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


def signature(jobs: List[dict], lines: List[str]) -> list:
    """What a red commit fails: its job names and the lines naming them."""
    return [sorted(j.get("name") or "?" for j in jobs), lines]


def red_text(gh: GitHub, sha: str, newest: List[dict], rerun: bool = False) -> Tuple[str, bool, list]:
    pull = merged_by(gh, sha)
    if pull:
        source = f"#{pull.get('number')} {pull.get('title') or ''}".rstrip()
    else:
        title = next((r.get("display_title") for r in newest if r.get("display_title")), "")
        source = "a push with no pull request" + (f" ({title})" if title else "")
    jobs = red_jobs(gh, newest)
    lines, unread = excerpts(gh, jobs)
    note = (f", {infra_rerun.NOTE}" if rerun else "") + (
        ", jobs canceled twice" if any(r.get("conclusion") == CANCELED_TWICE for r in newest) else "")
    return (f"main red from {sha[:12]}, merged in {source}{note}: " + "; ".join(lines), unread,
            signature(jobs, lines))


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


def _sent(lines: List[str]) -> bool:
    return bool(lines) and lines[0].startswith("sent: ")


def _red(gh: GitHub, state: dict, decided: list, i: int, runs: List[dict],
         inbox: Optional[Path]) -> Tuple[List[str], bool]:
    sha, _, newest = decided[i]
    was = state.get("streak") or {}
    if not was.get("red"):
        was = state["streak"] = {"red": True, "first": start(decided, i), "announced": False}
    if not was["announced"]:
        if not was.get("text"):
            runs_of = dict(commits(runs)).get(was["first"]) or newest
            text, unread, sig = red_text(gh, was["first"], runs_of,
                                         infra_rerun.after(state.get("reran") or {}, runs_of))
            was["tries"] = int(was.get("tries") or 0) + 1
            if unread and was["tries"] < LOG_TRIES:
                return [], False
            was["text"], was["sig"] = text, sig
        lines = _send(state, inbox, was["text"])
        was["announced"] = _sent(lines)
        was["tries"] = 0 if was["announced"] else was["tries"]
        return lines, was["announced"]
    jobs = red_jobs(gh, newest)
    found, unread = excerpts(gh, jobs)
    was["tries"] = int(was.get("tries") or 0) + 1
    if unread and was["tries"] < LOG_TRIES:
        return [], False
    sig = signature(jobs, found)
    if sig == was.get("sig"):
        text = f"main still red at {sha[:12]}, same failures"
    else:
        text = f"main red changed at {sha[:12]}: " + "; ".join(found)
    lines = _send(state, inbox, text)
    if _sent(lines):
        was["sig"], was["tries"] = sig, 0
    return lines, _sent(lines)


def _before(runs: List[dict], sha: str, first: Optional[str]) -> bool:
    """True when sha was pushed before the streak's first red commit, so a rerun
    of that commit still queued or running holds the red state."""
    order = [s for s, _ in commits(runs)]
    return first in order and sha in order and order.index(sha) > order.index(first)


def _commit(gh: GitHub, state: dict, decided: list, i: int, runs: List[dict],
            inbox: Optional[Path]) -> Tuple[List[str], bool]:
    """The line for decided[i]; whether it went."""
    sha, said, _ = decided[i]
    if said == RED:
        return _red(gh, state, decided, i, runs, inbox)
    was = state.get("streak") or {}
    if was.get("red") and _before(runs, sha, was.get("first")):
        return [], False
    if was.get("red") and was.get("announced"):
        text = f"main green again at {sha[:12]} (red from {was['first'][:12]})"
    else:
        text = f"main green at {sha[:12]}"
    lines = _send(state, inbox, text)
    if _sent(lines):
        state["streak"] = {"red": False, "sha": sha}
    return lines, _sent(lines)


def unreported(decided: list, state: dict) -> List[int]:
    """Indexes into decided of the commits decided since the last one told,
    oldest first, at most CATCH_UP; the latest alone when none was told; the
    last told commit again when a rerun changed its verdict."""
    seen, told = state.get("reported"), state.get("told")
    at = next((i for i, (sha, _, _) in enumerate(decided) if sha == seen), None)
    if at is not None and told and decided[at][1] != told:
        at += 1
    return list(range(min(1 if at is None else at, CATCH_UP) - 1, -1, -1))


def _rerun(gh: GitHub, state: dict, decided: list, i: int) -> str:
    """Reruns the failed jobs of decided[i] once when it is red on infrastructure alone and
    main's head on GitHub is its commit, and counts it told, its result to come; STARTED when
    it did, WAIT when a log is not yet readable."""
    sha, said, newest = decided[i]
    got = infra_rerun.try_rerun(gh, state["reran"], newest, flake=state.get("flake"),
                                head=lambda: gh.branch_head(BRANCH)) if said == RED else ""
    if got == infra_rerun.STARTED:
        state.setdefault("rerun_wait", []).append(sha)
        state["reported"], state["told"] = sha, RED
    return got


def _rerun_cancelled(gh: GitHub, state: dict, runs: List[dict], marked: List[dict]) -> None:
    """Reruns once the newest push's failed run that had only canceled jobs,
    the case decide leaves out."""
    top, now = commits(runs), dict(commits(marked))
    if top and verdict(top[0][1]) == RED and verdict(now[top[0][0]]) is None:
        _rerun(gh, state, [(top[0][0], RED, top[0][1])], 0)


def step(gh: GitHub, state: dict, runs: List[dict], inbox: Optional[Path]) -> List[str]:
    """Updates the state from main's runs and sends a line for each push
    decided since the last told, stopping at the first one unsent. A red push
    that failed on infrastructure alone is rerun once instead; its result is told
    when it ends, whatever was told since. A failed run whose jobs were all
    canceled is no red: it decides nothing."""
    marked = mark(gh, state, runs)
    _rerun_cancelled(gh, state, runs, marked)
    runs = marked
    decided = decide(runs)
    if not decided:
        return []
    reran, wait = state["reran"], state.setdefault("rerun_wait", [])
    todo = unreported(decided, state)
    held = [i for i, (sha, _, _) in enumerate(decided) if sha in wait and i not in todo]
    lines = []
    for i in sorted(set(todo + held), reverse=True):
        sha, said, newest = decided[i]
        if infra_rerun.waiting(reran, newest):
            continue
        got = _rerun(gh, state, decided, i) if i in todo else ""
        if got == infra_rerun.WAIT:
            break
        if got:
            continue
        got, done = _commit(gh, state, decided, i, runs, inbox)
        lines += got
        if not done:
            break
        state["rerun_wait"] = wait = [s for s in wait if s != sha]
        if i in todo:
            state["reported"], state["told"] = sha, said
    state["rerun_wait"] = [s for s in wait if s in dict(commits(runs))][-CATCH_UP:]
    if not infra_rerun.waiting(reran, decided[0][2]):
        _latest(gh, state, decided[0][0], decided[0][1], decided[0][2])
    return lines


def _checks(board: Board, project: str, github: Callable[[], GitHub], main: str,
            inbox: Callable[[], Optional[Path]]) -> Tuple[List[str], bool]:
    """main_precheck.run under the precheck lock, its lines and whether it ran; one that cannot run is one error line.
    Raises pr_service.Busy when another pass holds the precheck lock."""
    with pr_service.lock(_file(board, project, PRECHECK_LOCK)):
        try:
            return main_precheck.run(board, project, main, github, inbox(), conflict=main_conflicts.handle,
                                     branch=BRANCH, merge=lane_merge.step), True
        except (TaskError, ProjectError, OSError) as exc:
            return [f"error: main precheck: {exc}"], False


def _precheck(board: Board, project: str, github: Callable[[], GitHub], state: dict,
              runs: List[dict], inbox: Optional[Path], defer: Optional[Callable[[str], None]]) -> List[str]:
    """Runs the open pull requests' cheap checks once for each new main commit (ADR-0078), or hands the commit to defer."""
    newest = commits(runs)
    if not newest or state.get("prechecked") == newest[0][0]:
        return []
    sha = newest[0][0]
    if defer is not None:
        defer(sha)
        return []
    try:
        lines, ran = _checks(board, project, github, sha, lambda: inbox)
    except pr_service.Busy as exc:
        return [f"skipped: main precheck, {exc}"]
    if ran:
        state["prechecked"] = sha
    return lines


def _prechecked(board: Board, project: str, main: str) -> None:
    """Keeps main as the commit the poll prechecked, so its next pass does not hand it on again; left unkept while a pass
    holds the main lock, when the next pass's precheck finds every pull request checked at that main already."""
    try:
        with pr_service.lock(_file(board, project, "main_ci.lock")):
            where = state_path(board, project)
            state = pr_ci.read_json(where)
            state["prechecked"] = main
            pr_ci.write_file(where, json.dumps(state, indent=2, ensure_ascii=False))
    except pr_service.Busy:
        pass


def precheck(board: Board, project: str, github: Callable[[], GitHub], main: str) -> List[str]:
    """Runs the open pull requests' cheap checks against main under the precheck lock the pass poll also runs them in
    (ADR-0085), apart from the main lock, so main's pass goes on while a precheck runs; one that ran keeps main as
    prechecked. Raises pr_service.Busy when another precheck runs."""
    lines, ran = _checks(board, project, github, main, lambda: pr_notify.inbox_file(board, project))
    if ran:
        _prechecked(board, project, main)
    return lines


def poll(board: Board, project: str, github: Callable[[], GitHub],
         precheck: Optional[Callable[[str], None]] = None) -> List[str]:
    """One pass under the project's main lock: one conditional request for
    main's push runs, more only when the latest decided commit changes;
    raises pr_service.Busy when another pass runs. With precheck, a new main commit
    goes to it instead of being prechecked in the pass."""
    with pr_service.lock(_file(board, project, "main_ci.lock")):
        where = state_path(board, project)
        state = pr_ci.read_json(where)
        state["reran"] = infra_rerun.Reran(_file(board, project, "reran.json"), state.get("reran"))
        try:
            gh, inbox = infra_rerun.Cached(github()), pr_notify.inbox_file(board, project)
            state["flake"] = flake_rerun.for_project(board, project, lambda: gh, pr_ci.send_texts)
        except (TaskError, ProjectError) as exc:
            return [f"error: main: {exc}"]
        try:
            runs = _runs(gh, state)
            lines = step(gh, state, runs, inbox)
            lines += _precheck(board, project, github, state, runs, inbox, precheck)
        except TaskError as exc:
            lines = [f"error: main: {exc}"]
        pr_ci.write_file(where, json.dumps({k: v for k, v in state.items() if k not in ("reran", "flake")},
                                           indent=2, ensure_ascii=False))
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
