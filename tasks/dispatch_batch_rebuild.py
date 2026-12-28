"""A batch whose member landed on the trunk by another road: the member leaves as landed (`dispatch drop` on a batched job) and the batch branch is rebuilt without its commits at the next fill; the files a batch pull request conflicts with the trunk in, kept for status (ADR-0169)."""

import os
import subprocess
from pathlib import Path
from typing import Callable, Dict, List, Optional, Tuple

from tasks import dispatch_batch, dispatch_job, dispatch_push_guard, dispatch_readback, dispatch_state, stop_writes
from tasks.dispatch_config import Config

Say = Callable[[str], None]
PR_STATES = ("draft", "ready", "held", "armed", "merge-ready")
SHOWN_FILES = 12
NOTE_CHARS = 200


def mark(rec: dict) -> None:
    """A dropped batched member whose commits the batch branch still holds: the next fill takes them out."""
    rec[dispatch_batch.LANDED] = rec["batch"]


def pending(records: List[dict]) -> Dict[str, List[dict]]:
    """Each batch with a dropped member to take out: those members, oldest start first."""
    out: Dict[str, List[dict]] = {}
    for rec in sorted(dispatch_state.latest_per_item(records), key=dispatch_state.newest):
        if rec.get(dispatch_batch.LANDED) and rec["state"] == "dropped":
            out.setdefault(rec[dispatch_batch.LANDED], []).append(rec)
    return out


def due(records: List[dict]) -> bool:
    return bool(pending(records))


def _git(tree: Path, run: Callable, *args: str, **kw) -> Tuple[int, str]:
    try:
        out = run(["git", "-C", str(tree), *args], capture_output=True, text=True, encoding="utf-8", check=False,
                  timeout=dispatch_job.PUSH_S, **kw)
    except (OSError, subprocess.TimeoutExpired):
        return 1, ""
    return out.returncode, (out.stdout or "").strip()


def _place(rec: dict) -> tuple:
    """A member's place on its batch branch: by start, and in a set of batches closed as one by its place in that line
    (ADR-0189), since the batches' starts interleave."""
    return ((rec.get("fold") or {}).get("seq", -1), dispatch_state.newest(rec))


def _members(records: List[dict], batch: str) -> List[dict]:
    return [r for r in sorted(dispatch_state.latest_per_item(records), key=_place) if r.get("batch") == batch]


def _tree(rows: List[dict]) -> Optional[Path]:
    """The newest member's worktree that is still there: git reads the batch's commits from it and pushes from it."""
    for rec in reversed(rows):
        if rec.get("worktree") and Path(rec["worktree"]).is_dir():
            return Path(rec["worktree"])
    return None


def _replay(tree: Path, onto: str, base: str, head: str, run: Callable) -> Tuple[str, Dict[str, str], str]:
    """(the head base..head gives replayed onto `onto`, each old commit's new one, the refusal): each commit merged onto the one
    before with its own parent as the merge base and recommitted with its author and message; refused at a merge commit or a
    conflict."""
    code, text = _git(tree, run, "rev-list", "--reverse", "--parents", f"{base}..{head}")
    rows = [line.split() for line in text.splitlines()]
    if code != 0 or any(len(row) != 2 for row in rows):
        return onto, {}, f"its commits past {base[:7]} cannot be read as a line of single-parent commits"
    at, moved = onto, {}
    for commit, parent in rows:
        code, out = _git(tree, run, "merge-tree", "--write-tree", f"--merge-base={parent}", at, commit)
        code_meta, meta = _git(tree, run, "show", "-s", "--date=raw", "--format=%an%x00%ae%x00%ad%x00%B", commit)
        parts = meta.split("\0", 3)
        if code != 0 or not out or code_meta != 0 or len(parts) != 4:
            return onto, {}, f"its commit {commit[:7]} does not apply once the member is out"
        name, email, date, message = parts
        env = {**os.environ, "GIT_AUTHOR_NAME": name, "GIT_AUTHOR_EMAIL": email, "GIT_AUTHOR_DATE": date}
        code, at = _git(tree, run, "commit-tree", out.split()[0], "-p", at, "-F", "-", input=message + "\n", env=env)
        if code != 0 or not at:
            return onto, {}, f"its commit {commit[:7]} could not be recommitted"
        moved[commit] = at
    return at, moved, ""


def _push(cfg: Config, tree: Path, target: str, old: str, new: str, run: Callable) -> str:
    """The batch branch replaced under a lease on the head it had; the failure, or an empty string."""
    try:
        hooks = dispatch_push_guard.own_hooks(cfg.repo, run)
    except dispatch_push_guard.GuardError as exc:
        return str(exc)
    try:
        out = run(["git", "-C", str(tree), "-c", f"core.hooksPath={hooks.as_posix()}", "push",
                   f"--force-with-lease=refs/heads/{target}:{old}", "origin", f"{new}:refs/heads/{target}"],
                  capture_output=True, text=True, encoding="utf-8", check=False, timeout=dispatch_job.PUSH_S)
    except (OSError, subprocess.TimeoutExpired) as exc:
        return "" if dispatch_readback.holds(tree, target, new, run) else f"git push did not finish ({type(exc).__name__})"
    if out.returncode == 0 or dispatch_readback.holds(tree, target, new, run):
        return ""
    return " ".join((out.stderr or "git push failed").split())[:NOTE_CHARS]


