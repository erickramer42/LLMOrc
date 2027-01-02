"""Which worktrees and local branches are finished, judged by each branch's pull request on GitHub or by the trunk holding it, and their removal (ADR-0104)."""

import json
import re
import subprocess
import time
from dataclasses import dataclass, field
from pathlib import Path

from agent_tools import lane_config, lane_status, owner, prune_archive, roadmap, tidy_copies
from tasks import github_host, stop_writes
from tasks.board import records_dir

MAX_PULLS = 1000
LEFTOVERS = ("board-claim-", "agent-")
ALWAYS_KEPT = ("main", "master")
TAG_PREFIX = "prune/"
NO_PULL = "no pull request on this branch"
THROUGH = "landed through"
BUNDLED = "its tip's own patches are not proven on the trunk, so its commits are bundled first"
DISPATCH = "dispatch/"
BOARD_PR = re.compile(r"board-pr(\d+)-")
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
    archive: str = ""
    ref: str = ""
    force: bool = False
    bundle: bool = False


@dataclass
class Plan:
    project: str
    root: Path
    items: list[Item] = field(default_factory=list)
    worktrees: int = 0
    branches: int = 0
    pulls: int = 0
    note: str = ""
    archive_dir: Path | None = None
    copies: tidy_copies.Copies | None = None
    orphans: list[tidy_copies.Orphan] = field(default_factory=list)
    copy_notes: list[str] = field(default_factory=list)
    bundle_base: str = ""


@dataclass
class Auto:
    """The rules prune runs by with no person: the board rows, the days past which a branch with no pull request goes, and the clock."""

    rows: list
    days: float
    now: float
    hours: float = 6.0


def _call(run, args: list[str], what: str, host: str = github_host.DEFAULT_HOST) -> str:
    try:
        done = run(args, capture_output=True, check=False, **github_host.gh_kwargs(host))
    except OSError as exc:
        raise PruneError(f"{what} could not run: {exc}") from None
    if done.returncode != 0:
        detail = (done.stderr or b"").decode("utf-8", "replace").strip()
        raise PruneError(f"{what} failed: {detail[:300] or done.returncode}")
    return (done.stdout or b"").decode("utf-8", "replace")


def _git(root, args: list[str], run) -> str:
    return _call(run, ["git", "--no-optional-locks", "-C", str(root), *args], f"git {args[0]}")


def read_pulls(github: str, run, host: str = github_host.DEFAULT_HOST) -> list[dict]:
    """Every pull request, any state, from the repository itself; a pull request from a fork never counts for a local branch."""
    args = ["gh", "pr", "list", "--repo", github, "--state", "all", "--limit", str(MAX_PULLS), "--json",
            "number,headRefName,headRefOid,baseRefName,state,isCrossRepository"]
    try:
        found = json.loads(_call(run, args, "gh pr list", host) or "[]")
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


def _protected(root, trees: list[owner.Tree], pulls: list[dict], run, trunk: str | None = None) -> set[str]:
    kept = set(ALWAYS_KEPT) | {p["baseRefName"] for p in pulls}
    kept |= {t.branch for t in trees[:1] if t.branch}
    try:
        top = lane_status.trunk_name(root, run, trunk)
    except lane_status.LaneStatusError as exc:
        raise PruneError(str(exc)) from None
    if top:
        kept.add(top.removeprefix("origin/"))
    return kept


