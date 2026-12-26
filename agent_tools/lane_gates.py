"""The start and clear gates' checks on the lanes' worktrees: a start never takes a branch or worktree another lane holds nor folds several pull requests or branches unannounced, and a clear never leaves unpushed or uncommitted work (ADR-0179)."""

import re
import sys
from pathlib import Path

from agent_tools import bounded, lane_cleanup, lane_config, lane_status, owner, prune
from tasks import projects

FOLD = re.compile(r"^\s*Fold:", re.I | re.M)
CLEARED = re.compile(r"(?<!\bnot )(?<!n't )\bcleared\b", re.I)
TRUNKS = ("dev", "main", "master", "HEAD")
NAMED = re.compile(r"[-/_\d]")
PASS, REFUSE, UNREADABLE = 0, 2, 3


def _token(name: str) -> re.Pattern:
    """The name as a whole word in a message: a sentence's closing period still ends it, a path or a longer name does not."""
    return re.compile(rf"(?<![\w/.-]){re.escape(name)}(?![\w/-]|\.\w)")


def _held(proj, run) -> tuple[list, dict]:
    """The board's rows and each row's worktrees (by lane file, then by what the row names)."""
    rows = lane_status.table(proj)[1]
    trees = owner.parse_trees(prune._git(proj.root, ["worktree", "list", "--porcelain"], run))
    return rows, lane_status.holdings(rows, trees, lane_status.lane_marks(trees))


def _slash(path: str) -> str:
    return lane_status.native(path).replace("\\", "/").lower()


def _names_tree(message: str, tree: owner.Tree, text: str) -> str:
    """What of the worktree the message names: its branch, its folder name or its path; empty when none."""
    if tree.branch and tree.branch not in TRUNKS and _token(tree.branch).search(message):
        return f"branch {tree.branch}"
    folder = Path(tree.path).name
    if folder and _token(folder).search(message):
        return f"worktree {folder}"
    return f"worktree {tree.path}" if _slash(tree.path) in text else ""


def held_elsewhere(rows: list, held: dict, lane: str, message: str) -> list[str]:
    """Each branch or worktree the message names that another lane's running row holds, with that lane."""
    text = message.replace("\\", "/").lower()
    mine = {t.path for key, got in held.items() if lane_status.names(key, lane) for t, _, _ in got}
    found = []
    for key, row in rows:
        if lane_status.names(key, lane) or CLEARED.search(row):
            continue
        for tree, _, _ in held.get(key, []):
            what = _names_tree(message, tree, text) if tree.path not in mine else ""
            if what:
                found.append(f"{what} is held by {key.split(' [')[0]}")
    return list(dict.fromkeys(found))


def named_work(proj, message: str, run) -> tuple[list[str], list[str]]:
    """The distinct pull requests (#N) and the existing branches the message names; the trunks and plain words are not branches."""
    prs = list(dict.fromkeys(f"#{n}" for n in lane_status.PR_REF.findall(message)))
    refs = lane_status.read_refs(proj.root, run)
    names = set() if refs is None else {*refs.tips, *(r.removeprefix("origin/") for r in refs.remotes)}
    branches = sorted(n for n in names if n not in TRUNKS and NAMED.search(n) and _token(n).search(message))
    return prs, branches


def start_problem(proj, lane: str, message: str, run=None) -> str | None:
    """Why the start for the lane is refused, or None."""
    run = run or bounded.run
    rows, held = _held(proj, run)
    taken = held_elsewhere(rows, held, lane, message)
    if taken:
        return (f"denied: the start for {lane} names work another lane holds: {'; '.join(taken)}. "
                "Take another branch or worktree, or wait until that lane is cleared.")
    if FOLD.search(message):
        return None
    prs, branches = named_work(proj, message, run)
    many = [f"{len(prs)} pull requests ({', '.join(prs)})"] * (len(prs) > 1) + \
           [f"{len(branches)} branches ({', '.join(branches)})"] * (len(branches) > 1)
    if many:
        return (f"denied: the start for {lane} names {' and '.join(many)} and no Fold: line. One task per start: "
                "send one start for each, or add a line `Fold: <why these are one task>`.")
    return None


def clear_problem(proj, lane: str, run=None) -> str | None:
    """Why the lane is not clear yet: unpushed commits or uncommitted changes in a worktree it holds, or None."""
    run = run or bounded.run
    _, held = _held(proj, run)
    found = []
    for key, got in held.items():
        if not lane_status.names(key, lane):
            continue
        for tree, _, _ in got:
            if tree.prunable:
                continue
            ahead = lane_cleanup.unpushed(proj.root, tree.head, None, run)
            dirty = lane_cleanup._count(tree.path, ["status", "--porcelain", "--untracked-files=all"], run)
            where = f"{tree.branch or 'detached ' + tree.head[:8]} in {Path(tree.path).name}"
            if ahead is None:
                found.append(f"{where}: unpushed work unreadable")
            elif ahead:
                found.append(f"{where}: {ahead} unpushed commit{'s' * (ahead != 1)}")
            if dirty is None:
                found.append(f"{where}: uncommitted work unreadable")
            elif dirty:
                found.append(f"{where}: {dirty} uncommitted file{'s' * (dirty != 1)}")
    if not found:
        return None
    return (f"denied: {lane} is not clear: {'; '.join(found)}. Have the lane push (or commit and push) first, "
            "then mark the row cleared.")


def set_row_problem(proj, lane: str, old: str, new: str, run=None) -> str | None:
    """Why `board set-row` may not write the new row: it marks the lane cleared (the old row did not) while `clear_problem` finds work left; the coordinator's row and a row already cleared pass."""
    if not CLEARED.search(new) or CLEARED.search(old):
        return None
    rule = getattr(proj, "coordination", None)
    if rule is not None and lane == rule.coordinator:
        return None
    try:
        return clear_problem(proj, lane, run)
    except (lane_config.LaneConfigError, lane_status.LaneStatusError, owner.OwnerError, prune.PruneError,
            OSError, UnicodeDecodeError, ValueError):
        return None


def main(args, load=projects.load_project) -> int:
    """`lane-gate start|clear`: 0 passes, 2 refuses naming why, 3 cannot read the project's lanes (the hooks let it through)."""
    try:
        proj = load(args.project, args.projects_file)
        if args.gate == "start":
            why = start_problem(proj, args.lane, sys.stdin.read())
        else:
            why = clear_problem(proj, args.lane)
    except (lane_config.LaneConfigError, lane_status.LaneStatusError, owner.OwnerError, prune.PruneError,
            projects.ProjectError, OSError, UnicodeDecodeError, ValueError) as exc:
        print(f"lane-gate: not read: {exc}", file=sys.stderr)
        return UNREADABLE
    if why:
        print(why, file=sys.stderr)
        return REFUSE
    return PASS