def _without(cfg: Config, batch: str, gone: dict, rows: List[dict], say: Say, run: Callable) -> bool:
    """The batch branch rebuilt without the dropped member: the commits after the member's head replayed onto the head of the
    member before it (the trunk's merge base for the first), the branch replaced under a lease, the later members' heads moved
    to their new commits. False, nothing changed and the member still marked, when it cannot be done now."""
    item, target = gone["item"], dispatch_batch.branch(batch)
    left = [r for r in rows if r is not gone and r.get("batch") == batch and not r.get(dispatch_batch.LANDED)]
    if not left:
        gone.update(batch=None, left_batch=batch, **{dispatch_batch.LANDED: None})
        dispatch_state.write(cfg.state_dir, gone)
        say(f"{item} left batch {batch} as landed: no member is left in it")
        return True

    def refuse(why: str) -> bool:
        say(f"batch {batch} is not rebuilt without {item}: {why}")
        return False

    tree = _tree(rows)
    if tree is None:
        return refuse("no member's worktree is left to read it from")
    reason = stop_writes.reason(project=cfg.project, repo=cfg.github)
    if reason:
        return refuse(reason)
    if _git(tree, run, "fetch", "--quiet", "origin", target, cfg.trunk)[0] != 0:
        return refuse("origin could not be fetched")
    _, tip = _git(tree, run, "rev-parse", "--verify", "--quiet", f"origin/{target}^{{commit}}")
    before = [r for r in left if _place(r) < _place(gone) and r["state"] == dispatch_batch.DONE and r.get("head")]
    if before:
        onto = before[-1]["head"]
    else:
        _, onto = _git(tree, run, "merge-base", f"origin/{cfg.trunk}", gone.get("head") or "")
    head = gone.get("head") or ""
    ancestors = [(onto, head), (head, tip)]
    if not (tip and head and onto) or any(_git(tree, run, "merge-base", "--is-ancestor", a, b)[0] != 0 for a, b in ancestors):
        return refuse(f"{target} does not hold the member's commits on a line from {onto[:7] or 'the trunk'}")
    if _git(tree, run, "rev-list", "--merges", f"{head}..{tip}")[1]:
        return refuse(f"{target} has a merge commit after the member's commits: rebuild it by hand")
    new, moved, why = _replay(tree, onto, head, tip, run)
    if why:
        return refuse(why)
    failed = _push(cfg, tree, target, tip, new, run)
    if failed:
        return refuse(f"{target} was not replaced: {failed}")
    for rec in rows:
        if rec is not gone and rec.get("batch") == batch and rec.get("head") in moved:
            rec["head"] = moved[rec["head"]]
            dispatch_state.write(cfg.state_dir, rec)
    gone.update(batch=None, left_batch=batch, **{dispatch_batch.LANDED: None})
    dispatch_state.write(cfg.state_dir, gone)
    say(f"batch {batch} rebuilt without {item}: {len(moved)} later commits replayed onto {onto[:7]}, {target} {tip[:7]} -> {new[:7]}")
    return True


def _cherry(tree: Path, cfg: Config, rec: dict, since: str, run: Callable) -> Tuple[int, int]:
    """(commits of the member the trunk holds a patch of, commits it does not): the member's commits are those after `since`
    (the member before it, else the trunk's merge base) up to its head, read by `git cherry`."""
    head = rec["head"]
    if since and _git(tree, run, "merge-base", "--is-ancestor", since, head)[0] != 0:
        return 0, 0
    code, out = _git(tree, run, "cherry", f"origin/{cfg.trunk}", head, *([since] if since else []))
    marks = [row[:1] for row in out.splitlines() if row.strip()]
    return (marks.count("-"), marks.count("+")) if code == 0 else (0, 0)


