"""Each open pull request merged with a new main and run through agent_tools precheck's cheap checks in a scratch repo over the clone's objects: no checkout, no model (ADR-0078)."""

import json
import os
import subprocess
import tempfile
from pathlib import Path
from typing import Callable, Dict, List, Optional, Tuple

from agent_tools import lane_config, precheck, precheck_caps
from tasks import dispatch_config, github_host, pr_ci, pr_review
from tasks.board import Board
from tasks.pr_github import GitHub
from tasks.projects import Project, ProjectError

IDENT = {"GIT_AUTHOR_NAME": "main-precheck", "GIT_AUTHOR_EMAIL": "main-precheck@localhost",
         "GIT_COMMITTER_NAME": "main-precheck", "GIT_COMMITTER_EMAIL": "main-precheck@localhost"}
FIXES = (("docs_size", "cut the file named or merge it into another doc"),
         ("filelength", "split the file named by purpose"),
         ("docs_lint", "fix the line named"),
         ("docs_only", "fix the line named"),
         ("comment_check", "fix the line named: remove the comment or make it a trap line, or space the = or comma as the message shows"),
         ("adr_check", "fix the line named in docs/decisions: a Status line, a supersede link, a registered sha or the README index row"),
         ("prose", "reword each refused line named; its fix is on the line"))
FALLBACK = "merge main into the branch and rerun python -m agent_tools precheck origin/main..HEAD"
Checker = Callable[[str, str], List[precheck.Result]]


def remote_url(proj: Project) -> str:
    return proj.clone_url()


def trunk_head(proj: Project, known: str, branch: str = "main") -> str:
    """The remote's current head of the branch the main runs watch, its objects fetched when the clone lacks them; the known commit when the remote cannot be read."""
    try:
        listed = proj.git("ls-remote", remote_url(proj), f"refs/heads/{branch}").split()
        tip = listed[0] if listed else ""
        if not pr_ci.SHA.match(tip):
            return known
        try:
            proj.resolve(tip)
        except ProjectError:
            proj.git("fetch", "--quiet", "--no-tags", "--no-write-fetch-head", remote_url(proj), tip)
        proj.resolve(tip)
        return tip
    except ProjectError:
        return known


def state_path(board: Board, project: str) -> Path:
    return pr_ci._file(board, project, "main_precheck.json")


def _git(root: Path, *args: str, ok: Tuple[int, ...] = (0,)) -> Tuple[int, str]:
    done = subprocess.run(["git", "--no-optional-locks", "-C", str(root), *args], capture_output=True,
                          env={**os.environ, **IDENT}, check=False)
    if done.returncode not in ok:
        raise ProjectError(f"git {' '.join(args[:2])} failed: {done.stderr.decode('utf-8', 'replace').strip()[:200]}")
    return done.returncode, done.stdout.decode("utf-8", "replace").strip()


def scratch(proj: Project, where: Path) -> None:
    """An empty repo at where that reads the clone's objects and writes its own."""
    _git(where, "init", "--quiet")
    objects = proj.git("rev-parse", "--path-format=absolute", "--git-path", "objects").strip()
    alternates = where / ".git" / "objects" / "info" / "alternates"
    alternates.parent.mkdir(parents=True, exist_ok=True)
    alternates.write_text(objects + "\n", encoding="utf-8", newline="\n")


def merged_commit(where: Path, main: str, head: str) -> Optional[str]:
    """A commit of the two merged and checked out in the scratch repo, or None when they conflict."""
    code, out = _git(where, "merge-tree", "--write-tree", "--no-messages", main, head, ok=(0, 1))
    if code == 1:
        if not pr_ci.SHA.match(out.splitlines()[0] if out else ""):
            raise ProjectError(f"git merge-tree failed: {out[:200]}")
        return None
    _, commit = _git(where, "commit-tree", out.splitlines()[0], "-p", main, "-p", head, "-m", "merge")
    _git(where, "update-ref", "HEAD", commit)
    _git(where, "read-tree", commit)
    _git(where, "checkout-index", "--all", "--force")
    return commit


def judge(main: str, head: str, check: Checker, proj: Project) -> Optional[List[precheck.Result]]:
    """The cheap checks of the pull request's head merged with main; None when the merge conflicts."""
    with tempfile.TemporaryDirectory(prefix="main_precheck_", ignore_cleanup_errors=True) as tmp:
        where = Path(tmp)
        scratch(proj, where)
        if merged_commit(where, main, head) is None:
            return None
        return check(str(where), main)


def trunk_sha(proj: Optional[Project]) -> str:
    """The commit of origin's copy of the project's dispatch trunk in its clone (the scratch repo reads the clone's
    objects, not its refs); empty when the trunk is main or unnamed, or the clone has no such ref."""
    if proj is None:
        return ""
    try:
        name = dispatch_config.load(proj.name).trunk
        return proj.git("rev-parse", "--verify", "--quiet", f"refs/remotes/origin/{name}^{{commit}}", ok=(0, 1)).strip() if name != "main" else ""
    except (dispatch_config.DispatchError, ProjectError, OSError, KeyError, AttributeError):
        return ""


def cheap(repo: str, main: str, proj: Optional[Project] = None) -> List[precheck.Result]:
    section = lane_config.precheck(proj) if proj else {}
    generated = None if section.get("parity") else section.get("generated")
    return precheck.check(repo, f"{main}..HEAD", tidy=False, test_paths=tuple(section.get("test_paths", ())),
                          generated=generated, checks=section.get("checks"), ui_sources=lane_config.ui_sources(proj) if proj else [],
                          ui_flows=lane_config.ui_flows(proj) if proj else [],
                          screens=section.get("screens"), caps=precheck_caps.options(section), trunk=trunk_sha(proj),
                          host=proj.github_host if proj else github_host.DEFAULT_HOST)


