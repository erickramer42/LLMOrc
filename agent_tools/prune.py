"""Which worktrees and local branches are finished, judged by each branch's pull request on GitHub or by the trunk holding it, and their removal (ADR-0104)."""

import json
import re
import subprocess
import time
from dataclasses import dataclass, field
from pathlib import Path

from agent_tools import lane_config, lane_status, owner, roadmap
from tasks import stop_writes
from tasks.board import records_dir

MAX_PULLS = 1000
LEFTOVERS = ("board-claim-", "agent-")
ALWAYS_KEPT = ("main", "master")
TAG_PREFIX = "prune/"
NO_PULL = "no pull request on this branch"
REMOTE = "origin"


class PruneError(Exception):
    """gh, git or the lane config could not answer; the message names the fix."""


@dataclass
class Item:
    kind: str
    name: str
    path: str | None
    branch: str | None
    head: str
    act: bool
    reason: str
    tag: str = ""
    dirty: bool = False
    remote: str = ""


@dataclass
class Plan:
    project: str
    root: Path
    items: list[Item] = field(default_factory=list)
    worktrees: int = 0
    branches: int = 0
    pulls: int = 0
    note: str = ""


def _call(run, args: list[str], what: str) -> str:
    try:
        done = run(args, capture_output=True, check=False)
    except OSError as exc:
        raise PruneError(f"{what} could not run: {exc}") from None
    if done.returncode != 0:
        detail = (done.stderr or b"").decode("utf-8", "replace").strip()
        raise PruneError(f"{what} failed: {detail[:300] or done.returncode}")
    return (done.stdout or b"").decode("utf-8", "replace")


def _git(root, args: list[str], run) -> str:
    return _call(run, ["git", "--no-optional-locks", "-C", str(root), *args], f"git {args[0]}")


def read_pulls(github: str, run) -> list[dict]:
    """Every pull request, any state, from the repository itself; a pull request from a fork never counts for a local branch."""
    args = ["gh", "pr", "list", "--repo", github, "--state", "all", "--limit", str(MAX_PULLS), "--json",
            "number,headRefName,headRefOid,baseRefName,state,isCrossRepository"]
    try:
        found = json.loads(_call(run, args, "gh pr list") or "[]")
    except ValueError as exc:
        raise PruneError(f"gh pr list gave no JSON: {exc}") from None
    return [p for p in found if not p.get("isCrossRepository")]


def _by_branch(pulls: list[dict]) -> dict[str, list[dict]]:
    grouped: dict[str, list[dict]] = {}
    for pull in sorted(pulls, key=lambda p: p["number"]):
        grouped.setdefault(pull["headRefName"], []).append(pull)
    return grouped


def _state(pulls: list[dict]) -> tuple[str, dict | None]:
    """open when any pull request on the branch is open, else the newest one's state, else none."""
    for pull in pulls:
        if str(pull["state"]).upper() == "OPEN":
            return "open", pull
    return (str(pulls[-1]["state"]).lower(), pulls[-1]) if pulls else ("none", None)


def _rows(proj) -> list[tuple[str, str]]:
    """The coordination table's rows; none for a project with no lanes.json, a refusal for one that cannot be read."""
    if proj.profile is None or not (proj.profile / "lanes.json").is_file():
        return []
    try:
        return lane_status.table(proj)[1]
    except (lane_config.LaneConfigError, OSError, UnicodeDecodeError) as exc:
        raise PruneError(f"cannot read the coordination table, so no lane is known: {exc}") from None


def _protected(root, trees: list[owner.Tree], pulls: list[dict], run) -> set[str]:
    kept = set(ALWAYS_KEPT) | {p["baseRefName"] for p in pulls}
    kept |= {t.branch for t in trees[:1] if t.branch}
    try:
        top = lane_status.trunk_name(root, run)
    except lane_status.LaneStatusError as exc:
        raise PruneError(str(exc)) from None
    if top:
        kept.add(top.removeprefix("origin/"))
    return kept


def _dirty(path: str, run) -> str | None:
    """A reason when the tree has a changed or untracked path (ignored files are not listed), else None."""
    try:
        out = _git(path, ["status", "--porcelain", "--untracked-files=all"], run)
    except PruneError as exc:
        return f"status unreadable ({exc})"
    count = len(out.splitlines())
    return f"{count} uncommitted path{'s' * (count != 1)}" if count else None


