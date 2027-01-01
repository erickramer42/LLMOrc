"""The sweep's branch prune: a remote dispatch/* branch, its job worktree and its local branch are deleted only when no work can be lost; every kept branch is listed with its reason (ADR-0143)."""

import subprocess
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Callable, List, Optional

from tasks import dispatch_job, dispatch_unpushed, stop_writes
from tasks.dispatch_config import Config
from tasks.dispatch_hub import Hub, HubError

PREFIX = "dispatch/"
MIRROR_KEY = "precheck.mirror"
EVERY_S = 6 * 3600
DAY_S = 86400


@dataclass
class Verdict:
    branch: str
    delete: bool
    why: str
    done: str = ""


def _git(repo: Path, run: Callable, *args: str):
    return run(["git", "-C", str(repo), *args], capture_output=True, text=True, encoding="utf-8", check=False)


def _lines(repo: Path, run: Callable, *args: str) -> Optional[List[str]]:
    out = _git(repo, run, *args)
    return [x for x in (out.stdout or "").splitlines() if x.strip()] if out.returncode == 0 else None


def mirror(cfg: Config, run: Callable) -> str:
    """The backup remote `precheck.mirror` names, or an empty string when none is set or it is origin."""
    got = _git(cfg.repo, run, "config", "--get", MIRROR_KEY)
    name = (got.stdout or "").strip() if got.returncode == 0 else ""
    return "" if name == "origin" else name


def _held(cfg: Config, tips: List[str], remotes: List[str], run: Callable, trunk: bool) -> Optional[int]:
    """How many commits of the tips are reachable from none of the given remotes (and the trunk when asked); None when git cannot count."""
    args = ["rev-list", "--count", *tips, "--not", *([f"origin/{cfg.trunk}"] if trunk else []), *[f"--remotes={r}" for r in remotes]]
    got = _git(cfg.repo, run, *args)
    text = (got.stdout or "").strip()
    return int(text) if got.returncode == 0 and text.isdigit() else None


def _pulls(hub: Hub, recs: List[dict], branch: str) -> tuple:
    """(merged, open numbers, the heads of the merged pull requests) for the branch from its records and GitHub; HubError when it
    cannot be read."""
    opened = hub.for_branch(branch)
    pulls = [hub.view(n) for n in sorted({r["pr"] for r in recs if r.get("pr")} | set(opened))]
    heads = {p["head"] for p in pulls if p["state"] == "MERGED"}
    return bool(heads) or any(r["state"] == "merged" for r in recs), opened, heads


def judge(cfg: Config, records: List[dict], hub: Hub, branch: str, stamp: int, run: Callable = subprocess.run) -> Verdict:
    """Delete or keep one remote branch, and why."""
    recs = [r for r in records if r.get("branch") == branch]
    if not recs:
        return Verdict(branch, False, "kept: no job record, not a dispatcher branch")
    if any(r["state"] in ("running", "queued", "unreadable") or r.get("queued") for r in recs):
        return Verdict(branch, False, "kept: a live job")
    try:
        merged, opened, heads = _pulls(hub, recs, branch)
    except HubError as exc:
        return Verdict(branch, False, f"kept: its pull request state cannot be read: {exc}")
    if opened:
        return Verdict(branch, False, f"kept: open pull request #{opened[0]}")
    local = _git(cfg.repo, run, "rev-parse", "--verify", "--quiet", f"refs/heads/{branch}").returncode == 0
    remotes = [m for m in (mirror(cfg, run),) if m]
    tips = [f"origin/{branch}", *([f"refs/heads/{branch}"] if local else [])]
    if merged:
        tip = (_lines(cfg.repo, run, "rev-parse", tips[0]) or [""])[0]
        if tip not in heads and (not remotes or _held(cfg, [tips[0]], remotes, run, False) != 0):
            return Verdict(branch, False, "kept: commits after the merge")
        lost = _held(cfg, tips[1:], ["origin", *remotes], run, True) if local else 0
        return Verdict(branch, True, "pull request merged") if lost == 0 else Verdict(branch, False, "kept: its local branch has commits origin and the backup lack")
    off = _held(cfg, tips, [], run, True)
    if off == 0:
        return Verdict(branch, True, "no open pull request, job ended, every commit is on the trunk")
    if off is None:
        return Verdict(branch, False, "kept: git could not count its commits")
    return _aged(cfg, branch, tips, remotes, stamp, off, run)


def _aged(cfg: Config, branch: str, tips: List[str], remotes: List[str], stamp: int, off: int, run: Callable) -> Verdict:
    """The rule for a branch with commits off the trunk: the backup remote holds every one of them and the last is older than branch_keep_days."""
    if not remotes:
        return Verdict(branch, False, f"kept: {off} commits are off the trunk and no backup remote is configured")
    if _held(cfg, tips, remotes, run, True) != 0:
        return Verdict(branch, False, f"kept: the backup remote does not hold its head ({off} commits off the trunk)")
    when = (_lines(cfg.repo, run, "log", "-1", "--format=%ct", tips[0]) or [""])[0]
    age = (stamp - int(when)) / DAY_S if when.isdigit() else 0.0
    if age < cfg.branch_keep_days:
        return Verdict(branch, False, f"kept: held by the backup remote, last commit {age:.1f} days old, under branch_keep_days {cfg.branch_keep_days}")
    return Verdict(branch, True, f"no open pull request, job ended, the backup remote holds its head, last commit {age:.0f} days old")


