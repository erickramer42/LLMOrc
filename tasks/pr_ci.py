"""CI results pushed to the agent sessions waiting on them, a run that failed only on infrastructure rerun once first (ADR-0013); GitHub only through pr_github's client, sessions only through pr_notify's pipe."""

import json
import os
import re
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Callable, Dict, List, Optional, Tuple

from tasks import flake_rerun, infra_rerun, lane_route, no_runner, pipe_inbox, pr_notify, pr_service
from tasks.board import STAMP, Board, TaskError
from tasks.lane_route import LaneOf
from tasks.pr_github import PASSED_CHECKS, GitHub, newest_workflow_runs
from tasks.projects import ProjectError

SHA = re.compile(r"^[0-9a-f]{40}$")
WAIT_HOURS = 12
REGISTER_WAIT_S = 30.0
DISPATCH = "workflow_dispatch"
DISPATCH_LEAD_S = 120
WAITING, SUPERSEDED, GREEN, RED, STALE = "waiting", "superseded", "green", "red", "stale"
COPIES_KEPT = 50
KEPT = ("id", "workflow_id", "name", "head_sha", "status", "conclusion", "created_at",
        "run_attempt", "event")


def _file(board: Board, project: str, suffix: str) -> Path:
    return board.dir.parent / "pr_watch" / f"{project}.{suffix}"


def waiters_path(board: Board, project: str) -> Path:
    return _file(board, project, "ci_waiters.jsonl")


def log_path(board: Board, project: str) -> Path:
    return _file(board, project, "ci.log")


def _stamp(now: datetime) -> str:
    return now.astimezone(timezone.utc).strftime(STAMP)


def waiter(session: str, branch: str, sha: str, run_id: Optional[int], now: datetime,
           dispatch: bool = False) -> dict:
    """The line one waiter adds, for the dispatched runs at the commit when dispatch; raises
    TaskError on a field pr-ci could not use."""
    if not session or not Path(session).is_absolute():
        raise TaskError(f"--session takes the absolute path of the session's inbox file, "
                        f"not {session!r}")
    if not branch.strip():
        raise TaskError("--branch is empty")
    if not SHA.match(sha):
        raise TaskError(f"--sha takes the full 40-character lowercase commit, not {sha!r}")
    if run_id is not None and run_id <= 0:
        raise TaskError(f"--run-id takes a workflow run id, not {run_id}")
    line = {"session": session, "branch": branch, "sha": sha}
    return {**line, **({"run_id": run_id} if run_id is not None else {}),
            **({"dispatch": True} if dispatch else {}), "registered_utc": _stamp(now)}


def _append(board: Board, project: str, line: dict, wait_s: float, once: bool) -> Optional[Path]:
    where = waiters_path(board, project)
    deadline = time.monotonic() + wait_s
    while True:
        try:
            with pr_service.lock(_file(board, project, "ci.lock")):
                if once and where.is_file() and any(
                        (w["branch"], w["sha"], bool(w.get("dispatch")))
                        == (line["branch"], line["sha"], bool(line.get("dispatch")))
                        for w in _parse(where.read_text(encoding="utf-8"))[0]):
                    return None
                with open(where, "a", encoding="utf-8", newline="\n") as out:
                    out.write(json.dumps(line, separators=(",", ":")) + "\n")
                return where
        except pr_service.Busy:
            if time.monotonic() >= deadline:
                raise
            time.sleep(0.5)


def register(board: Board, project: str, line: dict, wait_s: float = REGISTER_WAIT_S) -> Path:
    """Appends the waiter under the pass's lock, waiting up to wait_s for a
    running pass; raises pr_service.Busy past that."""
    return _append(board, project, line, wait_s, False)


def register_once(board: Board, project: str, line: dict, wait_s: float = REGISTER_WAIT_S) -> bool:
    """register unless a waiter for the line's branch at its commit is already
    kept, whoever it is for; False then."""
    return _append(board, project, line, wait_s, True) is not None