def _unpushed(root, head: str, pull: dict | None, run) -> bool:
    """True when no remote ref holds the commit and GitHub's pull request head is not it either."""
    if pull is not None and pull.get("headRefOid") == head:
        return False
    return not _git(root, ["for-each-ref", "--contains", head, "--format=%(refname)", "refs/remotes"], run).strip()


def _exit(root, args: list[str], run) -> int:
    try:
        return run(["git", "--no-optional-locks", "-C", str(root), *args], capture_output=True, check=False).returncode
    except OSError as exc:
        raise PruneError(f"git {args[0]} could not run: {exc}") from None


class Landing:
    """Whether the trunk holds a branch no pull request names (ADR-0104), and whether a doing roadmap item or a lane keeps it."""

    def __init__(self, proj, root, top: str | None, marks: dict, holders: dict, run, remote: bool):
        self.proj, self.root, self.top, self.run, self.remote = proj, root, top, run, remote
        self.marks, self.holders = marks, holders
        self._doing: tuple[list[str], list[str]] | None = None

    def held(self, tip: str) -> str:
        """How the trunk holds the tip, or an empty string: it is an ancestor, or git cherry finds every patch there."""
        if not self.top:
            return ""
        code = _exit(self.root, ["merge-base", "--is-ancestor", tip, self.top], self.run)
        if code == 0:
            return "its tip is on the trunk"
        if code != 1:
            raise PruneError(f"git merge-base failed ({code}) for {tip[:8]} against {self.top}")
        marks = {row[:1] for row in _git(self.root, ["cherry", self.top, tip], self.run).splitlines() if row.strip()}
        return "every patch is on the trunk" if marks == {"-"} else ""

    def doing(self) -> tuple[list[str], list[str]]:
        """The lanes and ids of the roadmap's doing items; none for a project with no roadmap block, a refusal when its file cannot be read."""
        if self._doing is None:
            try:
                cfg = roadmap.config(self.proj)
            except roadmap.RoadmapError:
                self._doing = ([], [])
                return self._doing
            try:
                items = [i for i in roadmap.read(cfg.file) if i.get("state") == "doing"]
            except roadmap.RoadmapError as exc:
                raise PruneError(f"cannot read the roadmap, so no doing item is known: {exc}") from None
            self._doing = ([str(i.get("lane", "")) for i in items], [str(i.get("id", "")) for i in items])
        return self._doing

    def keeps(self, name: str, tree=None) -> str:
        """A reason the branch stays though the trunk holds it: its lane has a doing roadmap item, or its name holds that item's id."""
        lanes, ids = self.doing()
        mine = [v for v in (self.marks.get(tree.path), self.holders.get(tree.path)) if v] if tree else []
        for lane in lanes:
            if lane and any(lane_status.names(v, lane) for v in mine):
                return f"its lane {lane} has a doing roadmap item"
        for key in ids:
            if key and re.search(rf"(?<![\w.-]){re.escape(key)}(?![\w.-])", name):
                return f"the roadmap item {key} is doing"
        return ""

    def verdict(self, name: str, tip: str, tree=None) -> tuple[bool, str, str]:
        """(removable, reason, the origin tip to delete) for a branch with no pull request."""
        how = self.held(tip)
        if not how:
            return False, NO_PULL, ""
        kept = self.keeps(name, tree)
        if kept:
            return False, kept, ""
        reason = f"{NO_PULL}, {how}"
        if not self.remote:
            return True, reason, ""
        far = _git(self.root, ["for-each-ref", "--format=%(objectname)", f"refs/remotes/{REMOTE}/{name}"], self.run).strip()
        if not far:
            return True, reason, ""
        if not self.held(far):
            return True, f"{reason}; {REMOTE}/{name} kept, its tip is not on the trunk", ""
        return True, reason, far


def _tag(name: str, day: str) -> str:
    return f"{TAG_PREFIX}{name}-{day}"


def _detached_state(trees_pulls: list[dict], head: str) -> tuple[str, dict | None]:
    for pull in trees_pulls:
        if str(pull["state"]).upper() == "OPEN" and pull.get("headRefOid") == head:
            return "open", pull
    return "none", None


