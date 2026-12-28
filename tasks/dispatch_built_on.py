"""`dispatch built-on <sha>`: the running and unmerged jobs whose branch or runtime snapshot holds a bad commit, each with the command that stops or rebases it; runs git only, changes nothing."""

import subprocess
from pathlib import Path
from typing import Callable, List, Optional

from tasks import dispatch_env, dispatch_state
from tasks.dispatch_config import Config, DispatchError

GIT_TIMEOUT_S = 60
Say = Callable[[str], None]


def _git(run: Callable, root: Path, *args: str) -> subprocess.CompletedProcess:
    try:
        return run(["git", "-C", str(root), *args], capture_output=True, text=True, encoding="utf-8", errors="replace",
                   timeout=GIT_TIMEOUT_S)
    except (OSError, subprocess.SubprocessError) as exc:
        return subprocess.CompletedProcess(args, 128, "", str(exc))


def commit_in(run: Callable, root: Path, sha: str) -> Optional[str]:
    """The full sha of the commit in the repository at root, or None when it holds no such commit."""
    out = _git(run, root, "rev-parse", "-q", "--verify", f"{sha}^{{commit}}")
    full = (out.stdout or "").strip()
    return full if out.returncode == 0 and len(full) == 40 else None


def holds(run: Callable, root: Path, sha: str, ref: str) -> bool:
    """Whether ref in the repository at root has sha in its history; False when ref or sha is not there."""
    return _git(run, root, "merge-base", "--is-ancestor", sha, ref).returncode == 0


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
    if any(holds(run, cfg.repo, sha, ref) for ref in refs):
        return True
    tree = rec.get("worktree")
    return bool(tree) and Path(tree).is_dir() and holds(run, Path(tree), sha, "HEAD")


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
         live: Callable[[dict], bool] = dispatch_state.live, orch: Optional[Path] = None) -> List[str]:
    """One line per running or unmerged job (each item's newest record, not settled) that holds sha, naming where and the
    command; DispatchError when neither the project's repository nor the orchestrator checkout has the commit."""
    orch = orch or dispatch_env.main_root(dispatch_env.REPO_ROOT, run)
    in_repo, in_orch = commit_in(run, cfg.repo, sha), commit_in(run, orch, sha)
    if not in_repo and not in_orch:
        raise DispatchError(f"no commit {sha} in {cfg.repo} or in the orchestrator checkout {orch}")
    full = in_repo or in_orch
    lines = []
    for rec in dispatch_state.latest_per_item(records):
        if rec["state"] in dispatch_state.SETTLED or rec["state"] == "unreadable":
            continue
        running = rec["state"] == "running" and live(rec)
        where = []
        if in_repo and _branch_holds(run, cfg, rec, in_repo):
            where.append(f"branch {rec.get('branch')}")
        pinned = snapshot_sha(rec) if running else None
        if in_orch and pinned and holds(run, orch, in_orch, pinned):
            where.append(f"runtime snapshot {pinned[:12]}")
        if where:
            pr = f", #{rec['pr']}" if rec.get("pr") else ""
            lines.append(f"{rec['item']} ({'running' if running else rec['state']}{pr}): {' and '.join(where)} "
                         f"hold {full[:12]}: {fix_of(cfg, rec, full, running)}")
    return lines


def command(cfg: Config, sha: str, say: Say, run: Callable = subprocess.run,
            live: Callable[[dict], bool] = dispatch_state.live, orch: Optional[Path] = None) -> int:
    """Prints the jobs that hold sha, or that none does; 0 either way."""
    if not sha:
        raise DispatchError("built-on needs the commit: dispatch built-on <sha> --project P")
    found = jobs(cfg, dispatch_state.read_all(cfg.state_dir), sha, run, live, orch)
    for line in found:
        say(line)
    if not found:
        say(f"no running or unmerged job of {cfg.project} holds {sha[:12]}")
    return 0