def checker_for(proj: Project) -> Checker:
    return lambda repo, main: cheap(repo, main, proj)


def failures(results: List[precheck.Result]) -> Dict[str, str]:
    """Each failed check's key (its name and first detail line) to the text for a lane."""
    out = {}
    for r in results:
        if r.status != "fail":
            continue
        first = r.detail[0] if r.detail else ""
        fix = next((f for name, f in FIXES if r.name.startswith(name)), "fix what the check names")
        out[f"{r.name}|{first}"] = f"{r.name} fails: {first}. Fix: {fix}, after merging main ({FALLBACK})"
    return out


def faults(results: List[precheck.Result]) -> Dict[str, str]:
    """Each check that did not run (a tool fault, no lane's to fix): its key to the text for the inbox."""
    out = {}
    for r in results:
        if r.status == "error":
            first = r.detail[0] if r.detail else "did not run"
            out[f"{r.name}|{first}"] = f"{r.name}: {first}"
    return out


def new_failures(before: Optional[dict], now: Dict[str, str]) -> List[str]:
    """The texts of failures the pull request did not have at its previous check."""
    known = set((before or {}).get("failing") or [])
    return [text for key, text in now.items() if key not in known]


def run(board: Board, project: str, main: str, github: Callable[[], GitHub], inbox: Optional[Path],
        check: Optional[Checker] = None, conflict: Optional[Callable] = None, branch: str = "main",
        merge: Optional[Callable] = None) -> List[str]:
    """Checks every open pull request merged with main, once per (main, head); messages the lane
    registered on the branch, else the project's inbox, for each new failure, one message per pull
    request; a pull request that conflicts goes to conflict(board, project, proj, pull, main, inbox) ->
    (lines, settled), one that merges goes with its results to merge(board, project, proj, pull, main, results,
    inbox, branch, pulls) -> (lines, warnings told like failures); raises TaskError or ProjectError when the pull requests
    or the clone cannot be read."""
    gh = github()
    proj = pr_review.github_project(board, project)
    check = check or checker_for(proj)
    pulls = gh.pulls()
    lines = pr_review.fetch(proj, pulls)
    main = trunk_head(proj, main, branch)
    try:
        proj.resolve(main)
    except ProjectError:
        proj.git("fetch", "--quiet", "--no-tags", remote_url(proj), main)
    where = state_path(board, project)
    state = pr_ci.read_json(where)
    seen = {str(p["number"]): (state.get("pulls") or {}).get(str(p["number"])) for p in pulls}
    for pull in pulls:
        key = str(pull["number"])
        before = seen[key]
        if before and before.get("main") == main and before.get("head") == pull["head"]:
            continue
        try:
            results = judge(main, pull["head"], check, proj)
        except (ProjectError, precheck.PrecheckError) as exc:
            lines.append(f"error: precheck #{key}: {exc}")
            seen[key] = before
            continue
        if results is None:
            handled, settled = conflict(board, project, proj, pull, main, inbox) if conflict else ([], True)
            lines += handled
            seen[key] = {"main": main if settled else None, "head": pull["head"],
                         "failing": (before or {}).get("failing") or []}
            continue
        now = failures(results)
        if merge:
            merged, held = merge(board, project, proj, pull, main, results, inbox, branch, pulls)
            lines += merged
            now.update(held)
        fresh = new_failures(before, now)
        sent = send(board, project, pull, main, fresh, inbox, lines) if fresh else True
        failing = list(now) if sent else [k for k in now if k in set((before or {}).get("failing") or [])]
        broken = faults(results)
        known = set((before or {}).get("faults") or [])
        fresh_faults = [t for k, t in broken.items() if k not in known]
        told = report_faults(pull, main, fresh_faults, inbox, lines) if fresh_faults else True
        kept = list(broken) if told else [k for k in broken if k in known]
        seen[key] = {"main": main if sent and told else None, "head": pull["head"], "failing": failing, "faults": kept}
    where.parent.mkdir(parents=True, exist_ok=True)
    pr_ci.write_file(where, json.dumps({"pulls": seen}, indent=2, ensure_ascii=False))
    return lines


def report_faults(pull: dict, main: str, fresh: List[str], inbox: Optional[Path], lines: List[str]) -> bool:
    where = f"#{pull['number']} {pull['head'][:8]} merged with main {main[:8]}"
    text = f"tool fault, precheck of {where}: " + "; ".join(fresh)
    why = pr_ci.send_texts(inbox, [text]) if inbox else "no notify.inbox_file"
    lines.append(f"sent: {text}" if not why else f"precheck #{pull['number']}: fault unsent, {why}")
    return not why


def send(board: Board, project: str, pull: dict, main: str, fresh: List[str], inbox: Optional[Path],
         lines: List[str]) -> bool:
    text = f"#{pull['number']} {pull['head'][:8]} merged with main {main[:8]}: " + "; ".join(fresh)
    waiters = pr_ci.lane_waiters(board, project, pull.get("branch") or "")
    if waiters:
        sent, unsent, why = pr_ci.deliver([(w, text) for w in waiters[:1]], inbox)
        lines += sent + ([why] if why else [])
        return not unsent
    if not inbox:
        lines.append(f"precheck #{pull['number']}: unsent, no notify.inbox_file")
        return False
    why = pr_ci.send_texts(inbox, [text])
    lines.append(f"sent: {text}" if not why else f"precheck #{pull['number']}: unsent, {why}")
    return not why
