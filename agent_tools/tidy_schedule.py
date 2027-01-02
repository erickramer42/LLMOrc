"""The scheduled tidy pass: finished worktrees and their branches, local and on origin, removed only when nothing of value or in use is lost (ADR-0104)."""

import dataclasses
import fnmatch
import os
import re
import subprocess
import tempfile
import time
from pathlib import Path

from agent_tools import (
    lane_cleanup,
    lane_config,
    lane_status,
    owner,
    prune,
    prune_archive,
    reap_guards,
    tidy,
    tidy_copies,
)
from tasks import (
    dispatch_config,
    dispatch_job,
    dispatch_pool,
    dispatch_runtime,
    dispatch_state,
    services_install,
    stop_writes,
)
from tasks.board import records_dir
from tasks.projects import projects_path

PROTECTED = ("main", "master", "dev")
DETACHED = "detached, not a board-claim-* or agent-* leftover"
ENDED = ("merged", "closed")
KEPT = "kept: tidy.keep "
PARENT_NAME = re.compile(r"-parent(-|$)")
KEPT_CLASSES = (
    (r"kept: tidy\.keep", "tidy.keep"),
    (r"pull request #\d+ is open", "open pull request"),
    (r"never touched|the default, main|default, main or", "main, dev or a base"),
    (r"days old, under", "under the age limit"),
    (r"no origin/dev", "no origin/dev"),
    (r"unpushed", "unpushed commits"),
    (r"\bdoing\b", "doing roadmap item"),
    (r"stash", "stash"),
    (r"dispatch job|dispatcher", "dispatch job"),
    (r"\block", "lock"),
    (r"session wrote", "live session"),
    (r"uncommitted", "uncommitted work"),
    (r"Sessions row|lane file", "Sessions row"),
    (r"^no pull request", "no pull request, trunk lacks it"),
)


class ScheduleError(Exception):
    """A guard's input could not be read, so nothing is removed; the message names the fix."""


@dataclasses.dataclass
class Holds:
    """What keeps a tree: the dispatch job records, the live lock holders' tree texts and the stash subjects."""

    jobs: list[dict]
    locks: list[str]
    stashes: list[str]
    cfg: object = None


def _slash(text: str) -> str:
    return text.replace("\\", "/").lower().rstrip("/")


def read_config(proj):
    """The project's dispatch config; None for a project with no dispatch block."""
    path = projects_path()
    if proj.name not in services_install.dispatch_projects(path):
        return None
    try:
        return dispatch_config.load(proj.name, path)
    except dispatch_config.DispatchError as exc:
        raise ScheduleError(f"the dispatch config cannot be read, so no dispatcher tree or job is known: {exc}") from None


def read_jobs(proj, cfg=None) -> list[dict]:
    """The job records of the project's dispatch state folder; none for a project with no dispatch block."""
    cfg = cfg or read_config(proj)
    return dispatch_state.read_all(cfg.state_dir) if cfg else []


def read_locks(proj) -> list[str]:
    """The tree text of each lock folder in the verify state folder that a live process holds."""
    try:
        base = lane_status.verify_dir(proj)
    except lane_config.LaneConfigError as exc:
        raise ScheduleError(f"the verify state folder cannot be read, so no build lock is known: {exc}") from None
    if base is None or not base.is_dir():
        return []
    found = []
    for folder in (f for f in base.iterdir() if f.is_dir() and f.name.endswith(".lock")):
        if any(lane_status.alive(pid) for pid in reap_guards._lock_numbers(folder)):
            try:
                found.append((folder / "tree").read_text(encoding="utf-8"))
            except (OSError, UnicodeDecodeError):
                found.append("")
    return found


def read_stashes(root, run) -> list[str]:
    return prune._git(root, ["stash", "list", "--format=%gs"], run).splitlines()


def gather(proj, run) -> Holds:
    cfg = read_config(proj)
    return Holds(read_jobs(proj, cfg), read_locks(proj), read_stashes(proj.root, run), cfg)


def _in_text(path: str | None, text: str) -> bool:
    name = _slash(Path(path).name) if path else ""
    return bool(name) and f"/{name}" in _slash(text)