def _fresh_marks(marks: dict, now: float, days: float) -> dict:
    """The lane files written within the last days; an older one no longer holds its worktree, a Sessions row still can."""
    kept = {}
    for path, lane in marks.items():
        where = lane_status.dot_git(path)
        try:
            written = (where / lane_status.LANE_FILE).stat().st_mtime if where else now
        except OSError:
            written = now
        if now - written < days * 86400:
            kept[path] = lane
    return kept


def plan(proj, run=None, now: float | None = None, only: str | None = None, pulls: list[dict] | None = None,
         lane_days: float | None = None, remote: bool = False) -> Plan:
    """Each worktree but the main checkout and each local branch no worktree holds, as remove or keep with the reason; lane_days lets a lane file older than that stop holding; remote adds the origin branch of each branch the trunk holds."""
    run = run or subprocess.run
    day = time.strftime("%Y%m%d", time.localtime(time.time() if now is None else now))
    root = proj.root
    if not proj.github:
        raise PruneError(f"project {proj.name!r} has no github repository: add one to its projects.json entry")
    trees = owner.parse_trees(_git(root, ["worktree", "list", "--porcelain"], run))
    found = read_pulls(proj.github, run) if pulls is None else pulls
    grouped = _by_branch(found)
    rows = _rows(proj)
    marks = raw = lane_status.lane_marks(trees)
    if lane_days is not None:
        marks = _fresh_marks(marks, time.time() if now is None else now, lane_days)
    number_branch = {p["number"]: p["headRefName"] for p in found}
    held = lane_status.holdings(rows, trees, marks, number_branch.get)
    holders = {t.path: key for key, got in held.items() for t, _, _ in got}
    protected = _protected(root, trees, found, run)
    answer = Plan(proj.name, root, worktrees=max(len(trees) - 1, 0), pulls=len(found))
    if len(found) >= MAX_PULLS:
        answer.note = f"gh returned {MAX_PULLS} pull requests, the limit: older branches count as having none"
    landing = Landing(proj, root, lane_status.trunk(root, run), raw, holders, run, remote)
    for tree in trees[1:]:
        answer.items.append(_worktree(tree, grouped, found, protected, marks, holders, root, day, run, landing))
    taken = {t.branch for t in trees if t.branch}
    branches = [b for b in _git(root, ["for-each-ref", "--format=%(refname:short)%09%(objectname)", "refs/heads"],
                                run).splitlines() if b]
    answer.branches = len(branches)
    for row in branches:
        name, _, head = row.partition("\t")
        if name not in taken:
            answer.items.append(_branch(name, head, grouped, protected, rows, root, day, run, landing))
    if only:
        answer.items = [i for i in answer.items if i.branch == only]
    answer.items.sort(key=lambda i: (not i.act, i.kind, i.name))
    return answer


def _worktree(tree, grouped, found, protected, marks, holders, root, day, run, landing) -> Item:
    label = tree.branch or Path(tree.path).name
    far = ""

    def verdict(act: bool, reason: str, pull: dict | None = None) -> Item:
        tag = ""
        if act and _unpushed(root, tree.head, pull, run):
            tag = _tag(label, day)
        return Item("worktree", label, tree.path, tree.branch, tree.head, act, reason, tag, remote=far if act else "")

    if tree.prunable:
        return verdict(False, "its folder is gone: git worktree prune clears it")
    if tree.branch in protected:
        return verdict(False, "a branch that is the default, main or a pull request's base")
    if tree.locked is not None:
        return verdict(False, f"locked{f' ({tree.locked})' if tree.locked else ''}")
    if tree.path in marks:
        return verdict(False, f"its lane file names {marks[tree.path]}")
    if tree.path in holders:
        return verdict(False, f"the Sessions row {holders[tree.path]} holds it")
    if tree.branch:
        state, pull = _state(grouped.get(tree.branch, []))
        if state == "open":
            return verdict(False, f"pull request #{pull['number']} is open")
        if state == "none":
            landed, why, far = landing.verdict(tree.branch, tree.head, tree)
            if not landed:
                return verdict(False, why)
        else:
            why = f"pull request #{pull['number']} is {state}"
    else:
        if not Path(tree.path).name.startswith(LEFTOVERS):
            return verdict(False, "detached, not a board-claim-* or agent-* leftover")
        state, pull = _detached_state(found, tree.head)
        if state == "open":
            return verdict(False, f"pull request #{pull['number']} is open at its head")
        why = "a detached leftover with no open pull request"
    dirty = _dirty(tree.path, run)
    if dirty:
        kept = verdict(False, dirty)
        kept.dirty = True
        return kept
    return verdict(True, why, pull)