def _parse(raw: str) -> Tuple[List[dict], List[str]]:
    waiters, errors = [], []
    for number, text in enumerate(raw.splitlines(), 1):
        if not text.strip():
            continue
        try:
            got = json.loads(text)
            datetime.strptime(str(got["registered_utc"]), STAMP)
            waiters.append(dict(waiter(got["session"], got["branch"], got["sha"],
                                       got.get("run_id"), datetime.now(timezone.utc),
                                       got.get("dispatch") is True),
                                registered_utc=str(got["registered_utc"])))
        except (ValueError, KeyError, TypeError, AttributeError, TaskError) as exc:
            errors.append(f"error: ci: waiter line {number} dropped ({type(exc).__name__}: "
                          f"{str(exc)[:120]})")
    return waiters, errors


def latest(waiters: List[dict], fallback: Optional[Path] = None) -> Tuple[List[dict], List[str]]:
    """The waiters left once a later line for the same branch at another commit
    drops the earlier ones (a dispatch waiter never drops or is dropped so),
    repeats of a line drop, and a line for the project's own inbox drops
    beside a session's line of the same kind for the same branch and commit
    (that session's result is copied to the inbox)."""
    newest = {w["branch"]: w["sha"] for w in waiters if not w.get("dispatch")}
    owned = {(w["branch"], w["sha"], bool(w.get("dispatch"))) for w in waiters
             if fallback is None or Path(w["session"]) != fallback}
    out, seen, lines = [], set(), []
    for w in waiters:
        same = (w["session"], w["branch"], w["sha"], w.get("run_id"), bool(w.get("dispatch")))
        if not w.get("dispatch") and w["sha"] != newest[w["branch"]]:
            lines.append(f"dropped: {_name(w)}, superseded by {newest[w['branch']][:12]}")
        elif same not in seen and not (fallback is not None and Path(w["session"]) == fallback
                                       and (w["branch"], w["sha"], bool(w.get("dispatch"))) in owned):
            seen.add(same)
            out.append(w)
    return out, lines


def judge(w: dict, runs: List[dict], now: datetime) -> Tuple[str, List[dict]]:
    """What the branch's runs say of the waiter: superseded when its commit
    has runs and a run at another commit was created after them all and
    after it registered; green or red once the newest run of each workflow
    at its commit (only its run_id when given; for a dispatch waiter only the
    workflow_dispatch runs created up to DISPATCH_LEAD_S before it registered
    or after, never superseded, and once one exists the newest run of each
    workflow of any other event at the commit too) finished; stale after
    WAIT_HOURS without that."""
    ours = [r.get("created_at") or "" for r in runs if r.get("head_sha") == w["sha"]]
    if not w.get("dispatch") and ours and any(r.get("head_sha") != w["sha"]
                    and (r.get("created_at") or "") > max(ours + [w["registered_utc"]])
                    for r in runs):
        return SUPERSEDED, []
    since = _registered(w)
    floor = _stamp(since - timedelta(seconds=DISPATCH_LEAD_S))
    at = [r for r in runs if r.get("head_sha") == w["sha"]]
    mine = [r for r in at if ("run_id" not in w or r.get("id") == w["run_id"])
            and (not w.get("dispatch") or (r.get("event") == DISPATCH
                                           and (r.get("created_at") or "") >= floor))]
    newest = list(newest_workflow_runs(mine).values())
    if w.get("dispatch") and newest:
        newest += newest_workflow_runs([r for r in at if r.get("event") != DISPATCH]).values()
    newest.sort(key=lambda r: r.get("id") or 0)
    if newest and all(r.get("status") == "completed" for r in newest):
        red = any(r.get("conclusion") not in PASSED_CHECKS for r in newest)
        return (RED if red else GREEN), newest
    if now - since >= timedelta(hours=WAIT_HOURS):
        return STALE, newest
    return WAITING, newest


def _registered(w: dict) -> datetime:
    return datetime.strptime(w["registered_utc"], STAMP).replace(tzinfo=timezone.utc)


def undecided(runs: List[dict], jobs: Dict[int, List[dict]]) -> bool:
    """True when every run that did not pass failed or was canceled with jobs
    canceled and no job failed or timed out (GitHub canceling a matrix job, or
    a job no runner took, on infrastructure is no red); False when a run's
    jobs could not be read."""
    bad = [r for r in runs if r.get("conclusion") not in PASSED_CHECKS]
    return bool(bad) and all(r.get("conclusion") in ("failure", "cancelled") and r["id"] in jobs and jobs[r["id"]]
                             and all(j.get("conclusion") == "cancelled" for j in jobs[r["id"]])
                             for r in bad)


