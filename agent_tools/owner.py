"""Which lane and worktree hold a pull request's branch: gh and git read-only, the coordination table (ADR-0079)."""

import json
import re
import subprocess
from dataclasses import dataclass, field

from agent_tools import board_rows, bounded, lane_config
from agent_tools.logtext import shorten
from tasks import github_host

GIT_READS = (("worktree", "list", "--porcelain"), ("status", "--porcelain"))
OPEN_SEGMENT = re.compile(r";\s+(?=#\d+)")
OPEN_PREFIX = re.compile(r"^-\s*Open[^:]*:\s*")
LANE_CHARS = 120
NO_HOLDER = "no holder"


class OwnerError(Exception):
    """gh, git or the project could not answer; the message names the fix."""


@dataclass
class Tree:
    path: str
    head: str
    branch: str | None
    locked: str | None
    prunable: bool
    dirty: bool | None = None


@dataclass
class Holder:
    tree: Tree
    how: str


@dataclass
class Answer:
    pr: int
    state: str
    branch: str
    head: str
    cross_repo: bool
    holders: list[Holder] = field(default_factory=list)
    lanes: list[tuple[str, str]] = field(default_factory=list)
    open_line: list[str] = field(default_factory=list)
    lanes_note: str = ""
    title: str = ""


def _run(run, args: list[str], what: str, secs: float = bounded.GIT_SECS, host: str = github_host.DEFAULT_HOST):
    try:
        out = run(args, capture_output=True, check=False, timeout=secs, **github_host.gh_kwargs(host))
    except subprocess.TimeoutExpired:
        raise OwnerError(bounded.gave_no_answer(what, secs, args[0])) from None
    except OSError as exc:
        raise OwnerError(f"{what} could not run: {exc}") from None
    if out.returncode != 0:
        detail = (out.stderr or b"").decode("utf-8", "replace").strip()
        raise OwnerError(f"{what} failed: {detail[:300] or out.returncode}")
    return out.stdout.decode("utf-8", "replace")


def git_read(root, args: tuple[str, ...], run=None) -> str:
    """One of the two git reads this tool makes, and nothing else."""
    if tuple(args) not in GIT_READS:
        raise OwnerError(f"owner only reads: refused git {' '.join(args[:3])}")
    return _run(run or bounded.run, ["git", "-C", str(root), *args], f"git {args[0]}")


def pull(github: str, number: int, run=None, host: str = github_host.DEFAULT_HOST) -> dict:
    """The pull request's head branch, head commit, state and whether it comes from a fork."""
    args = ["gh", "pr", "view", str(number), "--repo", github, "--json",
            "headRefName,headRefOid,state,isCrossRepository,title"]
    return json.loads(_run(run or bounded.run, args, f"gh pr view {number}", bounded.GH_SECS, host))


def parse_trees(text: str) -> list[Tree]:
    """The blocks of `git worktree list --porcelain`."""
    trees = []
    for block in re.split(r"\r?\n\r?\n", text.strip()):
        fields = {}
        for line in block.splitlines():
            key, _, value = line.partition(" ")
            fields[key] = value
        if "worktree" in fields:
            branch = fields.get("branch")
            trees.append(Tree(fields["worktree"], fields.get("HEAD", ""),
                              branch.removeprefix("refs/heads/") if branch else None,
                              fields.get("locked"), "prunable" in fields))
    return trees


def holders(trees: list[Tree], branch: str, head: str) -> list[Holder]:
    """The worktrees on the branch, then those detached at the head."""
    found = [Holder(t, "branch") for t in trees if t.branch == branch]
    return found + [Holder(t, "detached") for t in trees if t.branch is None and t.head == head]


def _dirty(tree: Tree, run) -> bool | None:
    if tree.prunable:
        return None
    try:
        return bool(git_read(tree.path, ("status", "--porcelain"), run).strip())
    except OwnerError:
        return None


def _mention(branch: str, number: int) -> re.Pattern:
    named = rf"(?<![\w#/.-])#{number}(?!\d)"
    return re.compile(f"{named}|(?<![\\w/.-]){re.escape(branch)}(?![\\w/.-])" if branch else named)