def detect(cfg: Config, records: List[dict], say: Say, run: Callable = subprocess.run) -> None:
    """Each batch with no job at work: a batched member whose every commit has its patch on the trunk (`git cherry`) is dropped
    as landed, as `dispatch drop` would, and left for the rebuild. A member only some of whose commits match is reported and
    stays."""
    for batch in sorted({r["batch"] for r in dispatch_state.latest_per_item(records) if r.get("batch")}):
        rows = _members(records, batch)
        tree = _tree(rows)
        chain = [r for r in rows if r.get("head") and r["state"] in (dispatch_batch.DONE, *PR_STATES) and not r.get(dispatch_batch.LANDED)]
        if tree is None or any(r["state"] == "running" for r in rows) or not any(r["state"] == "batched" for r in chain):
            continue
        if _git(tree, run, "fetch", "--quiet", "origin", cfg.trunk)[0] != 0:
            continue
        for i, rec in enumerate(chain):
            if rec["state"] != "batched":
                continue
            since = chain[i - 1]["head"] if i else ""
            same, other = _cherry(tree, cfg, rec, since, run)
            if same and not other:
                now = dispatch_state.stamp()
                rec.update(state="dropped", dropped_why=f"every commit patch-matches {cfg.trunk}: it landed by another road",
                           dropped=now, ended=rec.get("ended") or now)
                mark(rec)
                dispatch_state.write(cfg.state_dir, rec)
                say(f"{rec['item']} dropped from batch {batch}: all {same} commits patch-match {cfg.trunk}, the branch is rebuilt without them")
            elif same:
                say(f"{rec['item']} in batch {batch}: {same} of {same + other} commits patch-match {cfg.trunk}, not dropped: "
                    f"drop it by hand if it landed (dispatch drop {rec['item']} --why <text>)")


def rebuild(cfg: Config, records: List[dict], say: Say, run: Callable = subprocess.run) -> None:
    """Each batch with a member dropped as landed, no job of it at work: its branch rebuilt without that member's commits, one
    member after the other, the oldest first; the rest of the batch goes on with the same pull request. A batched member whose
    commits all patch-match the trunk is dropped as landed first."""
    detect(cfg, records, say, run)
    for batch, gone in pending(records).items():
        rows = _members(records, batch)
        if any(r["state"] == "running" for r in rows):
            continue
        for rec in gone:
            if not _without(cfg, batch, rec, rows, say, run):
                break


def _touched(tree: Path, run: Callable, since: str, head: str) -> set:
    return set(_git(tree, run, "diff", "--name-only", since, head)[1].splitlines())


def _conflict(cfg: Config, tree: Path, batch: str, rows: List[dict], run: Callable) -> Optional[dict]:
    """The files the batch branch conflicts with the trunk in, each with the members whose commits changed it; {} when it
    merges clean; None when git could not say."""
    target = dispatch_batch.branch(batch)
    if _git(tree, run, "fetch", "--quiet", "origin", target, cfg.trunk)[0] != 0:
        return None
    code, out = _git(tree, run, "merge-tree", "--write-tree", "--name-only", "--no-messages", f"origin/{cfg.trunk}", f"origin/{target}")
    if code == 0:
        return {}
    if code != 1:
        return None
    files = [line for line in out.splitlines()[1:] if line.strip()]
    _, tip = _git(tree, run, "rev-parse", f"origin/{target}")
    chain = [r for r in rows if r["state"] in (dispatch_batch.DONE, *PR_STATES) and r.get("head")]
    _, since = _git(tree, run, "merge-base", f"origin/{cfg.trunk}", chain[0]["head"]) if chain else (1, "")
    by_file: Dict[str, List[str]] = {path: [] for path in files}
    for i, rec in enumerate(chain):
        end = tip if i == len(chain) - 1 and tip else rec["head"]
        for path in _touched(tree, run, since, end) & set(files) if since else ():
            by_file[path].append(rec["item"])
        since = rec["head"]
    return by_file


def conflicts(cfg: Config, records: List[dict], run: Callable = subprocess.run) -> None:
    """For each batch whose pull request is open: the files it conflicts with the trunk in, kept in the lead's record
    (`conflict`) for status, and taken out when it merges clean."""
    for rec in dispatch_state.latest_per_item(records):
        batch = rec.get("batch")
        if not batch or rec["state"] not in PR_STATES or rec["branch"] != dispatch_batch.branch(batch):
            continue
        rows = _members(records, batch)
        tree = _tree(rows)
        found = _conflict(cfg, tree, batch, rows, run) if tree else None
        if found is None:
            continue
        new = {"files": found, "trunk": cfg.trunk} if found else None
        if new != rec.get("conflict"):
            rec["conflict"] = new
            dispatch_state.write(cfg.state_dir, rec)


def lines(records: List[dict]) -> List[str]:
    """Status: a batch whose pull request conflicts with the trunk, with the files and the members that changed them, and a
    batch with a member dropped as landed that the next fill takes out."""
    out = []
    for rec in dispatch_state.latest_per_item(records):
        found = rec.get("conflict")
        if found and rec["state"] in PR_STATES and rec.get("batch") and rec.get("pr"):
            files = [f"{path} ({', '.join(who) or 'the trunk side only'})" for path, who in found["files"].items()]
            more = f"; +{len(files) - SHOWN_FILES} more" if len(files) > SHOWN_FILES else ""
            out.append(f"batch {rec['batch']} #{rec['pr']} conflicts with {found['trunk']} in {len(files)} file{'' if len(files) == 1 else 's'}: "
                       + "; ".join(files[:SHOWN_FILES]) + more)
    for batch, gone in pending(records).items():
        out.append(f"batch {batch}: {', '.join(r['item'] for r in gone)} landed on the trunk, to leave it and the branch to be rebuilt at the next fill")
    return out