def _name(w: dict) -> str:
    return f"{w['branch']}@{w['sha'][:12]}"


def repeated(runs: List[dict]) -> bool:
    """True when a run that did not pass is a rerun's attempt."""
    return any(r.get("conclusion") not in PASSED_CHECKS and int(r.get("run_attempt") or 1) >= 2
               for r in runs)


def text(w: dict, verdict: str, runs: List[dict], failed: Dict[int, List[str]], rerun: bool = False,
         twice: bool = False) -> str:
    ids = ",".join(str(r["id"]) for r in runs) or "none"
    if verdict == GREEN:
        return f"CI {ids} {_name(w)}: green"
    if verdict == STALE:
        return f"CI {ids} {_name(w)}: no finished run in {WAIT_HOURS} h; no longer waited on"
    jobs = [j for r in runs if r["id"] in failed
            for j in (failed[r["id"]] or [f"run {r['id']} {r['conclusion']}"])]
    note = (" " + infra_rerun.NOTE if rerun else "") + (", jobs canceled twice" if twice else "")
    return f"CI {ids} {_name(w)}: red{note}: {', '.join(jobs)}"


def _runs(gh: GitHub, branch: str, cache: dict) -> List[dict]:
    """The branch's runs, asked with the cached ETag; a 304 keeps the cache."""
    old = cache.get(branch) or {}
    etag, runs = gh.branch_runs(branch, old.get("etag"))
    if runs is None:
        return old.get("runs") or []
    cache[branch] = {"etag": etag, "runs": [{k: r.get(k) for k in KEPT} for r in runs]}
    return cache[branch]["runs"]


def lane_waiters(board: Board, project: str, branch: str) -> List[dict]:
    """The waiters registered on the branch: the sessions of its pull request's lane."""
    where = waiters_path(board, project)
    raw = where.read_text(encoding="utf-8") if where.is_file() else ""
    waiters, _ = _parse(raw)
    return [w for w in waiters if w.get("branch") == branch]


def read_json(where: Path) -> dict:
    try:
        got = json.loads(where.read_text(encoding="utf-8"))
        return got if isinstance(got, dict) else {}
    except (OSError, ValueError):
        return {}


def write_file(where: Path, data: str) -> None:
    part = where.with_name(where.name + ".part")
    part.write_text(data, encoding="utf-8", newline="\n")
    os.replace(part, where)


def send_texts(where: Path, contents: List[str]) -> str:
    """Sends the texts to the inbox file's session, or holds them while a coordinator's restart holds it; returns why
    not, or ""."""
    if pipe_inbox.held(where, contents):
        return ""
    inbox, why = pr_notify.read_inbox(where)
    if inbox is None:
        return why
    try:
        pr_notify.send(inbox["socket"], pr_notify.texts(inbox["token"], contents))
    except OSError as exc:
        return f"pipe {inbox['socket']} closed ({type(exc).__name__})"
    return ""


def _gone(w: dict) -> Optional[str]:
    """Why the waiter's own session cannot take it, or None: no inbox file, or
    one rewritten since it registered (the session was cleared or replaced)."""
    inbox, _ = pr_notify.read_inbox(Path(w["session"]))
    if inbox is None:
        return "gone"
    return "cleared" if str(inbox.get("written_utc") or "") > w["registered_utc"] else None


