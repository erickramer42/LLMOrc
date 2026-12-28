"""`dispatch built-on <sha>`: the running and unmerged jobs whose branch or runtime snapshot holds a bad commit, each with the command that stops or rebases it; runs git only: one fetch of origin in the project's repository, then reads."""

import subprocess
from pathlib import Path
from typing import Callable, Iterable, List, NamedTuple, Optional

from tasks import dispatch_env, dispatch_state
from tasks.dispatch_config import Config, DispatchError

GIT_TIMEOUT_S = 60
FETCH_TIMEOUT_S = 120
Say = Callable[[str], None]


class Unchecked(Exception):
    """A git check that could not tell whether a ref holds the commit (a timeout, exit 128 on a ref that is there); its
    text is git's last line."""


class Found(NamedTuple):
    held: List[str]
    unchecked: List[str]


def _git(run: Callable, root: Path, *args: str, timeout: int = GIT_TIMEOUT_S) -> subprocess.CompletedProcess:
    try:
        return run(["git", "-C", str(root), *args], capture_output=True, text=True, encoding="utf-8", errors="replace",
                   timeout=timeout)
    except (OSError, subprocess.SubprocessError) as exc:
        return subprocess.CompletedProcess(args, 128, "", str(exc))


def _last_line(out: subprocess.CompletedProcess, lead: str = "") -> str:
    """git's last line (its error output first), the last one starting with lead when one does."""
    for text in (out.stderr, out.stdout):
        lines = [line.strip() for line in (text or "").splitlines() if line.strip()]
        if lines:
            return ([line for line in lines if line.startswith(lead)] or lines)[-1]
    return f"git exited {out.returncode}"


def fetch(run: Callable, root: Path) -> Optional[str]:
    """Fetches origin in the repository at root: None when it did, else git's last fatal line (else its last line)."""
    out = _git(run, root, "fetch", "--quiet", "origin", timeout=FETCH_TIMEOUT_S)
    return None if out.returncode == 0 else _last_line(out, "fatal:")


def commit_in(run: Callable, root: Path, sha: str) -> Optional[str]:
    """The full sha of the commit in the repository at root, or None when it holds no such commit."""
    out = _git(run, root, "rev-parse", "-q", "--verify", f"{sha}^{{commit}}")
    full = (out.stdout or "").strip()
    return full if out.returncode == 0 and len(full) == 40 else None


def holds(run: Callable, root: Path, sha: str, ref: str) -> bool:
    """Whether ref in the repository at root has sha in its history: git's no (exit 1) or a ref that is not there (by
    rev-parse alone) is False; any other result (a timeout, exit 128 on a ref that is there) raises Unchecked."""
    out = _git(run, root, "merge-base", "--is-ancestor", sha, ref)
    if out.returncode in (0, 1):
        return out.returncode == 0
    if _git(run, root, "rev-parse", "-q", "--verify", f"{ref}^{{commit}}").returncode == 1:
        return False
    raise Unchecked(_last_line(out))


def _any_holds(checks: Iterable[Callable[[], bool]]) -> bool:
    """True when a check holds; else the first Unchecked when a check could not tell; else False."""
    missed = None
    for check in checks:
        try:
            if check():
                return True
        except Unchecked as exc:
            missed = missed or exc
    if missed:
        raise missed
    return False


def snapshot_sha(rec: dict) -> Optional[str]:
    """The commit the job's runtime snapshot was made at: its marker file, else the folder's name (the sha's first 12)."""
    runtime = rec.get("runtime")
    if not runtime:
        return None
    try:
        text = (Path(runtime) / dispatch_env.MARKER).read_text(encoding="utf-8").strip()
    except OSError:
        text = ""
    return text or Path(runtime).name


def _branch_holds(run: Callable, cfg: Config, rec: dict, sha: str) -> bool:
    branch = rec.get("branch") or ""
    refs = [f"refs/remotes/origin/{branch}", f"refs/heads/{branch}"] if branch else []
    checks = [lambda ref=ref: holds(run, cfg.repo, sha, ref) for ref in refs]
    tree = rec.get("worktree")
    if tree and Path(tree).is_dir():
        checks.append(lambda: holds(run, Path(tree), sha, "HEAD"))
    return _any_holds(checks)