def holder(item: prune.Item, holds: Holds) -> str | None:
    """A reason a running dispatch job, a build lock or a stash holds the tree or branch, else None."""
    if item.path and holds.cfg and (dispatch_job.kept_tree(holds.cfg, item.path)
                                    or dispatch_pool.slot_of(holds.cfg, item.path) is not None):
        return "a dispatcher keeps this tree for its next job"
    newest: dict = {}
    for rec in holds.jobs:
        if rec.get("round", 0) >= newest.get(rec.get("item"), {}).get("round", -1):
            newest[rec.get("item")] = rec
    for rec in newest.values():
        mine = (item.branch and rec.get("branch") == item.branch) or (
            item.path and rec.get("worktree") and _slash(str(rec["worktree"])) == _slash(item.path))
        if mine and rec.get("state") not in dispatch_state.SETTLED:
            return f"the dispatch job {rec.get('item')} is {rec.get('state')} and may return to it"
    if item.path and any(_in_text(item.path, text) for text in holds.locks):
        return "a build lock holds it"
    head = item.head[:7]
    for subject in holds.stashes:
        if (item.branch and re.match(rf"(WIP on|On) {re.escape(item.branch)}:", subject)) or (
                not item.branch and head and f" {head}" in subject):
            return "a stash holds work for it"
    return None


def guard(item: prune.Item, ctx: dict, stranded: bool = False) -> str | None:
    """The reason to keep a removal prune allows, else None: a protected branch, a live session, unpushed commits (unless the branch's commits are to be bundled, then an open pull request at its tip), uncommitted paths or a holder."""
    run = ctx["run"]
    if item.branch and (item.branch in PROTECTED or item.branch == ctx["top"]):
        return "main, dev and the default branch are never touched"
    cfg = ctx["holds"].cfg
    if item.path and cfg and _under(item.path, str(dispatch_runtime.folder(cfg))):
        return "a dispatcher runtime snapshot"
    if item.path:
        live = tidy.live_session(item.path, ctx["now"], ctx["client_dir"])
        if live:
            return live
        dirty = None if item.force else prune._dirty(item.path, run)
        if dirty:
            return f"{dirty}: never removed"
    pull = ctx["pulls"].get(item.branch or "") or ctx["detached"].get(item.head)
    if stranded:
        if ctx["detached"].get(item.head):
            return f"pull request #{ctx['detached'][item.head]['number']} is open at its tip"
        return holder(item, ctx["holds"]) or ctx["landing"].keeps(item.branch or "") or None
    ahead = lane_cleanup.unpushed(ctx["root"], item.head, pull, run)
    if ahead != 0:
        return "unpushed work unreadable" if ahead is None else f"{ahead} unpushed commit{'s' * (ahead != 1)}: never removed"
    return holder(item, ctx["holds"])


def _remote(item: prune.Item, ctx: dict) -> prune.Item:
    """The item with its origin tip to delete when its pull request ended (merged or closed) and origin still holds that head or a tip the trunk holds."""
    if not item.branch or item.remote:
        return item
    state, pull = prune._state(ctx["grouped"].get(item.branch, []))
    if state not in ENDED:
        return item
    far = prune._git(ctx["root"], ["for-each-ref", "--format=%(objectname)",
                                   f"refs/remotes/{prune.REMOTE}/{item.branch}"], ctx["run"]).strip()
    if far and (far == pull.get("headRefOid") or ctx["landing"].held(far)):
        return dataclasses.replace(item, remote=far)
    return item


def scratch_roots() -> list[str]:
    return [tempfile.gettempdir()]


def _under(path: str, folder: str) -> bool:
    here, base = (os.path.normcase(os.path.realpath(p)) for p in (path, folder))
    return here.startswith(base.rstrip(os.sep) + os.sep)


def _throwaway(item: prune.Item, ctx: dict) -> str | None:
    """How a detached tree is clearly a throwaway (under a temp folder, or named *-parent or *-parent-* as a parent-tree check is), else None."""
    if any(_under(item.path, folder) for folder in ctx["scratch"]):
        return "under a temp folder"
    return "named like a parent-tree check" if PARENT_NAME.search(Path(item.path).name) else None


def _reachable(head: str, ctx: dict) -> bool:
    """True when the trunk or origin's dev holds the commit as an ancestor, so removing the tree loses no commit."""
    refs = [ctx["landing"].top, f"{prune.REMOTE}/dev"]
    return any(prune._exit(ctx["root"], ["merge-base", "--is-ancestor", head, ref], ctx["run"]) == 0 for ref in refs if ref)