def plan(cfg: Config, records: List[dict], hub: Hub, run: Callable = subprocess.run, now: Optional[float] = None) -> List[Verdict]:
    """A verdict for each remote dispatch/* branch after a fetch of origin and the backup remote; nothing is deleted. Origin's fetch also
    prunes the tracking refs of dispatch/* branches gone from origin (GitHub deletes one at the merge), and no other tracking ref."""
    remotes = ["origin", *[m for m in (mirror(cfg, run),) if m]]
    for remote in remotes:
        _git(cfg.repo, run, "fetch", "--quiet", "--no-prune", remote)
    _git(cfg.repo, run, "fetch", "--quiet", "--prune", "origin", f"+refs/heads/{PREFIX}*:refs/remotes/origin/{PREFIX}*")
    found = _lines(cfg.repo, run, "for-each-ref", "--format=%(refname:short)", f"refs/remotes/origin/{PREFIX}") or []
    stamp = int(now if now is not None else time.time())
    return [judge(cfg, records, hub, name[len("origin/"):], stamp, run) for name in sorted(found)]


def _trees(records: List[dict], branch: str, run: Callable) -> List[str]:
    """The worktrees of the branch's records that stand on it and that no other item's record uses."""
    out = []
    for rec in records:
        tree = rec.get("worktree")
        if rec.get("branch") != branch or not tree or tree in out or not Path(tree).is_dir():
            continue
        if any(r.get("worktree") == tree and r.get("branch") != branch for r in records):
            continue
        on = _git(Path(tree), run, "rev-parse", "--abbrev-ref", "HEAD")
        if (on.stdout or "").strip() == branch:
            out.append(tree)
    return out


def _remove(cfg: Config, records: List[dict], verdict: Verdict, run: Callable) -> str:
    """The branch's worktrees (clean ones only), local branch and remote branch removed; what was done or why a step was kept."""
    try:
        stop_writes.check("dispatch branch prune", repo=str(cfg.repo))
    except stop_writes.WritesStopped as exc:
        return f"kept: writes are stopped: {exc}"
    steps = []
    for tree in _trees(records, verdict.branch, run):
        if dispatch_unpushed.dirty(Path(tree), run):
            return "kept: its worktree holds work"
        dispatch_job.release_worktree(cfg, Path(tree), run)
        if _git(cfg.repo, run, "worktree", "remove", tree).returncode != 0:
            return "kept: its worktree could not be removed"
        steps.append("worktree")
    if _git(cfg.repo, run, "rev-parse", "--verify", "--quiet", f"refs/heads/{verdict.branch}").returncode == 0:
        if _git(cfg.repo, run, "branch", "-D", verdict.branch).returncode == 0:
            steps.append("local branch")
    sent = _git(cfg.repo, run, "push", "--no-verify", "--quiet", "origin", "--delete", verdict.branch)
    if sent.returncode != 0:
        return f"kept: the remote branch delete failed: {' '.join((sent.stderr or '').split())[-200:]}"
    return ", ".join([*steps, "remote branch"])


def apply(cfg: Config, records: List[dict], hub: Hub, say: Callable[[str], object], run: Callable = subprocess.run,
          now: Optional[float] = None) -> List[Verdict]:
    """`plan`, then each delete verdict carried out and each kept branch said with its reason. The deletes are the dispatcher's own
    git calls, never through the agent deny hook; the stop-writes switch holds them."""
    verdicts = plan(cfg, records, hub, run, now)
    for v in verdicts:
        if v.delete:
            v.done = _remove(cfg, records, v, run)
            if v.done.startswith("kept:"):
                v.delete, v.why = False, v.done
        say(f"{v.branch}: {'deleted (' + v.done + '): ' + v.why if v.delete else v.why}")
    return verdicts


def report(verdicts: List[Verdict], say: Callable[[str], object]) -> None:
    """The dry run: each branch with what a sweep would do."""
    for v in verdicts:
        say(f"{v.branch}: {'would delete: ' + v.why if v.delete else v.why}")
    say(f"{sum(v.delete for v in verdicts)} would be deleted, {sum(not v.delete for v in verdicts)} kept")


def due(cfg: Config, now: Optional[float] = None) -> bool:
    """Whether the sweep's prune is due: it runs at most every EVERY_S seconds, marked in the state folder."""
    mark = cfg.state_dir / "prune.stamp"
    now = time.time() if now is None else now
    try:
        if now - float(mark.read_text(encoding="utf-8")) < EVERY_S:
            return False
    except (OSError, ValueError):
        pass
    mark.parent.mkdir(parents=True, exist_ok=True)
    mark.write_text(str(now), encoding="utf-8")
    return True
