"""Each lane worktree classed by merge state, unpushed and uncommitted work and board row; removal through prune, never of unpushed work."""

import json
import subprocess
import sys
from dataclasses import dataclass, replace

from agent_tools import VERSION, lane_status, owner, prune, review


@dataclass
class Row:
    item: prune.Item
    merge: str
    unpushed: int | None
    uncommitted: int | None
    row: str
    remove: bool
    reason: str


def _count(root, args: list[str], run) -> int | None:
    try:
        out = prune._git(root, args, run)
    except prune.PruneError:
        return None
    return len(out.splitlines()) if args[0] == "status" else int(out.strip() or 0)


def unpushed(root, head: str, pull: dict | None, run) -> int | None:
    """Commits at the head that no remote ref holds; none when the pull request's head on GitHub is this head."""
    if pull is not None and pull.get("headRefOid") == head:
        return 0
    return _count(root, ["rev-list", "--count", head, "--not", "--remotes"], run)


def _merge(tree: owner.Tree, grouped: dict, found: list) -> tuple[str, dict | None]:
    if tree.branch:
        state, pull = prune._state(grouped.get(tree.branch, []))
    else:
        state, pull = prune._detached_state(found, tree.head)
        state = "detached, open" if state == "open" else "detached"
    if pull is None:
        return ("no pull request" if tree.branch else state), None
    return f"#{pull['number']} {state}", pull


def plan(proj, run=None, now: float | None = None, pulls: list[dict] | None = None) -> tuple[prune.Plan, list[Row]]:
    """prune's plan, and a row per worktree with its classes; a removal prune allows is kept when work is unpushed."""
    run = run or subprocess.run
    found = prune.read_pulls(proj.github, run, proj.github_host) if pulls is None else pulls
    answer = prune.plan(proj, run, now, pulls=found)
    trees = owner.parse_trees(prune._git(proj.root, ["worktree", "list", "--porcelain"], run))
    marks = lane_status.lane_marks(trees)
    numbers = {p["number"]: p["headRefName"] for p in found}
    held = lane_status.holdings(prune._rows(proj), trees, marks, numbers.get)
    holders = {t.path: key for key, got in held.items() for t, _, _ in got}
    grouped = prune._by_branch(found)
    by_path = {t.path: t for t in trees}
    rows = []
    for item in (i for i in answer.items if i.kind == "worktree"):
        tree = by_path[item.path]
        merge, pull = _merge(tree, grouped, found)
        ahead = unpushed(proj.root, tree.head, pull, run)
        dirty = None if tree.prunable else _count(tree.path, ["status", "--porcelain", "--untracked-files=all"], run)
        lane = holders.get(tree.path) or (f"{marks[tree.path]} (lane file)" if tree.path in marks else "none")
        remove, reason = item.act, item.reason
        if remove and ahead != 0:
            remove = False
            reason = ("unpushed work unreadable" if ahead is None else
                      f"{ahead} unpushed commit{'s' * (ahead != 1)}: push it, or tag it, before removal")
        rows.append(Row(item, merge, ahead, dirty, lane, remove, reason))
    rows.sort(key=lambda r: (not r.remove, r.item.name))
    return answer, rows


def _n(value: int | None) -> str:
    return "unread" if value is None else str(value)


def line(row: Row) -> str:
    verb = "remove" if row.remove else "keep"
    return (f"{verb} {row.item.name} ({row.item.path}): merge {row.merge} | unpushed {_n(row.unpushed)} | "
            f"uncommitted {_n(row.uncommitted)} | row {row.row} | {row.reason}")


def describe(answer: prune.Plan, rows: list[Row], apply: bool = False) -> list[str]:
    removing = sum(r.remove for r in rows)
    mode = "applying" if apply else "dry run, --apply removes"
    head = (f"cleanup of {answer.project}: {answer.worktrees} worktrees, {answer.pulls} pull requests read; "
            f"{removing} to remove, {len(rows) - removing} kept ({mode})")
    return [head] + ([answer.note] if answer.note else []) + [line(r) for r in rows]


def apply(answer: prune.Plan, rows: list[Row], run=None) -> tuple[list[str], int]:
    """prune's removal of each row marked remove (a tag is never needed: none has unpushed work); others untouched."""
    chosen = [replace(r.item, tag="") for r in rows if r.remove]
    return prune.apply(replace(answer, items=chosen), run)


def main(args, project) -> int:
    """`lanes --cleanup`: the dry run, or with --apply the removals logged under the records; 2 when unreadable."""
    if not args.cleanup:
        print("--apply goes with --cleanup: lanes --cleanup --apply", file=sys.stderr)
        return 2
    try:
        proj = project(args.project)
        answer, rows = plan(proj)
        lines = describe(answer, rows, args.apply)
        failed = 0
        if args.apply:
            done, failed = apply(answer, rows)
            lines += done
            prune.log(proj.name, done)
    except (prune.PruneError, owner.OwnerError, review.ReviewError, OSError, UnicodeDecodeError) as exc:
        print(f"cannot clean up: {exc}", file=sys.stderr)
        return 2
    if args.json:
        print(json.dumps({"project": proj.name, "failed": failed, "lines": lines, "version": VERSION,
                          "worktrees": [{"name": r.item.name, "path": r.item.path, "remove": r.remove,
                                         "merge": r.merge, "unpushed": r.unpushed, "uncommitted": r.uncommitted,
                                         "row": r.row, "reason": r.reason} for r in rows]}, indent=1))
    else:
        print("\n".join(lines))
    return 1 if failed else 0
