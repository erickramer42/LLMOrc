"""Batches of different areas that are ready to close, closed as one pull request: which go together, how long one waits for the others, the one branch built from theirs, and the member a fix round goes to (ADR-0189)."""

import re
import subprocess
from datetime import datetime, timedelta
from typing import Callable, Dict, List, Optional, Set, Tuple

from tasks import (
    dispatch_batch,
    dispatch_batch_rebuild,
    dispatch_fill_holds,
    dispatch_fold,
    dispatch_hold_text,
    dispatch_state,
    stop_writes,
)
from tasks.dispatch_config import Config

Say = Callable[[str], None]
FOLD = "fold"
READY = "close_ready"
PATH = re.compile(r"([^\s:()\[\]`'\"]+):\d+")
NO_ROUND = ("running", "merged", "closed", "dropped")
Close = Tuple[str, List[dict]]


def _files(cfg: Config, head: Optional[str], run: Callable) -> Optional[Set[str]]:
    """The files the batch changed against the trunk, as the fold cap counts them (dispatch_fold); None when git cannot say."""
    if not head:
        return None
    try:
        out = run(["git", "-C", str(cfg.repo), "diff", "--name-only", f"origin/{cfg.trunk}...{head}"], capture_output=True, text=True,
                  encoding="utf-8", check=False, timeout=dispatch_fold.DIFF_S)
    except (OSError, subprocess.TimeoutExpired):
        return None
    return {line for line in (out.stdout or "").splitlines() if line.strip()} if out.returncode == 0 else None


def _since(cfg: Config, good: List[dict], now: datetime) -> Tuple[datetime, bool]:
    """(when the batch was first seen ready to close, whether that is this fill): kept in its newest member's record, so a
    member that joins later starts the wait again."""
    lead = good[-1]
    try:
        return datetime.fromisoformat(str(lead[READY])), False
    except (KeyError, ValueError):
        lead[READY] = now.isoformat(timespec="seconds")
        dispatch_state.write(cfg.state_dir, lead)
        return datetime.fromisoformat(lead[READY]), True


def _held(cfg: Config) -> Set[str]:
    """The batches whose pull request the text check holds (a fill hold) or that a person gave a text with `dispatch
    hold-text`: both are kept under the batch's own name, so the hold ends and the text is used only when that batch opens."""
    mark = dispatch_fill_holds.BATCH
    return {key[len(mark):] for key in dispatch_fill_holds.read(cfg) if key.startswith(mark)} | set(dispatch_hold_text.read(cfg))


def _alone(verdict, landed: Dict[str, List[dict]], held: Set[str]) -> bool:
    """Whether the batch never closes with another: it is one already, it holds a safety or report line, a member that
    landed on the trunk is still on its branch, or its pull request text is held or was given by a person."""
    return dispatch_batch.folded(verdict.good) or verdict.batch in landed or verdict.batch in held \
        or any(r.get("safety") or r.get("report") for r in verdict.good)


def plan(cfg: Config, records: List[dict], ready: list, say: Say, run: Callable = subprocess.run,
         now: Optional[datetime] = None) -> List[Close]:
    """The pull requests this fill opens for the batches that are ready to close (dispatch_batch.Verdict), each as (batch,
    members). Without `dispatch.fold_areas` that is each batch, as before. With it, the batches first seen ready within
    `window_min` of the oldest go together, up to `parts` batches and `files` changed files, and are built into one branch
    (`build`); a set under `parts` waits, up to `window_min` from its oldest, while another batch of the project is not ready
    yet. A batch that cannot go with another (`_alone`), and every batch of a set that git refuses, closes alone."""
    caps = cfg.fold_areas
    if caps is None or not ready:
        return [(v.batch, v.good) for v in ready]
    now = now or datetime.now().astimezone()
    landed, held = dispatch_batch_rebuild.pending(records), _held(cfg)
    out, able = [], []
    for verdict in ready:
        files = None if _alone(verdict, landed, held) else _files(cfg, verdict.good[-1].get("head"), run)
        if files is None or len(files) > caps.files:
            out.append((verdict.batch, verdict.good))
        else:
            able.append((*_since(cfg, verdict.good, now), verdict, files))
    able.sort(key=lambda row: row[0])
    at_work = len(dispatch_batch.forming(records)) - len(ready)
    window = timedelta(minutes=caps.window_min)
    while able:
        first, _, lead, files = able[0]
        group = [lead]
        for since, _, verdict, more in able[1:]:
            if len(group) < caps.parts and since - first <= window and len(files | more) <= caps.files:
                group.append(verdict)
                files = files | more
        rest = [row for row in able if all(row[2] is not v for v in group)]
        if len(group) < caps.parts and at_work > 0 and now - first < window:
            for _, fresh, verdict, _ in able:
                if fresh and any(verdict is v for v in group):
                    say(f"batch {verdict.batch} is ready to close and waits up to {caps.window_min} min for another batch "
                        "to close with it as one pull request (dispatch.fold_areas)")
        else:
            made = build(cfg, records, group, say, run) if len(group) > 1 else None
            out.extend([made] if made else [(v.batch, v.good) for v in group])
        able = rest
    return out