def _named(name: str, rows: list) -> str | None:
    return next((k for k, text in rows if lane_status._token(name).search(text)), None)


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

    def __init__(self, proj, root, top: str | None, marks: dict, holders: dict, run, remote: bool, auto: Auto | None = None,
                 pulls: list[dict] | None = None):
        self.proj, self.root, self.top, self.run, self.remote = proj, root, top, run, remote
        self.marks, self.holders, self.auto = marks, holders, auto
        self.pulls = {p["number"]: str(p["state"]).upper() for p in pulls or []}
        self._doing: tuple[list[str], list[str]] | None = None
        self._items: list[dict] | None = None
        self._records: list[dict] | None = None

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
            items = [i for i in self.items() if i.get("state") == "doing"]
            self._doing = ([str(i.get("lane", "")) for i in items], [str(i.get("id", "")) for i in items])
        return self._doing

    def items(self) -> list[dict]:
        """The roadmap's items; none for a project with no roadmap block, a refusal when its file cannot be read."""
        if self._items is None:
            try:
                cfg = roadmap.config(self.proj)
            except roadmap.RoadmapError:
                self._items = []
                return self._items
            try:
                self._items = [i for i in roadmap.read(cfg.file) if isinstance(i, dict)]
            except roadmap.RoadmapError as exc:
                raise PruneError(f"cannot read the roadmap, so no doing item is known: {exc}") from None
        return self._items

    def records(self) -> list[dict]:
        """The project's dispatch job records; none when it has no dispatcher or they cannot be read, so no branch counts as landed by them."""
        if self._records is None:
            from tasks import dispatch_config, dispatch_state
            try:
                self._records = dispatch_state.read_all(dispatch_config.load(self.proj.name).state_dir)
            except (dispatch_config.DispatchError, OSError):
                self._records = []
        return self._records

    def through(self, name: str) -> tuple[bool, str]:
        """(landed, reason) for a dispatch branch the trunk does not hold, from the job records of the item whose record names
        this exact branch: one of them names a merged pull request, or the roadmap has the item done at a commit on the trunk.
        A running job, an open or doing item, or a record of the item that cannot be read keeps it; no such landing is NO_PULL."""
        if not name.startswith(DISPATCH):
            return False, NO_PULL
        recs = self.records()
        own = [r for r in recs if r.get("branch") == name]
        if not own:
            return False, NO_PULL
        key = max(own, key=lambda r: (r.get("started") or "", r.get("round", 0)))["item"]
        mine = [r for r in recs if r.get("item") == key]
        merged = sorted({r["pr"] for r in mine if isinstance(r.get("pr"), int) and self.pulls.get(
            r["pr"], "MERGED" if r.get("state") == "merged" else "") == "MERGED"})
        entry = next((i for i in self.items() if i.get("id") == key), {})
        sha = str(entry.get("sha") or "") if entry.get("state") == "done" else ""
        on_trunk = bool(sha and self.top) and _exit(self.root, ["merge-base", "--is-ancestor", sha, self.top], self.run) == 0
        if not merged and not on_trunk:
            return False, NO_PULL
        if any(r.get("state") == "unreadable" for r in mine):
            return False, f"{NO_PULL}; a dispatch record of the item {key} cannot be read"
        if any(r.get("state") == "running" for r in mine):
            return False, f"{NO_PULL}; the dispatch item {key} has a running job"
        if entry.get("state") in ("open", "doing"):
            return False, f"{NO_PULL}; the roadmap item {key} is {entry['state']}"
        how = (f"#{merged[-1]}, the merged pull request of the dispatch item {key}" if merged
               else f"the dispatch item {key}, done at {sha[:12]} on the trunk")
        return True, f"{THROUGH} {how}; {BUNDLED}"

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
        """(removable, reason, the origin tip to delete) for a branch with no pull request; a branch landed through its dispatch
        item's pull request (through) is removable with its commits bundled first, its origin branch with it only at that tip."""
        how = self.held(tip)
        if not how:
            landed, why = self.through(name)
            kept = self.keeps(name, tree) if landed else ""
            if kept or not landed:
                return False, kept or why, ""
            far = self.far(name) if self.remote else ""
            if far and far != tip:
                return True, f"{why}; {REMOTE}/{name} kept, its tip is not the bundled one", ""
            return True, why, far
        kept = self.keeps(name, tree)
        if kept:
            return False, kept, ""
        reason = f"{NO_PULL}, {how}"
        if not self.remote:
            return True, reason, ""
        far = self.far(name)
        if not far:
            return True, reason, ""
        if not self.held(far):
            return True, f"{reason}; {REMOTE}/{name} kept, its tip is not on the trunk", ""
        return True, reason, far

    def far(self, name: str) -> str:
        """The tip of the branch's origin copy as this clone last fetched it, or an empty string."""
        return _git(self.root, ["for-each-ref", "--format=%(objectname)", f"refs/remotes/{REMOTE}/{name}"], self.run).strip()

    def idle(self, tip: str) -> tuple[float, bool]:
        """The days since the tip's commit and whether that is past the limit, under auto."""
        stamp = _git(self.root, ["log", "-1", "--format=%ct", tip], self.run).strip() or "0"
        days = (self.auto.now - float(stamp)) / 86400
        return days, days > self.auto.days


