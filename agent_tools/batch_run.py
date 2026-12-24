"""A batch's one integration verify: its members merged onto the trunk in a throwaway local worktree under the project's state folder, the project's verify run through `turn`, a pass for each member on green and the breaking member found by halves on red; it never pushes and arms nothing."""

import subprocess
import sys
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable, List, Optional, Tuple

from agent_tools import precheck, precheck_hook, precheck_pass
from agent_tools.batch_pick import MIN, Member

IDENT = ["-c", "user.name=agent_tools batch", "-c", "user.email=batch@localhost"]
Git = Callable[[str, List[str]], Tuple[int, str]]
Turn = Callable[[str, Path], int]


class RunError(Exception):
    """The integration worktree cannot be made or cleaned; the message names the fix."""


@dataclass
class Result:
    ok: bool
    merged: List[Member] = field(default_factory=list)
    lines: List[str] = field(default_factory=list)


def git(repo: str, args: List[str]) -> Tuple[int, str]:
    return precheck.run_process(["git", "--no-optional-locks", "-C", str(repo), *args], str(repo))


def merge(tree: str, members: List[Member], run: Git = git) -> Tuple[List[Member], List[str]]:
    """The members merged one by one onto the tree's HEAD, each as its own merge commit; a member that conflicts is
    dropped, its merge aborted, with a line naming what it conflicts with."""
    merged, lines = [], []
    for member in members:
        code, out = run(tree, [*IDENT, "merge", "--no-ff", "--no-edit", "-m", f"batch: {member.name}", member.head])
        if code == 0:
            merged.append(member)
            continue
        if run(tree, ["merge", "--abort"])[0] != 0 and run(tree, ["reset", "--hard", "HEAD"])[0] != 0:
            raise RunError(f"cannot undo the failed merge of {member.name} in {tree}: {out.strip()[:200]}")
        against = ", ".join(m.name for m in merged) or "the trunk"
        lines.append(f"{member.name}: dropped, its merge conflicts with {against}; verify it on its own")
    return merged, lines


def fetch(root: str, members: List[Member], run: Git = git) -> List[str]:
    """Each pull request head this clone lacks, fetched from origin by its pull ref without writing a ref or
    FETCH_HEAD; a line for each head still missing."""
    lines = []
    for member in members:
        if run(root, ["cat-file", "-e", f"{member.head}^{{commit}}"])[0] == 0 or member.pr is None:
            continue
        run(root, ["fetch", "--no-tags", "--no-write-fetch-head", "origin", f"refs/pull/{member.pr}/head"])
        if run(root, ["cat-file", "-e", f"{member.head}^{{commit}}"])[0] != 0:
            lines.append(f"{member.name}: cannot read {member.head[:12]} after a fetch of refs/pull/{member.pr}/head")
    return lines


@dataclass
class Integration:
    """Where and onto what a batch is merged, and how its verify runs."""
    root: str
    state: Path
    trunk: str
    turn: Turn
    run: Git = git
    count: int = 0

    def verify(self, members: List[Member]) -> Result:
        """The members merged onto the trunk in a new worktree and the verify run there once when at least MIN
        merge (or the one member a bisect step asks for); the worktree removed after."""
        self.count += 1
        tree = self.state / f"batch-{int(time.time())}-{self.count}"
        code, out = self.run(self.root, ["worktree", "add", "--detach", str(tree), self.trunk])
        if code != 0:
            raise RunError(f"cannot add the integration worktree {tree}: {out.strip()[:200]}")
        try:
            merged, lines = merge(str(tree), members, self.run)
            if len(merged) < min(MIN, len(members)) or not merged:
                return Result(False, merged, lines + ["too few members merge onto the trunk to verify them together"])
            names = ", ".join(m.name for m in merged)
            rc = self.turn(str(tree), self.state / f"{tree.name}.result")
            return Result(rc == 0, merged, lines + [f"verify of {names} on {self.trunk}: exit {rc}"])
        finally:
            self.run(self.root, ["worktree", "remove", "--force", str(tree)])


def bisect(members: List[Member], verify: Callable[[List[Member]], bool],
           known: Callable[[Member], Optional[bool]] = lambda m: None) -> Tuple[List[Member], str]:
    """The members that break a red batch: each half verified in turn (a single member's known result reused), the
    first red half searched; when both halves pass alone, the members fail only together."""
    if len(members) == 1:
        return members, f"{members[0].name} fails the verify"
    half = len(members) // 2
    for part in (members[:half], members[half:]):
        found = known(part[0]) if len(part) == 1 else None
        if not (found if found is not None else verify(part)):
            return bisect(part, verify, known)
    names = " and ".join(m.name for m in members)
    return members, f"{names} pass apart and fail together"


def turn_runner(project: str, extra: List[str], env: Optional[dict] = None) -> Turn:
    """The project's verify through `agent_tools turn` in the tree, so it takes the build slot, the memory floor and
    the test lock as any verify does."""
    def run(tree: str, result: Path) -> int:
        argv = [sys.executable, "-m", "agent_tools", "turn", "--project", project, "--repo", tree,
                "--result", str(result), "--", *extra]
        return subprocess.run(argv, cwd=precheck_hook.own_root(), env=env, check=False).returncode
    return run


def known_pass(scope: dict, window: float, clock=time.time) -> Callable[[Member], Optional[bool]]:
    """A member's own result when a fresh batch pass holds its worktree at its head: green, else unknown."""
    def known(member: Member) -> Optional[bool]:
        path = precheck_pass.verified(member.top, scope, member.head) if member.top else None
        return True if path is not None and precheck_pass.fresh(path, clock(), int(window)) else None
    return known


def record(members: List[Member], scope: dict, pre_push: Callable[[Member], Tuple[int, List[str]]],
           clock=time.time) -> List[str]:
    """A batch pass for each member whose worktree still holds its head with a clean tree, then its pre-push
    precheck, which stores its own pass on success; a line for each."""
    lines = []
    for m in members:
        path = precheck_pass.verified(m.top, scope, m.head) if m.top else None
        if path is None:
            where = f"its worktree {m.top} is not at {m.head[:12]} with a clean tree" if m.top else \
                f"no local worktree holds {m.head[:12]}"
            lines.append(f"{m.name}: no batch pass, {where}; its own verify runs in full")
            continue
        precheck_pass.keep(path, clock())
        status, out = pre_push(m) if m.branch else (1, ["no branch to push"])
        said = "its pre-push precheck passed too" if status == 0 else \
            f"its pre-push precheck did not pass, so its push checks again ({(out or [''])[-1][:120]})"
        lines.append(f"{m.name}: batch pass for {m.head[:12]}; {said}")
    return lines


def push_line(member: Member) -> str:
    """The pre-push stdin line of a plain `git push` of the member's branch to the same name."""
    ref = f"refs/heads/{member.branch}"
    return f"{ref} {member.head} {ref} {precheck_hook.ZERO}"