def _by_lane(spill: List[Tuple[dict, str, str]], lane_of: Optional[LaneOf], fallback: Optional[Path],
             lines: List[str], copies: Optional[List[str]]) -> List[Tuple[dict, str]]:
    """Sends each (waiter, text, why the session was passed over) to the inbox of the lane whose worktree
    holds the branch; returns what no lane took as (waiter, text) for the project's inbox, the lane
    file named beside the session when it too was gone."""
    left, groups = [], {}
    for w, said, why in spill:
        lane = lane_of(w["branch"]) if lane_of else None
        if lane is None or lane == Path(w["session"]) or lane == fallback:
            left.append((w, f"for {Path(w['session']).name} ({why}): {said}"))
        else:
            groups.setdefault(lane, []).append((w, said, why))
    for lane, group in groups.items():
        if send_texts(lane, [t for _, t, _ in group]):
            left += [(w, f"for {Path(w['session']).name} ({why}), {lane.name} (gone): {t}") for w, t, why in group]
            continue
        lines += [f"sent: {t}" for _, t, _ in group]
        if copies is not None:
            copies += [f"for {lane.name} ({Path(w['session']).name} {why}): {t}" for w, t, why in group]
    return left


def deliver(outbox: List[Tuple[dict, str]], fallback: Optional[Path],
            copies: Optional[List[str]] = None,
            lane_of: Optional[LaneOf] = None) -> Tuple[List[str], List[dict], str]:
    """Sends each text to its waiter's session, else to the inbox of the lane
    whose worktree holds the branch (lane_of), else to fallback with the
    session named. Returns the lines to log, the waiters left unsent and why.
    Each text a waiter's own session or a lane took is added to copies, named
    for that inbox, unless it is the fallback itself."""
    lines, passed = [], []
    own: Dict[str, List[Tuple[dict, str]]] = {}
    for w, said in outbox:
        why = _gone(w)
        if why == "cleared" and lane_of and lane_of(w["branch"]) == Path(w["session"]):
            why = None
        if why:
            passed.append((w, said, why))
        else:
            own.setdefault(w["session"], []).append((w, said))
    for session, group in own.items():
        if send_texts(Path(session), [t for _, t in group]):
            passed += [(w, t, "gone") for w, t in group]
        else:
            lines += [f"sent: {t}" for _, t in group]
            if copies is not None and Path(session) != fallback:
                copies += [f"for {Path(session).name}: {t}" for _, t in group]
    spill = _by_lane(passed, lane_of, fallback, lines, copies)
    if not spill:
        return lines, [], ""
    why = send_texts(fallback, [t for _, t in spill]) if fallback else "no notify.inbox_file"
    if why:
        return lines, [w for w, _ in spill], f"ci: {len(spill)} unsent, {why}"
    return lines + [f"sent: {t}" for _, t in spill], [], ""


def send_copies(fallback: Optional[Path], copies: List[str]) -> Tuple[List[str], str]:
    """Sends the copies of results to the project's inbox; returns those still
    unsent (the newest COPIES_KEPT) and why. A project with no inbox keeps none."""
    if not copies or fallback is None:
        return [], ""
    why = send_texts(fallback, copies)
    if not why:
        return [], ""
    return copies[-COPIES_KEPT:], f"ci: {len(copies)} copies unsent, {why}"


def _settle(gh: GitHub, waiters: List[dict], branches: Dict[str, List[dict]], now: datetime,
            reran: "infra_rerun.Reran", told: Optional[Dict[str, int]] = None,
            pending: Optional[Dict[int, str]] = None,
            flake: Optional["flake_rerun.Flake"] = None) -> Tuple[List[dict], List[Tuple[dict, str]], List[str]]:
    """Each waiter kept, each (waiter, text) to send and each line to log. A
    failed run whose jobs were all canceled, or whose failed jobs ran no step
    (no_runner.not_judged, whatever their conclusion), is told once as not
    judged and waited on; canceled jobs as an attempt of a rerun are red. A told key is added to told
    and to pending under its waiter's id, for the caller to undo when unsent."""
    told = {} if told is None else told
    pending = {} if pending is None else pending
    keep, outbox, lines = [], [], []
    for w in waiters:
        runs = branches.get(w["branch"])
        verdict, chosen = (WAITING, []) if runs is None else judge(w, runs, now)
        if verdict == SUPERSEDED:
            lines.append(f"dropped: {_name(w)}, a later commit's run started on {w['branch']}")
            continue
        if verdict == WAITING:
            keep.append(w)
            continue
        if verdict == RED and (infra_rerun.waiting(reran, chosen)
                               or infra_rerun.try_rerun(gh, reran, chosen, now, flake)):
            keep.append(w)
            continue
        try:
            jobs = {r["id"]: gh.red_jobs(r["id"]) for r in chosen
                    if verdict == RED and r.get("conclusion") not in PASSED_CHECKS}
        except TaskError as exc:
            keep.append(w)
            lines.append(f"error: ci: jobs of {_name(w)}: {exc}")
            continue
        failed = {rid: [j["name"] for j in js] for rid, js in jobs.items()}
        stuck = verdict == RED and bool(jobs) and all(no_runner.not_judged(js) for js in jobs.values())
        cancelled = verdict == RED and undecided(chosen, jobs)
        twice = cancelled and repeated(chosen) and not stuck
        if (cancelled or stuck) and not twice:
            ids = ",".join(str(r["id"]) for r in chosen)
            key = f"{_name(w)}:{ids}"
            if key not in told:
                told[key] = 1
                pending[id(w)] = key
                names = ", ".join(n for rid in failed for n in failed[rid])
                why = "jobs canceled" if cancelled else "no runner took the jobs"
                outbox.append((w, f"CI {ids} {_name(w)}: {why}, not judged: {names}"))
            if now - _registered(w) < timedelta(hours=WAIT_HOURS):
                keep.append(w)
                continue
            verdict = STALE
        outbox.append((w, text(w, verdict, chosen, failed, infra_rerun.after(reran, chosen), twice)))
    return keep, outbox, lines