def _archive_ref(root, label: str, tip: str, day: str, run) -> str:
    def held(ref: str) -> str:
        return _git(root, ["for-each-ref", "--format=%(objectname)", ref], run).strip()
    return prune_archive.ref_for(label, tip, held, day)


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
         lane_days: float | None = None, remote: bool = False, auto: bool = False,
         scan_copies: bool = False, purge_copies: bool = False) -> Plan:
    """Each worktree but the main checkout and each local branch no worktree holds, as remove or keep with the reason; lane_days lets a lane file older than that stop holding; remote adds the origin branch of each branch the trunk holds; auto applies the rules for a run with no person (ADR-0104); scan_copies lists the synced copies no worktree names and purge_copies marks them for removal."""
    run = run or subprocess.run
    day = time.strftime("%Y%m%d", time.localtime(time.time() if now is None else now))
    root = proj.root
    if not proj.github:
        raise PruneError(f"project {proj.name!r} has no github repository: add one to its projects.json entry")
    trees = owner.parse_trees(_git(root, ["worktree", "list", "--porcelain"], run))
    found = read_pulls(proj.github, run, proj.github_host) if pulls is None else pulls
    grouped = _by_branch(found)
    rows = _rows(proj)
    marks = raw = lane_status.lane_marks(trees)
    rule = None
    if auto:
        try:
            folder, days, hours = prune_archive.settings(proj)
        except lane_config.LaneConfigError as exc:
            raise PruneError(str(exc)) from None
        rule = Auto(rows, days, time.time() if now is None else now, hours)
    if lane_days is not None:
        marks = _fresh_marks(marks, time.time() if now is None else now, lane_days)
    number_branch = {p["number"]: p["headRefName"] for p in found}
    held = lane_status.holdings(rows, trees, marks, number_branch.get)
    holders = {t.path: key for key, got in held.items() for t, _, _ in got}
    try:
        trunk = lane_status.trunk(root, run)
    except lane_status.LaneStatusError as exc:
        raise PruneError(str(exc)) from None
    protected = _protected(root, trees, found, run, trunk)
    answer = Plan(proj.name, root, worktrees=max(len(trees) - 1, 0), pulls=len(found))
    if len(found) >= MAX_PULLS:
        answer.note = f"gh returned {MAX_PULLS} pull requests, the limit: older branches count as having none"
    landing = Landing(proj, root, trunk, raw, holders, run, remote, rule, found)
    top = lane_status.trunk_name(root, run, trunk) if trunk else ""
    answer.bundle_base = f"refs/remotes/{top}" if top else ""
    if rule:
        answer.archive_dir = folder or records_dir() / "prune" / "archive" / proj.name
    for tree in trees[1:]:
        answer.items.append(_worktree(tree, grouped, found, protected, marks, holders, root, day, run, landing, rows))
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
    try:
        answer.copies = tidy_copies.of(proj)
    except lane_config.LaneConfigError as exc:
        raise PruneError(str(exc)) from None
    if answer.copies and scan_copies:
        found = tidy_copies.scan(answer.copies, root, run, purge_copies)
        answer.orphans, answer.copy_notes = found.orphans, found.notes
    return answer


def _worktree(tree, grouped, found, protected, marks, holders, root, day, run, landing, rows=()) -> Item:
    label = tree.branch or Path(tree.path).name
    far, ref, through = "", "", False
    auto = landing.auto

    def verdict(act: bool, reason: str, pull: dict | None = None, dirty: str = "") -> Item:
        tag = ""
        if act and not ref and not through and _unpushed(root, tree.head, pull, run):
            tag = _tag(label, day)
        return Item("worktree", label, tree.path, tree.branch, tree.head, act, reason, tag,
                    remote=far if act else "", archive=dirty if act else "", ref=ref if act else "", bundle=act and through)

    if tree.prunable:
        return verdict(False, "its folder is gone: git worktree prune clears it")
    if tree.branch in protected:
        return verdict(False, "a branch that is the default, main or a pull request's base")
    if tree.locked is not None:
        return verdict(False, f"locked{f' ({tree.locked})' if tree.locked else ''}")
    if auto:
        quiet = prune_archive.idle_hours(run, tree.path, auto.now)
        if quiet is None or quiet < auto.hours:
            return verdict(False, "active, its newest change is unreadable" if quiet is None else f"active {quiet:.0f} h ago")
    if not auto and tree.path in marks:
        return verdict(False, f"its lane file names {marks[tree.path]}")
    if not auto and tree.path in holders:
        return verdict(False, f"the Sessions row {holders[tree.path]} holds it")
    if tree.branch:
        state, pull = _state(grouped.get(tree.branch, []))
        if state == "open":
            return verdict(False, f"pull request #{pull['number']} is open")
        named = _named(tree.branch, rows) if auto else None
        if named:
            return verdict(False, f"the Sessions row {named} names it")
        if state == "none":
            landed, why, far = landing.verdict(tree.branch, tree.head, tree)
            through = landed and why.startswith(THROUGH)
            if not landed and auto and why == NO_PULL:
                days, old = landing.idle(tree.head)
                why = f"{NO_PULL}, {days:.0f} days old"
                if not old:
                    return verdict(False, why)
                ref = _archive_ref(root, label, tree.head, day, run)
            elif not landed:
                return verdict(False, why)
        else:
            why = f"pull request #{pull['number']} is {state}"
    else:
        number = BOARD_PR.match(Path(tree.path).name) if auto else None
        if number:
            pull = next((p for p in found if p["number"] == int(number[1])), None)
            if pull is None or str(pull["state"]).upper() == "OPEN":
                return verdict(False, f"pull request #{number[1]} is {'open' if pull else 'not found'}")
            why = f"pull request #{number[1]} is {str(pull['state']).lower()}"
        else:
            if not Path(tree.path).name.startswith(LEFTOVERS):
                return verdict(False, "detached, not a board-claim-* or agent-* leftover")
            state, pull = _detached_state(found, tree.head)
            if state == "open":
                return verdict(False, f"pull request #{pull['number']} is open at its head")
            why = "a detached leftover with no open pull request"
    dirty = _dirty(tree.path, run)
    if dirty and auto and not through and not dirty.startswith("status unreadable"):
        ref = _archive_ref(root, label, tree.head, day, run)
        return verdict(True, why, pull, dirty)
    if dirty:
        kept = verdict(False, dirty)
        kept.dirty = True
        return kept
    return verdict(True, why, pull)