def _branch(name, head, grouped, protected, rows, root, day, run, landing) -> Item:
    def verdict(act: bool, reason: str, pull: dict | None = None, far: str = "") -> Item:
        tag = _tag(name, day) if act and _unpushed(root, head, pull, run) else ""
        return Item("branch", name, None, name, head, act, reason, tag, remote=far)

    if name in protected:
        return verdict(False, "the default, main or a pull request's base")
    named = next((k for k, text in rows if lane_status._token(name).search(text)), None)
    if named:
        return verdict(False, f"the Sessions row {named} names it")
    state, pull = _state(grouped.get(name, []))
    if state == "open":
        return verdict(False, f"pull request #{pull['number']} is open")
    if state == "none":
        landed, why, far = landing.verdict(name, head)
        return verdict(landed, why, far=far)
    return verdict(True, f"pull request #{pull['number']} is {state}", pull)


def line(item: Item) -> str:
    where = f" ({item.path})" if item.path else ""
    tag = f"; tag {item.tag} first, its tip is on no remote ref" if item.tag else ""
    far = f"; also delete {REMOTE}/{item.branch} at {item.remote[:8]}" if item.remote else ""
    verb = "remove" if item.act else "keep"
    return f"{verb} {item.kind} {item.name}{where}: {item.reason}{tag}{far}"


def header(answer: Plan, apply: bool) -> str:
    acts = sum(i.act for i in answer.items)
    mode = "applying" if apply else "dry run, --apply acts"
    return (f"prune of {answer.project}: {answer.worktrees} worktrees, {answer.branches} local branches, "
            f"{answer.pulls} pull requests read; {acts} to remove, {len(answer.items) - acts} kept ({mode})")


def describe(answer: Plan, apply: bool = False) -> list[str]:
    return [header(answer, apply)] + ([answer.note] if answer.note else []) + [line(i) for i in answer.items]


def apply(answer: Plan, run=None) -> tuple[list[str], int]:
    """Tags, removes each tree and deletes each branch plan() marked, the tree read clean again first and git's own checks on (no force); the result lines and the number that failed."""
    stop_writes.check("prune apply", answer.project)
    run = run or subprocess.run
    done, failed = [], 0
    for item in (i for i in answer.items if i.act):
        steps = []
        if item.tag:
            steps.append((f"tagged {item.tag} at {item.head[:8]}", ["tag", item.tag, item.head]))
        if item.path:
            steps.append((f"removed worktree {item.path}", ["worktree", "remove", item.path]))
        if item.branch:
            steps.append((f"deleted branch {item.branch} at {item.head[:8]}", ["branch", "-D", "--", item.branch]))
        if item.remote:
            lease = f"--force-with-lease=refs/heads/{item.branch}:{item.remote}"
            steps.append((f"deleted {REMOTE}/{item.branch} at {item.remote[:8]}",
                          ["push", "--delete", lease, REMOTE, item.branch]))
        dirty = _dirty(item.path, run) if item.path else None
        if dirty:
            done.append(f"skipped {item.kind} {item.name}: {dirty} now")
            failed += 1
            continue
        for text, args in steps:
            try:
                _git(answer.root, args, run)
            except PruneError as exc:
                done.append(f"failed {item.kind} {item.name}: {exc}")
                failed += 1
                break
            done.append(text)
    return done, failed


def log(project: str, lines: list[str], when: float | None = None) -> Path | None:
    """Appends each applied line, stamped with the local time, to prune/<project>.log under the records; None when it cannot be written."""
    stamp = time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(time.time() if when is None else when))
    path = records_dir() / "prune" / f"{project}.log"
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        with path.open("a", encoding="utf-8") as handle:
            handle.writelines(f"{stamp} {text}\n" for text in lines)
    except OSError:
        return None
    return path