def _scratch(item: prune.Item, ctx: dict) -> prune.Item:
    """A detached throwaway tree whose commit the trunk or dev holds and that sat idle for days is removable even when dirty."""
    kind = _throwaway(item, ctx)
    if not kind or ctx["detached"].get(item.head) or not _reachable(item.head, ctx):
        return item
    quiet = prune_archive.idle_hours(ctx["run"], item.path, ctx["now"])
    if quiet is None or quiet < ctx["days"] * 24:
        return item
    return dataclasses.replace(item, act=True, force=True,
                               reason=f"detached throwaway {kind}, its commit is on the trunk or dev, idle {quiet / 24:.0f} days")


def _detached(item: prune.Item, ctx: dict) -> prune.Item:
    """A detached tree the board-claim and agent rules keep becomes removable when the trunk holds its tip and no pull request is open at it, or when it is an idle throwaway."""
    if item.act or item.kind != "worktree" or item.branch or item.reason != DETACHED or not item.path:
        return item
    scratch = _scratch(item, ctx)
    if scratch.act:
        return scratch
    if ctx["detached"].get(item.head) or not ctx["landing"].held(item.head):
        return item
    return dataclasses.replace(item, act=True, reason="detached, its tip is on the trunk")


def _listed(item: prune.Item, patterns: list[str]) -> str | None:
    names = [n for n in (item.branch, Path(item.path).name if item.path else None) if n]
    return next((p for p in patterns if any(fnmatch.fnmatchcase(n, p) for n in names)), None)


def _checked(item: prune.Item, ctx: dict) -> prune.Item:
    pattern = _listed(item, ctx["keep"])
    if pattern:
        return dataclasses.replace(item, act=False, reason=f"{KEPT}{pattern}", tag="", remote="")
    if item.force:
        item = dataclasses.replace(item, act=False, force=False, reason=DETACHED)
    item = _detached(item, ctx)
    why = _stranded(item, ctx)
    if not item.act and not why:
        return item
    kept = guard(item, ctx, bool(why))
    if kept:
        return dataclasses.replace(item, act=False, bundle=False, reason=f"{why or item.reason}; kept: {kept}", tag="", remote="")
    if why:
        return _bundled(item, why, ctx)
    return dataclasses.replace(_remote(item, ctx), tag="", bundle=item.bundle and bool(item.path))


def _stranded(item: prune.Item, ctx: dict) -> str | None:
    """Why a local branch no worktree holds carries commits no remote has, else None: its pull request is merged or closed and its tip is not that pull request's head, or it has no pull request and the trunk does not hold it."""
    if item.kind != "branch" or item.path or not item.branch:
        return None
    state, pull = prune._state(ctx["grouped"].get(item.branch, []))
    if state in ENDED:
        if item.act and lane_cleanup.unpushed(ctx["root"], item.head, pull, ctx["run"]):
            return f"pull request #{pull['number']} is {state}, its tip is not the pull request's head"
        return None
    return prune.NO_PULL if state == "none" and (item.reason == prune.NO_PULL or item.bundle) else None


def tip_age(root, tip: str, now: float, run) -> float:
    """Days since the commit at tip."""
    return (now - float(prune._git(root, ["log", "-1", "--format=%ct", tip], run).strip() or "0")) / 86400


def _bundled(item: prune.Item, why: str, ctx: dict) -> prune.Item:
    """The branch as one to save to the pass's bundle and delete, once its tip is old enough and origin/dev is there to bundle against; else kept with the reason."""
    days = tip_age(ctx["root"], item.head, ctx["now"], ctx["run"])
    if not ctx["base"]:
        left = f"no {prune.REMOTE}/dev to bundle against"
    elif days < ctx["branch_days"]:
        left = f"{days:.0f} days old, under {ctx['branch_days']:g}"
    else:
        return dataclasses.replace(item, act=True, bundle=True, reason=f"{why}, {days:.0f} days old", tag="", remote="")
    return dataclasses.replace(item, act=False, bundle=False, reason=f"{why}; kept: {left}", tag="", remote="")