def _branch(name, head, grouped, protected, rows, root, day, run, landing) -> Item:
    def verdict(act: bool, reason: str, pull: dict | None = None, far: str = "", bundle: bool = False) -> Item:
        tag = _tag(name, day) if act and not bundle and _unpushed(root, head, pull, run) else ""
        return Item("branch", name, None, name, head, act, reason, tag, remote=far, bundle=act and bundle)

    if name in protected:
        return verdict(False, "the default, main or a pull request's base")
    named = _named(name, rows)
    if named:
        return verdict(False, f"the Sessions row {named} names it")
    state, pull = _state(grouped.get(name, []))
    if state == "open":
        return verdict(False, f"pull request #{pull['number']} is open")
    if state == "none":
        landed, why, far = landing.verdict(name, head)
        if not landed and landing.auto and why == NO_PULL:
            days, old = landing.idle(head)
            why = f"{NO_PULL}, {days:.0f} days old"
            ref = _archive_ref(root, name, head, day, run) if old else ""
            return Item("branch", name, None, name, head, old, why, ref=ref)
        return verdict(landed, why, far=far, bundle=why.startswith(THROUGH))
    return verdict(True, f"pull request #{pull['number']} is {state}", pull)


def line(item: Item) -> str:
    where = f" ({item.path})" if item.path else ""
    tag = f"; tag {item.tag} first, its tip is on no remote ref" if item.tag else ""
    tag += f"; {item.archive}: its changes are saved first" if item.archive else ""
    tag += f"; tip kept as {item.ref}" if item.ref else ""
    tag += "; any uncommitted files go with it" if item.force else ""
    tag += "; its commits are saved to a git bundle and restored from it first" if item.bundle and BUNDLED not in item.reason else ""
    far = f"; also delete {REMOTE}/{item.branch} at {item.remote[:8]}" if item.remote else ""
    verb = "remove" if item.act else "keep"
    return f"{verb} {item.kind} {item.name}{where}: {item.reason}{tag}{far}"


def header(answer: Plan, apply: bool) -> str:
    acts = sum(i.act for i in answer.items)
    mode = "applying" if apply else "dry run, --apply acts"
    return (f"prune of {answer.project}: {answer.worktrees} worktrees, {answer.branches} local branches, "
            f"{answer.pulls} pull requests read; {acts} to remove, {len(answer.items) - acts} kept ({mode})")


def describe(answer: Plan, apply: bool = False) -> list[str]:
    return ([header(answer, apply)] + ([answer.note] if answer.note else [])
            + [line(i) + (tidy_copies.suffix(answer.copies, i.path) if i.act else "") for i in answer.items]
            + tidy_copies.lines(answer.copies, answer.orphans, answer.copy_notes))


