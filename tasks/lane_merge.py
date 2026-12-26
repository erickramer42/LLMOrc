"""A lane's pull request behind main takes main by a plain merge and a push with no model, as a dispatch job's does (ADR-0143), only for a project that sets merge_main and when the merge is needed; held, with a warning to the lane, when the merge would put a doc over its line cap (ADR-0078)."""

import os
import re
import subprocess
import tempfile
from pathlib import Path
from typing import Dict, List, Optional, Tuple

from agent_tools import owner
from agent_tools.precheck import Result
from tasks import dispatch_event, dispatch_orphan, dispatch_state, main_precheck, stop_writes
from tasks.board import Board
from tasks.dispatch_config import DispatchError
from tasks.projects import Project, ProjectError

KEY = "merge_main"
DOC_CHECKS = ("docs_size", "size-caps")
OVER = re.compile(r"\s*(?P<path>[^:]*\.md)\s*:\s*\d+ lines\b.*?(?:\bover\b\D*?(?P<over>\d+)|\blimit\D*?(?P<limit>\d+))",
                  re.IGNORECASE)
NOT_RUN = ("cannot run", "did not run")
UNREAD = (owner.OwnerError, *dispatch_orphan.LANES_UNREAD, DispatchError, KeyError)


def _git(root: Path, *args: str, ok: Tuple[int, ...] = (0,)) -> Tuple[int, str]:
    done = subprocess.run(["git", "--no-optional-locks", "-C", str(root), *args], capture_output=True,
                          env={**os.environ, **main_precheck.IDENT}, check=False)
    if done.returncode not in ok:
        raise ProjectError(f"git {args[0]} failed: {done.stderr.decode('utf-8', 'replace').strip()[:200]}")
    return done.returncode, done.stdout.decode("utf-8", "replace").strip()


def over_cap(line: str) -> Optional[Tuple[str, int]]:
    """The page and its cap a cap check's line names over its cap ("<page>.md: N lines, over ... M" or "..., limit
    M"); None for any other line, such as a page within its cap or a check that could not run."""
    m = OVER.match(line)
    return (m["path"].strip(), int(m["over"] or m["limit"])) if m else None


def doc_caps(results: List[Result]) -> List[str]:
    """The lines of the cap checks, failed or warned (a docs-size script, size-caps), that name a doc page over its
    cap."""
    return [d for r in results if r.status in ("fail", "warn") and r.name.startswith(DOC_CHECKS)
            for d in r.detail if over_cap(d)]


def lines_at(root: Path, commit: str, path: str) -> int:
    """The page's line count at the commit, as docs_size counts it; 0 where the commit has no such page."""
    done = subprocess.run(["git", "--no-optional-locks", "-C", str(root), "show", f"{commit}:{path}"],
                          capture_output=True, check=False)
    if done.returncode:
        if b"exists on disk, but not in" in done.stderr or b"does not exist in" in done.stderr:
            return 0
        raise ProjectError(f"git show {commit[:8]}:{path} failed: "
                           f"{done.stderr.decode('utf-8', 'replace').strip()[:200]}")
    data = done.stdout
    return data.count(b"\n") + (1 if data and not data.endswith(b"\n") else 0)


def put_over(proj: Project, main: str, results: List[Result]) -> List[str]:
    """The doc lines of the merged tree's cap checks whose page the merge puts over its cap: over in the merged tree
    and within it at main. A page already over its cap at main is main's, not the merge's."""
    return [d for d in doc_caps(results) if lines_at(proj.root, main, over_cap(d)[0]) <= over_cap(d)[1]]


def not_run(results: List[Result]) -> List[str]:
    """Each check that could not run, by name and first line: an error, or a warning that it cannot run."""
    return [f"{r.name}: {r.detail[0] if r.detail else 'did not run'}" for r in results
            if r.status == "error" or (r.detail and r.detail[0].startswith(NOT_RUN))]


def _dispatched(board: Board, project: str, number: int, branch: str) -> bool:
    """Whether a dispatch job's record names the pull request or its branch: the dispatcher merges its own (ADR-0143)."""
    cfg = dispatch_event.load(board, project)
    if cfg is None:
        return False
    return dispatch_state.for_pr(dispatch_state.read_all(cfg.state_dir), number) is not None or \
        dispatch_event.by_branch(cfg, branch) is not None


def lane_owned(board: Board, project: str, proj: Project, pull: dict) -> bool:
    """Whether a lane holds the pull request (a Sessions row or Open line names its number or branch) and no
    dispatch job does."""
    rows, segments = owner.lanes_for(proj, pull["branch"], pull["number"])
    return bool(rows or segments) and not _dispatched(board, project, pull["number"], pull["branch"])


def _candidate(proj: Project, pull: dict, main: str, trunk: str) -> bool:
    """An open pull request on the trunk, a draft too (a lane's sits as one under review_then_ready), its branch in
    the project's repository, whose head lacks main; the push's read-back of the branch guards a lane mid-push."""
    if not pull.get("branch") or (pull.get("base_ref") or trunk) != trunk:
        return False
    if (pull.get("head_repo") or "").lower() != (proj.github or "").lower():
        return False
    code, _ = _git(proj.root, "merge-base", "--is-ancestor", main, pull["head"], ok=(0, 1))
    return code == 1