def build(cfg: Config, records: List[dict], group: list, say: Say, run: Callable = subprocess.run) -> Optional[Close]:
    """The batches as one: (its name, its members in the order of its branch), or None with the reason said and nothing
    changed. The batch with the newest member goes last, so that member is the pull request's record. Each batch branch must
    be at its newest member's head, a line of single-parent commits from the trunk through each member's head, and merge
    onto the trunk with no conflict (`git merge-tree`); each batch after the first is replayed onto the one before
    (dispatch_batch_rebuild), the result must merge onto the trunk too, and it is pushed as a new branch
    `dispatch/batch-fold-<n>`. Each member's record then moves to the new batch with its replayed head and keeps the batch
    it came from, its place in the line and the files its commits changed (`fold`)."""
    batches = sorted(group, key=lambda v: dispatch_state.newest(v.good[-1]))
    names = ", ".join(v.batch for v in batches)

    def refuse(why: str) -> None:
        say(f"batches {names} close each alone, not as one pull request: {why}")

    rows = [r for v in batches for r in v.good]
    tree = dispatch_batch_rebuild._tree(rows)
    if tree is None:
        return refuse("no member's worktree is left to build the branch in")
    reason = stop_writes.reason(project=cfg.project, repo=cfg.github)
    if reason:
        return refuse(reason)

    def git(*args: str) -> Tuple[int, str]:
        return dispatch_batch_rebuild._git(tree, run, *args)

    trunk = f"origin/{cfg.trunk}"
    if git("fetch", "--quiet", "origin", cfg.trunk, *(dispatch_batch.branch(v.batch) for v in batches))[0] != 0:
        return refuse("origin could not be fetched")
    at, moved, files = "", {}, {}
    for verdict in batches:
        target = dispatch_batch.branch(verdict.batch)
        tip = git("rev-parse", "--verify", "--quiet", f"origin/{target}^{{commit}}")[1]
        base = git("merge-base", trunk, tip)[1] if tip else ""
        line = [base, *(r.get("head") or "" for r in verdict.good)]
        if not base or tip != line[-1] or any(not b or git("merge-base", "--is-ancestor", a, b)[0] != 0 for a, b in zip(line, line[1:])):
            return refuse(f"{target} does not hold its members' commits on a line from {cfg.trunk} to its newest member's head")
        if git("rev-list", "--merges", f"{base}..{tip}")[1]:
            return refuse(f"{target} holds a merge commit")
        if git("merge-tree", "--write-tree", "--name-only", "--no-messages", trunk, tip)[0] != 0:
            return refuse(f"{target} conflicts with {cfg.trunk}")
        for since, rec in zip(line, verdict.good):
            files[rec["item"]] = sorted(dispatch_batch_rebuild._touched(tree, run, since, rec["head"]))
        if not at:
            at = tip
            continue
        at, got, why = dispatch_batch_rebuild._replay(tree, at, base, tip, run)
        if why:
            return refuse(f"{target} conflicts with the batches before it")
        moved.update(got)
    if git("merge-tree", "--write-tree", "--name-only", "--no-messages", trunk, at)[0] != 0:
        return refuse(f"together they conflict with {cfg.trunk}")
    fold = dispatch_batch.next_id(records, FOLD)
    failed = dispatch_batch_rebuild._push(cfg, tree, dispatch_batch.branch(fold), "", at, run)
    if failed:
        return refuse(f"{dispatch_batch.branch(fold)} was not pushed: {failed}")
    for seq, (rec, was) in enumerate((r, v.batch) for v in batches for r in v.good):
        rec.update(batch=fold, head=moved.get(rec["head"], rec["head"]), fold={"from": was, "seq": seq, "files": files[rec["item"]]})
        rec.pop(READY, None)
        dispatch_state.write(cfg.state_dir, rec)
    say(f"batches {names} close as one pull request on {dispatch_batch.branch(fold)}: {len(rows)} members, {len(moved)} commits replayed")
    return fold, rows


def same(rec: dict, other: dict) -> bool:
    """Whether `other` is a round of the job `rec` is the record of: a round of its item, or, for batches closed as one, any
    member's round on the pull request, so its fix rounds are counted once whichever member each went to."""
    return other["item"] == rec["item"] or bool(rec.get("fold") and rec.get("pr") and other.get("pr") == rec["pr"])


def owner(rec: dict, records: List[dict], held: List[str]) -> dict:
    """The record a fix round of the pull request starts from. For batches closed as one it is the latest record of the
    member whose commits changed every file the held items name (`<file>:<line>`), when that is one member and each named
    file is that member's alone; else `rec`, the pull request's record, so one job takes them all."""
    if not rec.get("fold") or not rec.get("pr"):
        return rec
    files = {r["item"]: set(r["fold"]["files"]) for r in records if r.get("pr") == rec["pr"] and r.get("fold")}
    named = {found.replace("\\", "/") for line in held for found in PATH.findall(line)}
    owners = [{item for item, mine in files.items() if path in mine} for path in named]
    if not owners or any(len(who) != 1 for who in owners) or len(set().union(*owners)) != 1:
        return rec
    who = dispatch_state.latest(records, next(iter(owners[0])))
    return who if who and who.get("pr") == rec["pr"] and who["state"] not in NO_ROUND else rec