def context(proj, run, now: float, pulls: list[dict], client_dir, holds: Holds) -> dict:
    top = lane_status.trunk(proj.root, run)
    try:
        name = lane_status.trunk_name(proj.root, run)
    except lane_status.LaneStatusError as exc:
        raise prune.PruneError(str(exc)) from None
    base = prune._git(proj.root, ["for-each-ref", "--format=%(objectname)", prune_archive.BUNDLE_BASE], run).strip()
    folder = prune_archive.settings(proj)[0] or records_dir() / "prune" / "archive" / proj.name
    return {"bundles": folder / "bundles", "run": run, "now": now, "keep": list(lane_config.tidy(proj).get("keep", [])), "client_dir": client_dir, "root": proj.root, "holds": holds, "scratch": scratch_roots(), "days": int(lane_config.tidy(proj).get("days", tidy.DAYS)),
            "branch_days": prune_archive.bundle_days(proj), "base": base,
            "top": (name or "").removeprefix(f"{prune.REMOTE}/"), "grouped": prune._by_branch(pulls),
            "pulls": {b: prune._state(g)[1] for b, g in prune._by_branch(pulls).items()},
            "detached": {p["headRefOid"]: p for p in pulls if str(p["state"]).upper() == "OPEN"},
            "landing": prune.Landing(proj, proj.root, top, {}, {}, run, False)}


def plan(proj, run=None, now: float | None = None, pulls: list[dict] | None = None, client_dir: Path | None = None,
         holds: Holds | None = None) -> prune.Plan:
    """prune's plan for worktrees and branches, with origin branches, each removal kept again when a guard holds it; nothing is written."""
    run = run or subprocess.run
    now = time.time() if now is None else now
    found = prune.read_pulls(proj.github, run, proj.github_host) if pulls is None else pulls
    days = int(lane_config.tidy(proj).get("days", tidy.DAYS))
    answer = prune.plan(proj, run, now, pulls=found, lane_days=days, remote=True)
    ctx = context(proj, run, now, found, client_dir, holds or gather(proj, run))
    answer.items = [_checked(i, ctx) for i in answer.items]
    answer.items.sort(key=lambda i: (not i.act, i.kind, i.name))
    return answer


def kept_reason(reason: str) -> str:
    """The guard a keep line's reason comes from, as one short name."""
    return next((name for pattern, name in KEPT_CLASSES if re.search(pattern, reason)), "other")


def kept_line(answer: prune.Plan) -> list[str]:
    """One line counting the local branches the pass kept, by reason; none when it kept no branch."""
    counts: dict[str, int] = {}
    for item in answer.items:
        if item.branch and not item.act:
            name = kept_reason(item.reason)
            counts[name] = counts.get(name, 0) + 1
    if not counts:
        return []
    each = ", ".join(f"{n} {name}" for name, n in sorted(counts.items(), key=lambda kv: (-kv[1], kv[0])))
    total = sum(counts.values())
    return [f"kept {total} branch{'es' * (total != 1)}: {each}"]


def describe(answer: prune.Plan, apply: bool = False, verbose: bool = False) -> list[str]:
    acts = sum(i.act for i in answer.items)
    mode = "applying" if apply else "dry run, --apply acts"
    head = (f"scheduled tidy of {answer.project}: {answer.worktrees} worktrees, {answer.branches} local branches, "
            f"{answer.pulls} pull requests read; {acts} to remove, {len(answer.items) - acts} kept ({mode})")
    shown = [i for i in answer.items if i.act or verbose or i.reason.startswith(KEPT)]
    return ([head] + kept_line(answer) + ([answer.note] if answer.note else [])
            + [prune.line(i) + (tidy_copies.suffix(answer.copies, i.path) if i.act else "") for i in shown])


