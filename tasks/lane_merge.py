"""A lane's pull request behind main takes main by a plain merge and a push with no model, as a dispatch job's does (ADR-0143); held, with a warning to the lane, when the merge would put a doc over its line cap (ADR-0078)."""

import os
import subprocess
import tempfile
from pathlib import Path
from typing import Dict, List, Optional, Tuple

from agent_tools import lane_config, owner
from agent_tools.precheck import Result
from tasks import dispatch_event, dispatch_state, main_precheck, stop_writes
from tasks.board import Board
from tasks.dispatch_config import DispatchError
from tasks.projects import Project, ProjectError

KEY = "merge_main"
DOC_CHECKS = ("docs_size", "size-caps")
UNREAD = (owner.OwnerError, lane_config.LaneConfigError, DispatchError, OSError, ValueError, KeyError)


def _git(root: Path, *args: str, ok: Tuple[int, ...] = (0,)) -> Tuple[int, str]:
    done = subprocess.run(["git", "--no-optional-locks", "-C", str(root), *args], capture_output=True,
                          env={**os.environ, **main_precheck.IDENT}, check=False)
    if done.returncode not in ok:
        raise ProjectError(f"git {args[0]} failed: {done.stderr.decode('utf-8', 'replace').strip()[:200]}")
    return done.returncode, done.stdout.decode("utf-8", "replace").strip()


def doc_caps(results: List[Result]) -> List[str]:
    """The lines of the cap checks that name a doc page over its cap: every line of a failed docs-size script, the
    Markdown lines of size-caps, failed or warned."""
    out = []
    for r in results:
        if r.status not in ("fail", "warn") or not r.name.startswith(DOC_CHECKS):
            continue
        if r.name.startswith("docs_size"):
            out += r.detail[:1] or [f"{r.name} fails"]
        else:
            out += [d for d in r.detail if d.split(":", 1)[0].strip().lower().endswith(".md")]
    return out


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
    """A ready pull request on the trunk, its branch in the project's repository, whose head lacks main."""
    if pull.get("draft") or not pull.get("branch") or (pull.get("base_ref") or trunk) != trunk:
        return False
    if (pull.get("head_repo") or "").lower() != (proj.github or "").lower():
        return False
    code, _ = _git(proj.root, "merge-base", "--is-ancestor", main, pull["head"], ok=(0, 1))
    return code == 1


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
         inbox: Optional[Path], trunk: str = "main") -> Tuple[List[str], Dict[str, str]]:
    """For a lane's ready pull request behind main whose merge with main ran its cheap checks: (log lines, the
    warnings for the lane keyed like main_precheck.failures). A merge that puts a doc over its line cap is held and
    warned of; one with any other failed or unrun check is left to the failures the lane is told; a clean one is
    pushed and the lane told to pull it. Any other pull request gets ([], {})."""
    number, branch = pull["number"], pull.get("branch") or ""
    try:
        if not _candidate(proj, pull, main, trunk) or not lane_owned(board, project, proj, pull):
            return [], {}
    except (ProjectError, *UNREAD) as exc:
        return [f"merge main #{number}: not merged, lanes, jobs or commits not read: {exc}"], {}
    over = doc_caps(results)
    if over:
        text = (f"{trunk} {main[:8]} not merged into {branch} with no model: the merge would put a doc over its line "
                f"cap ({'; '.join(over)}). Fix: fold the doc under its cap, then merge {trunk} and push")
        return [f"merge main #{number}: held, a doc over its line cap"], {f"{KEY}|{over[0]}": text}
    if any(r.status in ("fail", "error") for r in results):
        return [f"merge main #{number}: not merged, the merged tree fails its checks"], {}
    try:
        commit = merge_push(proj, pull, main, trunk)
    except (ProjectError, stop_writes.WritesStopped) as exc:
        return [f"error: merge main #{number}: {exc}"], {}
    lines = [f"merged {trunk} {main[:8]} into #{number} {branch} at {commit[:12]}, no model"]
    main_precheck.send(board, project, pull, main, [f"{trunk} merged into {branch} at {commit[:12]} with no model; "
                                                   f"pull it before your next push"], inbox, lines)
    return lines, {}