def _steps(item: Item, answer: Plan, run) -> list[tuple[str, list[str], str]]:
    """Each action for the item as (result line, git arguments, directory); the directory is the repository unless the tree itself."""
    stop_writes.check("prune apply", answer.project)
    root, steps = str(answer.root), []
    if item.ref:
        steps.append((f"kept {item.head[:8]} as {item.ref}", ["update-ref", item.ref, item.head], root))
    if item.tag:
        steps.append((f"tagged {item.tag} at {item.head[:8]}", ["tag", item.tag, item.head], root))
    if item.archive:
        steps.append((f"cleared the saved changes of {item.path}", ["reset", "--hard", "-q"], item.path))
        steps.append(("", ["clean", "-fdq"], item.path))
    if item.path:
        steps.append((f"removed worktree {item.path}", ["worktree", "remove", *(["--force"] if item.force else []), item.path], root))
    if item.branch:
        steps.append((f"deleted branch {item.branch} at {item.head[:8]}", ["branch", "-D", "--", item.branch], root))
    if item.remote:
        lease = f"--force-with-lease=refs/heads/{item.branch}:{item.remote}"
        steps.append((f"deleted {REMOTE}/{item.branch} at {item.remote[:8]}",
                      ["push", "--delete", lease, REMOTE, f"refs/heads/{item.branch}"], root))
    return steps


def _origin_gone(item: Item, text: str, where: str, run) -> bool:
    """True when the step (by its result line) deletes the item's origin branch and origin's own branch list (git ls-remote, never the tracking ref) no longer holds it, as when GitHub deleted it on merge; the stale tracking ref is dropped. A list that cannot be read raises PruneError."""
    if not item.remote or text != f"deleted {REMOTE}/{item.branch} at {item.remote[:8]}":
        return False
    if _git(where, ["ls-remote", "--heads", REMOTE, f"refs/heads/{item.branch}"], run).strip():
        return False
    _exit(where, ["update-ref", "-d", f"refs/remotes/{REMOTE}/{item.branch}"], run)
    return True


def _save(item: Item, answer: Plan, run) -> str:
    """The saved file's line for a dirty tree, an empty string for any other item; ArchiveError when it could not be saved."""
    if not item.archive:
        return ""
    if answer.archive_dir is None:
        raise prune_archive.ArchiveError("no archive folder is set")
    target = prune_archive.save_changes(run, answer.archive_dir, item.name, item.path)
    return f"saved the changes of {item.path} to {target}"


def _bundle(item: Item, answer: Plan, run) -> str:
    """The saved bundle's line for an item marked bundle, an empty string for any other; ArchiveError when the bundle cannot
    be written or does not restore the tip, or when there is no trunk to bundle against."""
    if not item.bundle:
        return ""
    base = answer.bundle_base or prune_archive.BUNDLE_BASE
    if _exit(answer.root, ["merge-base", "--is-ancestor", item.head, base], run) == 0:
        return f"kept no bundle of {item.branch}: its tip {item.head[:8]} is on {base}"
    folder = (answer.archive_dir or records_dir() / "prune" / "archive" / answer.project) / "bundles"
    target = prune_archive.bundle_branches(run, answer.root, folder, {item.branch: item.head}, base)
    return f"saved branch {item.branch} at {item.head[:8]} to {target}, its tip restored from it"


def apply(answer: Plan, run=None) -> tuple[list[str], int]:
    """Saves a dirty tree's changes or a bundle item's commits, keeps the ref, tags, removes each tree and deletes each branch plan() marked, git's own checks on (no force); a tree not dirty at the plan is read clean again first; the result lines and the number that failed."""
    stop_writes.check("prune apply", answer.project)
    run = run or subprocess.run
    done, failed = [], 0
    for item in (i for i in answer.items if i.act):
        dirty = None if item.archive or item.force else (_dirty(item.path, run) if item.path else None)
        if dirty:
            done.append(f"skipped {item.kind} {item.name}: {dirty} now")
            failed += 1
            continue
        try:
            saved = _save(item, answer, run) or _bundle(item, answer, run)
        except prune_archive.ArchiveError as exc:
            done.append(f"failed {item.kind} {item.name}: {exc}; kept")
            failed += 1
            continue
        done += [saved] if saved else []
        for text, args, where in _steps(item, answer, run):
            try:
                if _origin_gone(item, text, where, run):
                    done.append(f"{REMOTE}/{item.branch} was already gone from {REMOTE}")
                    continue
                _git(where, args, run)
            except PruneError as exc:
                done.append(f"failed {item.kind} {item.name}: {exc}")
                failed += 1
                break
            done += [text] if text else []
        else:
            if item.path and answer.copies:
                got, bad = tidy_copies.remove(answer.copies, answer.root, [Path(item.path).name], run)
                done += got
                failed += bad
    if answer.copies and answer.orphans:
        got, bad = tidy_copies.purge(answer.copies, answer.root, answer.orphans, run)
        done += got
        failed += bad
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
