"""A batch's one integration verify: its members merged onto the trunk in a throwaway local worktree under the project's state folder, the project's verify run through `turn`, a pass for each member on green and the breaking members found by halves on red; it never pushes and arms nothing."""

import os
import subprocess
import sys
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable, List, Optional, Tuple

from agent_tools import precheck, precheck_hook, precheck_pass, turn
from agent_tools.batch_pick import MIN, Member, fetch_head

IDENT = ["-c", "user.name=agent_tools batch", "-c", "user.email=batch@localhost"]
PASS, FAIL, ERROR = "pass", "fail", "could not run"
CANNOT_RUN = (2, 124, 127, 130)
Git = Callable[[str, List[str]], Tuple[int, str]]
Turn = Callable[[str, Path], int]


class RunError(Exception):
    """The integration worktree cannot be made or cleaned; the message names the fix."""


@dataclass
class Result:
    state: str
    merged: List[Member] = field(default_factory=list)
    lines: List[str] = field(default_factory=list)
    batch: str = ""

    @property
    def ok(self) -> bool:
        return self.state == PASS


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


def fetch(root: str, members: List[Member]) -> List[str]:
    """Each pull request head this clone lacks, fetched from origin by its pull ref without writing a ref or
    FETCH_HEAD; a line for each head still missing."""
    return [f"{m.name}: cannot read {m.head[:12]} after a fetch of refs/pull/{m.pr}/head"
            for m in members if m.pr is not None and not fetch_head(root, m.pr, m.head)]


def state_of(rc: int) -> str:
    """A turn's exit as a verify state: 0 passes, an exit that means the turn could not run is no member's failure."""
    return PASS if rc == 0 else ERROR if rc in CANNOT_RUN else FAIL


@dataclass
class Integration:
    """Where and onto what a batch is merged, and how its verify runs."""
    root: str
    state: Path
    trunk: str
    turn: Turn
    run: Git = git
    count: int = 0
    control: Optional[Turn] = None

    def verify(self, members: List[Member]) -> Result:
        """The members merged onto the trunk in a new worktree and the verify run there once when every member
        merges (at least MIN for a whole batch), or on the trunk alone for no members; the worktree removed after."""
        self.count += 1
        tree = self.state / f"batch-{int(time.time())}-{self.count}"
        code, out = self.run(self.root, ["worktree", "add", "--detach", str(tree), self.trunk])
        if code != 0:
            raise RunError(f"cannot add the integration worktree {tree}: {out.strip()[:200]}")
        try:
            merged, lines = merge(str(tree), members, self.run)
            if members and (len(merged) < min(MIN, len(members)) or not merged):
                return Result(ERROR, merged, lines + ["too few members merge onto the trunk to verify them together"])
            names = ", ".join(m.name for m in merged) or "the trunk alone"
            runner = self.control if not members and self.control else self.turn
            rc = runner(str(tree), self.state / f"{tree.name}.result")
            return Result(state_of(rc), merged, lines + [f"verify of {names} on {self.trunk[:12]}: exit {rc}"], tree.name)
        finally:
            self.run(self.root, ["worktree", "remove", "--force", str(tree)])


class CannotRun(Exception):
    """A bisect step's verify could not run, so no member can be named."""


def bisect(members: List[Member], verify: Callable[[List[Member]], str]) -> List[Tuple[List[Member], str]]:
    """What breaks a red batch: both halves verified, each red half searched in turn, so a member is named only by a
    red run of its own, a single member's red confirmed by one more run before it is named (a red that turns green is
    a flake); members whose halves pass apart are named together. A step that could not run raises CannotRun."""
    found: List[Tuple[List[Member], str]] = []
    halves = [members[:len(members) // 2], members[len(members) // 2:]]
    states = [verify(half) for half in halves]
    if ERROR in states:
        raise CannotRun(f"a verify of {', '.join(m.name for m in halves[states.index(ERROR)])} could not run")
    for half, state in zip(halves, states):
        if state != FAIL:
            continue
        if len(half) > 1:
            found += bisect(half, verify)
            continue
        again = verify(half)
        if again == ERROR:
            raise CannotRun(f"a verify of {half[0].name} could not run")
        if again == FAIL:
            found.append((half, f"{half[0].name} fails the verify on its own"))
    if not found:
        found.append((members, f"{' and '.join(m.name for m in members)} pass apart and fail together"))
    return found


def turn_runner(project: str, extra: List[str], env: Optional[dict] = None) -> Turn:
    """The project's verify through `agent_tools turn` in the tree, so it takes the build slot, the memory floor and
    the test lock as any verify does; the build always runs, since every batch tree is fresh and build_paths would
    skip it for a change set that names no build file, its tests then run unbuilt."""
    def run(tree: str, result: Path) -> int:
        argv = [sys.executable, "-m", "agent_tools", "turn", "--project", project, "--repo", tree,
                "--result", str(result), "--", *extra]
        child = {**(os.environ if env is None else env), turn.ALWAYS_BUILD: "1"}
        return subprocess.run(argv, cwd=precheck_hook.own_root(), env=child, check=False).returncode
    return run


def control_runner(project: str) -> Turn:
    """The trunk-alone control: a full verify, never `--changed`, since a scoped verify of an empty change runs
    nothing."""
    return turn_runner(project, [])


def forget(members: List[Member], scope: dict) -> List[str]:
    """Each member's earlier batch pass at its head removed, since a red batch holds it; a line for each removed."""
    lines = []
    for m in members:
        path = precheck_pass.verified(m.top, scope, m.head) if m.top else None
        if path is not None and path.exists():
            precheck_pass.drop(path)
            lines.append(f"{m.name}: its earlier batch pass at {m.head[:12]} is removed")
    return lines


def record(members: List[Member], scope: dict, pre_push: Callable[[Member], Tuple[int, List[str]]], batch: str,
           trunk: str, clock=time.time) -> List[str]:
    """A batch pass naming the batch, the trunk sha and the members for each member whose worktree still holds its
    head with a clean tree, then its pre-push precheck, which stores its own pass on success; a line for each."""
    lines = []
    detail = {"batch": batch, "trunk": trunk, "members": [f"{m.name}@{m.head[:12]}" for m in members]}
    for m in members:
        path = precheck_pass.verified(m.top, scope, m.head) if m.top else None
        if path is None:
            where = f"its worktree {m.top} is not at {m.head[:12]} with a clean tree" if m.top else \
                f"no local worktree holds {m.head[:12]}"
            lines.append(f"{m.name}: no batch pass, {where}; its own verify runs in full")
            continue
        precheck_pass.keep(path, clock(), detail)
        status, out = pre_push(m) if m.branch else (1, ["no branch to push"])
        said = "its pre-push precheck passed too" if status == 0 else \
            f"its pre-push precheck did not pass, so its push checks again ({(out or [''])[-1][:120]})"
        lines.append(f"{m.name}: batch pass for {m.head[:12]}; {said}")
    return lines


def push_line(member: Member) -> str:
    """The pre-push stdin line of a plain `git push` of the member's branch to the same name."""
    ref = f"refs/heads/{member.branch}"
    return f"{ref} {member.head} {ref} {precheck_hook.ZERO}"