def poll(board: Board, project: str, github: Callable[[], GitHub],
         now: Callable[[], datetime] = lambda: datetime.now(timezone.utc)) -> List[str]:
    """One pass under the project's CI lock: asks for each waited branch's runs
    (one conditional request each, none when nothing waits), sends each
    finished waiter its result once and keeps the rest; raises
    pr_service.Busy when another pass runs."""
    where = waiters_path(board, project)
    with pr_service.lock(_file(board, project, "ci.lock")):
        raw = where.read_text(encoding="utf-8") if where.is_file() else ""
        waiters, lines = _parse(raw)
        try:
            inbox = pr_notify.inbox_file(board, project)
        except ProjectError:
            inbox = None
        waiters, dropped = latest(waiters, inbox)
        lines += dropped
        state_file = _file(board, project, "ci_runs.json")
        state = read_json(state_file)
        pending = [str(t) for t in state.get("copies") or []]
        if not waiters:
            if raw:
                write_file(where, "")
            if not pending:
                return lines
        waited = sorted({w["branch"] for w in waiters})
        cache = {b: v for b, v in (state.get("branches") or {}).items() if b in waited}
        try:
            gh, fallback = (github() if waiters else None), pr_notify.inbox_file(board, project)
        except (TaskError, ProjectError) as exc:
            return lines + [f"error: ci: {exc}"]
        branches = {}
        for branch in waited:
            try:
                branches[branch] = _runs(gh, branch, cache)
            except TaskError as exc:
                lines.append(f"error: ci: runs of {branch}: {exc}")
        reran = infra_rerun.Reran(_file(board, project, "reran.json"), state.get("reran"))
        told = {str(k): 1 for k in (state.get("told") or [])}
        told_now: Dict[int, str] = {}
        flake = flake_rerun.for_project(board, project, lambda: gh, send_texts) if waiters else None
        keep, outbox, settled = _settle(gh, waiters, branches, now(), reran, told, told_now, flake=flake)
        made: List[str] = []
        sent, unsent, why = deliver(outbox, fallback, made, lane_route.inbox_of(board, project))
        copies, copy_why = send_copies(fallback, pending + made)
        why = why or copy_why
        lines += settled + sent + ([why] if why and why != state.get("unsent") else [])
        for w in unsent:
            told.pop(told_now.get(id(w), ""), None)
        left = {id(w) for w in keep + unsent}
        kept = [w for w in waiters if id(w) in left]
        tail = where.read_text(encoding="utf-8")[len(raw):] if where.is_file() else ""
        write_file(where, "".join(json.dumps(w, separators=(",", ":")) + "\n"
                              for w in kept) + tail)
        write_file(state_file, json.dumps({"branches": cache, "unsent": why or None,
                                           "copies": copies,
                                           "told": list(told)[-COPIES_KEPT:]}, indent=2))
    return lines