def lanes_for(proj, branch: str, number: int) -> tuple[list[tuple[str, str]], list[str]]:
    """The Sessions rows (lane, task) and the Open-line segments of the coordination file naming the pull request or branch."""
    config = lane_config.board(lane_config.load(proj))
    path = proj.root / config["file"]
    try:
        lines = path.read_text(encoding="utf-8").splitlines()
    except OSError:
        raise lane_config.LaneConfigError(f"no such file: {config['file']}: set board.file in lanes.json") from None
    found = _mention(branch, number)
    rows, segments = [], []
    for numbers in board_rows.table_rows(lines, config["section"]).values():
        for n in numbers:
            cells = board_rows.cells(lines[n - 1])
            if found.search(" ".join(cells[1:])):
                rows.append((cells[0], shorten(cells[-1], LANE_CHARS)))
    for line in lines:
        if line.lstrip().startswith("- Open"):
            for segment in OPEN_SEGMENT.split(OPEN_PREFIX.sub("", line.strip())):
                if found.search(segment):
                    segments.append(shorten(segment.strip(), LANE_CHARS))
            break
    return rows, segments


def find(proj, number: int, gh_run=None, git_run=None) -> Answer:
    view = pull(proj.github, number, gh_run)
    answer = Answer(number, view["state"].lower(), view["headRefName"], view["headRefOid"],
                    bool(view.get("isCrossRepository")), title=view.get("title") or "")
    trees = parse_trees(git_read(proj.root, ("worktree", "list", "--porcelain"), git_run))
    answer.holders = holders(trees, answer.branch, answer.head)
    for holder in answer.holders:
        holder.tree.dirty = _dirty(holder.tree, git_run)
    try:
        answer.lanes, answer.open_line = lanes_for(proj, answer.branch, number)
    except (lane_config.LaneConfigError, OSError, UnicodeDecodeError) as exc:
        answer.lanes_note = f"not read: {exc}"
    return answer


def _worktree(holder: Holder, head: str) -> str:
    tree = holder.tree
    flags = [f"on the branch at {tree.head[:8]}" + ("" if tree.head == head else " (not the head)")
             if holder.how == "branch" else "detached at the head"]
    if tree.locked is not None:
        flags.append("locked" + (f": {tree.locked}" if tree.locked else ""))
    if tree.prunable:
        flags.append("missing on disk")
    flags.append({True: "dirty", False: "clean", None: "dirty unknown"}[tree.dirty])
    return f"{tree.path} ({', '.join(flags)})"


def fix(answer: Answer) -> str:
    """What to do when a worktree holds the branch; a detached one blocks no checkout."""
    if answer.cross_repo:
        return "none: the branch is a fork's, so no local branch of that name holds it"
    holding = [h for h in answer.holders if h.how == "branch"]
    if not holding:
        return f"none: no worktree has {answer.branch} checked out, so a checkout of it is not blocked"
    lanes = ", ".join(name for name, _ in answer.lanes) or (
        "the lane was not read" if answer.lanes_note else "no lane names it: ask the coordinator")
    paths = ", ".join(h.tree.path for h in holding)
    return (f"git refuses a second checkout of {answer.branch}: work in {paths}, or name the lane "
            f"to stop and release it ({lanes}); never remove a locked or dirty worktree")


def where(answer: Answer) -> str:
    return "; ".join(_worktree(h, answer.head) for h in answer.holders) or NO_HOLDER


def describe(answer: Answer) -> list[str]:
    named = [f"{name} ({task})" for name, task in answer.lanes] + [f"Open line ({x})" for x in answer.open_line]
    lanes = " ; ".join(named) or answer.lanes_note or NO_HOLDER
    return [f"branch: {answer.branch}" + (" (a fork's)" if answer.cross_repo else "")
            + f" | pr #{answer.pr} {answer.state}",
            f"head: {answer.head[:8]}",
            f"worktree: {where(answer)}",
            f"lane: {lanes}",
            f"fix: {fix(answer)}"]


def as_json(answer: Answer) -> dict:
    return {"pr": answer.pr, "state": answer.state, "branch": answer.branch, "head": answer.head,
            "cross_repository": answer.cross_repo,
            "worktrees": [{"path": h.tree.path, "how": h.how, "head": h.tree.head,
                           "at_head": h.tree.head == answer.head, "locked": h.tree.locked,
                           "missing": h.tree.prunable, "dirty": h.tree.dirty}
                          for h in answer.holders],
            "lanes": [{"lane": n, "task": t} for n, t in answer.lanes],
            "open_line": answer.open_line, "lanes_note": answer.lanes_note, "fix": fix(answer)}