def apply(proj, answer: prune.Plan, run=None, now: float | None = None, client_dir: Path | None = None,
          holds: Holds | None = None, pulls: list[dict] | None = None) -> tuple[list[str], int]:
    """Reads every guard again, then removes each marked tree and deletes each branch the guards still allow, git's own checks on and no force; logs the plan lines and the results under the records."""
    stop_writes.check("scheduled tidy apply", answer.project)
    run = run or subprocess.run
    now = time.time() if now is None else now
    found = prune.read_pulls(proj.github, run, proj.github_host) if pulls is None else pulls
    ctx = context(proj, run, now, found, client_dir, holds or gather(proj, run))
    again = [_checked(i, ctx) if i.act else i for i in answer.items]
    skipped = [f"skipped {i.kind} {i.name}: {j.reason}" for i, j in zip(answer.items, again) if i.act and not j.act]
    done, failed = prune.apply(dataclasses.replace(answer, items=[i for i in again if i.act and not (i.bundle and not i.path)]), run)
    saved, bad = bundle_apply(proj.root, ctx["bundles"], [i for i in again if i.act and i.bundle and not i.path], run)
    return skipped + done + saved, failed + bad


def _tip(root, name: str, run) -> str:
    return prune._git(root, ["for-each-ref", "--format=%(objectname)", f"refs/heads/{name}"], run).strip()


def _checked_out(root, run) -> set[str]:
    """The branches a worktree has checked out right now; `update-ref -d` does not refuse these as `branch -D` does."""
    return {t.branch for t in owner.parse_trees(prune._git(root, ["worktree", "list", "--porcelain"], run)) if t.branch}


def bundle_apply(root, folder: Path, items: list[prune.Item], run) -> tuple[list[str], int]:
    """Writes the commits of the branches origin/dev lacks to one bundle, proves it restores into a bare repository holding only origin/dev, then deletes each branch whose tip is still the saved one; a bundle that fails to write or restore keeps every branch. Origin's copy is never touched."""
    lines: list[str] = []
    ready: list[prune.Item] = []
    try:
        for item in items:
            if _tip(root, item.branch, run) == item.head:
                ready.append(item)
            else:
                lines.append(f"skipped branch {item.name}: its tip is no longer {item.head[:8]}")
        base = prune_archive.BUNDLE_BASE
        wanted = {i.branch: i.head for i in ready if prune._exit(root, ["merge-base", "--is-ancestor", i.head, base], run) != 0}
        target = prune_archive.bundle_branches(run, root, folder, wanted)
    except (prune.PruneError, prune_archive.ArchiveError) as exc:
        return [f"failed branch {i.name}: {exc}; kept" for i in items], len(items)
    if target:
        lines.append(f"saved {len(wanted)} branch{'es' * (len(wanted) != 1)} to {target}, every tip restored from it")
    failed = 0
    for item in ready:
        where = f"saved in {target.name}" if item.branch in wanted else f"its tip is on {prune.REMOTE}/dev"
        if item.branch in _checked_out(root, run):
            lines.append(f"skipped branch {item.name}: a worktree has it checked out, kept ({where})")
            continue
        try:
            prune._git(root, ["update-ref", "-d", f"refs/heads/{item.branch}", item.head], run)
        except prune.PruneError as exc:
            moved = _tip(root, item.branch, run) != item.head
            lines.append(f"skipped branch {item.name}: its tip moved after the save, kept ({where})" if moved
                         else f"failed branch {item.name}: {exc}")
            failed += not moved
            continue
        prune._exit(root, ["config", "--remove-section", f"branch.{item.branch}"], run)
        lines.append(f"deleted branch {item.name} at {item.head[:8]}, {where}")
    return lines, failed


def log(proj_name: str, answer: prune.Plan, done: list[str]) -> Path | None:
    lines = [f"scheduled {prune.line(i)}" for i in answer.items if i.act] + [f"scheduled {text}" for text in done]
    return prune.log(proj_name, lines)


def run_pass(proj, do_apply: bool, verbose: bool = False, run=None, now: float | None = None,
             client_dir: Path | None = None, holds: Holds | None = None, pulls: list[dict] | None = None) -> tuple[list[str], int]:
    """The dry run's lines, and with do_apply the results; a guard input that cannot be read removes nothing."""
    run = run or subprocess.run
    try:
        found = prune.read_pulls(proj.github, run, proj.github_host) if pulls is None else pulls
        answer = plan(proj, run, now, found, client_dir, holds)
    except (prune.PruneError, lane_config.LaneConfigError) as exc:
        raise ScheduleError(str(exc)) from None
    lines = describe(answer, do_apply, verbose)
    failed = 0
    if do_apply:
        done, failed = apply(proj, answer, run, now, client_dir, holds, found)
        lines += done
        log(proj.name, answer, done)
    return lines, failed