def next_in_order(pull: dict, pulls: Optional[List[dict]], trunk: str) -> bool:
    """Whether no lower-numbered open pull request, a draft too, goes into the trunk: merge order is by number, as
    pr_ready keeps it. False when the open pull requests were not given."""
    if pulls is None:
        return False
    return not any(p["number"] < pull["number"] and (p.get("base_ref") or trunk) == trunk for p in pulls)


def _changed(root: Path, base: str, tip: str) -> set:
    return set(_git(root, "diff", "--name-only", "--no-renames", base, tip)[1].splitlines())


def shares_files(proj: Project, pull: dict, main: str) -> bool:
    """Whether the main commits since the pull request's base changed a file the pull request changes."""
    base = _git(proj.root, "merge-base", main, pull["head"])[1]
    return bool(_changed(proj.root, base, main) & _changed(proj.root, base, pull["head"]))


def needed(proj: Project, pull: dict, main: str, pulls: Optional[List[dict]], trunk: str) -> bool:
    """Whether the merge is wanted now: the pull request is next in merge order, or main changed a file it changes.
    Each push restarts a project's full CI, so a pull request that is neither waits."""
    return next_in_order(pull, pulls, trunk) or shares_files(proj, pull, main)


def _remote_head(where: Path, url: str, branch: str) -> str:
    return _git(where, "ls-remote", url, f"refs/heads/{branch}")[1].split("\t", 1)[0].strip()


def merge_push(proj: Project, pull: dict, main: str, trunk: str) -> str:
    """The merge of main into the branch's head committed in a scratch repo over the clone's objects and pushed, the
    branch first read back at the head the checks ran on; its commit. Raises ProjectError on a conflict, a moved
    branch or a push that did not land, and WritesStopped under the stop switch."""
    head, branch = pull["head"], pull["branch"]
    with tempfile.TemporaryDirectory(prefix="lane_merge_", ignore_cleanup_errors=True) as tmp:
        where = Path(tmp)
        main_precheck.scratch(proj, where)
        code, out = _git(where, "merge-tree", "--write-tree", "--no-messages", head, main, ok=(0, 1))
        if code == 1:
            raise ProjectError(f"{branch} conflicts with {trunk} {main[:8]}")
        _, commit = _git(where, "commit-tree", out.splitlines()[0], "-p", head, "-p", main,
                         "-m", f"chore(merge): merge {trunk} into {branch}")
        stop_writes.check("lane merge main push", getattr(proj, "name", None))
        url = proj.git("remote", "get-url", "origin").strip()
        if _remote_head(where, url, branch) != head:
            raise ProjectError(f"{branch} moved since {head[:8]}")
        _git(where, "push", "-q", url, f"{commit}:refs/heads/{branch}")
        if _remote_head(where, url, branch) != commit:
            raise ProjectError(f"the push of {commit[:12]} did not land on {branch}")
    return commit


def step(board: Board, project: str, proj: Project, pull: dict, main: str, results: List[Result],
         inbox: Optional[Path], trunk: str = "main",
         pulls: Optional[List[dict]] = None) -> Tuple[List[str], Dict[str, str]]:
    """For a lane's pull request behind main, a draft too, whose merge with main ran its cheap checks: (log lines,
    the warnings for the lane keyed like main_precheck.failures). Only for a project that sets merge_main (off by
    default); only when the pull request is next in merge order among the open ones (`pulls`) or main changed a file
    it changes; never while a live lane is busy on it (dispatch_orphan.holding). A merge that puts a doc over its line cap (over in
    the merged tree, within it at main) is held and warned of; one with a check that could not run is not merged,
    the line naming it; one with any other failed check is left to the failures the lane is told; a clean one is
    pushed and the lane told to pull it. Any other pull request gets ([], {})."""
    number, branch = pull["number"], pull.get("branch") or ""
    if not getattr(proj, "merge_main", False):
        return [], {}
    try:
        if not _candidate(proj, pull, main, trunk) or not lane_owned(board, project, proj, pull):
            return [], {}
        if not needed(proj, pull, main, pulls, trunk) or dispatch_orphan.holding(proj, number, branch):
            return [], {}
        over = put_over(proj, main, results)
    except (ProjectError, *UNREAD) as exc:
        return [f"merge main #{number}: not merged, lanes, jobs or commits not read: {exc}"], {}
    if over:
        text = (f"{trunk} {main[:8]} not merged into {branch} with no model: the merge would put a doc over its line "
                f"cap ({'; '.join(over)}). Fix: fold the doc under its cap, then merge {trunk} and push")
        return [f"merge main #{number}: held, a doc over its line cap"], {f"{KEY}|{over[0]}": text}
    unrun = not_run(results)
    if unrun:
        return [f"merge main #{number}: not merged, a check could not run: {'; '.join(unrun)}"], {}
    if any(r.status == "fail" for r in results):
        return [f"merge main #{number}: not merged, the merged tree fails its checks"], {}
    try:
        commit = merge_push(proj, pull, main, trunk)
    except (ProjectError, stop_writes.WritesStopped) as exc:
        return [f"error: merge main #{number}: {exc}"], {}
    lines = [f"merged {trunk} {main[:8]} into #{number} {branch} at {commit[:12]}, no model"]
    main_precheck.send(board, project, pull, main, [f"{trunk} merged into {branch} at {commit[:12]} with no model; "
                                                   f"pull it before your next push"], inbox, lines)
    return lines, {}