def fix_of(cfg: Config, rec: dict, sha: str, running: bool) -> str:
    """The command for the job: stop a running one (its stopped record is named again with its rebase); a fix round that
    rebases an open pull request; a requeue, which starts afresh off the trunk, for a job with no pull request."""
    tail = f"--project {cfg.project} --why \"built on {sha[:12]}\""
    if running:
        return f"python -m tasks dispatch stop {rec['item']} {tail}"
    if rec.get("pr"):
        return (f"python -m tasks dispatch fix {rec['pr']} --project {cfg.project} --note \"rebase onto origin/{cfg.trunk} "
                f"once {sha[:12]} is reverted there\"")
    return f"python -m tasks dispatch requeue {rec['item']} {tail}"


def jobs(cfg: Config, records: List[dict], sha: str, run: Callable = subprocess.run,
         live: Callable[[dict], bool] = dispatch_state.live, orch: Optional[Path] = None) -> Found:
    """One held line per running or unmerged job (each item's newest record, not settled) that holds sha, naming where and
    the command, and one unchecked line per job that holds it nowhere git could tell and that git could not check
    somewhere; DispatchError when neither the project's repository nor the orchestrator checkout has the commit."""
    orch = orch or dispatch_env.main_root(dispatch_env.REPO_ROOT, run)
    in_repo, in_orch = commit_in(run, cfg.repo, sha), commit_in(run, orch, sha)
    if not in_repo and not in_orch:
        raise DispatchError(f"no commit {sha} in {cfg.repo} or in the orchestrator checkout {orch}")
    full = in_repo or in_orch
    found = Found([], [])
    for rec in dispatch_state.latest_per_item(records):
        if rec["state"] in dispatch_state.SETTLED or rec["state"] == "unreadable":
            continue
        running = rec["state"] == "running" and live(rec)
        where, missed = [], None
        if in_repo:
            try:
                if _branch_holds(run, cfg, rec, in_repo):
                    where.append(f"branch {rec.get('branch')}")
            except Unchecked as exc:
                missed = exc
        pinned = snapshot_sha(rec) if running else None
        if in_orch and pinned:
            try:
                if holds(run, orch, in_orch, pinned):
                    where.append(f"runtime snapshot {pinned[:12]}")
            except Unchecked as exc:
                missed = missed or exc
        pr = f", #{rec['pr']}" if rec.get("pr") else ""
        head = f"{rec['item']} ({'running' if running else rec['state']}{pr})"
        if where:
            found.held.append(f"{head}: {' and '.join(where)} hold {full[:12]}: {fix_of(cfg, rec, full, running)}")
        elif missed:
            found.unchecked.append(f"{head}: could not be checked: {missed}")
    return found


def command(cfg: Config, sha: str, say: Say, run: Callable = subprocess.run,
            live: Callable[[dict], bool] = dispatch_state.live, orch: Optional[Path] = None) -> int:
    """Fetches origin in the project's repository (when that fails, says its branches are as of the last fetch), then
    prints the jobs that hold sha and those that could not be checked, closing with their count, or that none holds it;
    0 either way."""
    if not sha:
        raise DispatchError("built-on needs the commit: dispatch built-on <sha> --project P")
    failed = fetch(run, cfg.repo)
    if failed:
        say(f"the fetch of origin in {cfg.repo} failed ({failed}): origin's branches are as of the last fetch")
    found = jobs(cfg, dispatch_state.read_all(cfg.state_dir), sha, run, live, orch)
    for line in found.held + found.unchecked:
        say(line)
    n = len(found.unchecked)
    if n:
        say(f"{n} running or unmerged job{'s' if n > 1 else ''} of {cfg.project} not checked: "
            f"{'it' if n == 1 else 'each'} may hold {sha[:12]}")
    elif not found.held:
        say(f"no running or unmerged job of {cfg.project} holds {sha[:12]}")
    return 0
