"""A job's work is never left only in its worktree: commits (and, for a lost job, a tree with changes) are pushed to its own dispatch branch on origin when the job ends, and again by a sweep for a job found dead later (ADR-0143)."""

import contextlib
import os
import shlex
import subprocess
import sys
import time
from datetime import datetime
from pathlib import Path
from typing import Callable, Iterator, List, Optional

from agent_tools import precheck_hook
from tasks import (
    client_adapter,
    dispatch_end,
    dispatch_job,
    dispatch_pause,
    dispatch_push_guard,
    dispatch_state,
    dispatch_unfinished,
    dispatch_unpushed,
    dispatch_wip,
    stop_writes,
)
from tasks.dispatch_config import Config
from tasks.dispatch_hub import Hub, HubError

STRAND = ("stopped", "held", "blocked", "failed", "unfinished", "lost", "question")
SHOWN = 300
READ_S = 30.0
SHELL_JOIN = frozenset("|;&<>`$")
PUSH_FLAGS = ("-u", "--set-upstream")


def _git(tree: Path, run: Callable, *args: str):
    return run(["git", "-C", str(tree), *args], capture_output=True, text=True, encoding="utf-8", check=False)


def _said(out) -> str:
    return " ".join(((out.stderr or "") + " " + (out.stdout or "")).split())[:SHOWN] or f"git exited {out.returncode}"


def _out(tree: Path, run: Callable, *args: str) -> str:
    got = _git(tree, run, *args)
    return (got.stdout or "").strip() if got.returncode == 0 else ""


def ahead(cfg: Config, tree: Path, branch: str, run: Callable = subprocess.run) -> Optional[bool]:
    """Whether the worktree's HEAD holds commits origin's copy of the branch lacks (past the trunk when origin has no copy of it);
    None when git cannot say."""
    _git(tree, run, "fetch", "--quiet", "origin", branch)
    if _git(tree, run, "rev-parse", "--verify", "--quiet", f"refs/remotes/origin/{branch}").returncode == 0:
        code = _git(tree, run, "merge-base", "--is-ancestor", "HEAD", f"origin/{branch}").returncode
        return None if code not in (0, 1) else code == 1
    count = _out(tree, run, "rev-list", "--count", f"origin/{cfg.trunk}..HEAD")
    return int(count) > 0 if count.isdigit() else None


def push(cfg: Config, hub: Optional[Hub], rec: dict, tree: Path, run: Callable = subprocess.run) -> dict:
    """The record's change for ending a job with its HEAD kept: the branch mirrored to the backup remote when `precheck.mirror`
    is set (`wip_mirror`), then pushed to origin (see `_origin`)."""
    if not tree.is_dir() or rec.get("report"):
        return {}
    mirrored = dispatch_wip.mirror(cfg, tree, rec["branch"], run)
    return {**({"wip_mirror": mirrored} if mirrored else {}), **_origin(cfg, hub, rec, tree, run)}


def _origin(cfg: Config, hub: Optional[Hub], rec: dict, tree: Path, run: Callable) -> dict:
    """The record's change for pushing the worktree's HEAD to origin's `dispatch/*` branch of the job: `rescued` (the sha) and
    `rescued_at`, or `rescue_failed` with why; nothing when origin already holds the commits. The job's pull request is
    unarmed first (a push to it would merge unreviewed commits) and turned back to a draft when the pushed head is a WIP commit."""
    behind = ahead(cfg, tree, rec["branch"], run)
    if not behind:
        return {} if behind is not None else {"rescue_failed": "git could not tell whether origin holds the commits"}
    pr = rec.get("pr")
    try:
        stop_writes.check("dispatch rescue push", repo=str(cfg.repo))
        if pr and hub:
            dispatch_end.disarm_confirmed(hub, pr)
    except (stop_writes.WritesStopped, dispatch_end.NotUnarmed) as exc:
        return {"rescue_failed": f"not pushed: {exc}"}
    sent = _git(tree, run, "push", "--no-verify", "--quiet", "origin", f"HEAD:refs/heads/{rec['branch']}")
    if sent.returncode != 0:
        return {"rescue_failed": f"push to origin failed: {_said(sent)}"}
    out = {"rescued": _out(tree, run, "rev-parse", "HEAD"), "rescued_at": dispatch_state.stamp()}
    if pr and hub and _out(tree, run, "log", "-1", "--format=%s").startswith(dispatch_unpushed.SUBJECT_PREFIX):
        try:
            hub.draft(pr)
        except (HubError, stop_writes.WritesStopped) as exc:
            out["rescue_draft_failed"] = str(exc)
    return out


def tree_head(tree: Path, run: Callable = subprocess.run) -> Optional[str]:
    """The worktree's HEAD sha, None when git cannot say."""
    return _out(tree, run, "rev-parse", "HEAD") or None


def held_back(rec: dict, tree: Path, run: Callable = subprocess.run) -> bool:
    """Whether the round took an earlier round's commit its pre-push hook refused (`kept_push`, dispatch_job._retire) and
    origin's branch still lacks it, so no rescue's --no-verify may put it on origin past the hook."""
    kept = rec.get("kept_push")
    return bool(kept) and _git(tree, run, "merge-base", "--is-ancestor", kept, f"origin/{rec['branch']}").returncode != 0


def keep_before(rec: dict, records: List[dict]) -> None:
    """A round that could not start, before it had a worktree of its own (dispatch_run._round), keeps the earlier round's
    worktree it would have taken on its record while that folder is there, so `dispatch resume` and a later round find it,
    and with it the newest commit an earlier round of the item left refused by the hook there (`round_push_failed`, or the
    `kept_push` that round took) as its `kept_push`: the sweep reads only an item's latest record, and held_back keeps that
    commit off origin past the hook while origin lacks it."""
    if rec.get("worktree") or not rec.get("prev_worktree") or not Path(rec["prev_worktree"]).is_dir():
        return
    rec["worktree"] = rec["prev_worktree"]
    if rec.get("kept_push"):
        return
    refused = [r for r in records if r["item"] == rec["item"] and r["round"] < rec["round"]
               and r.get("worktree") == rec.get("worktree") and (r.get("round_push_failed") or r.get("kept_push"))]
    last = max(refused, key=lambda r: r["round"], default=None)
    if last:
        rec.update(kept_push=last.get("round_push_failed") or last["kept_push"],
                   kept_push_note=last.get("round_push_note") or last.get("kept_push_note") or "")


def made(rec: dict, head: str) -> bool:
    """Whether the round moved its worktree's HEAD off the head it started at, `start_head`, which the runner records just
    before the client starts (a fix round's pull request head, the earlier round's head for a retry, answer or resume, the
    base for a new task); false when the record holds no start, as when the runner died before the client started or a
    runner older than the field ran the round."""
    start = rec.get("start_head")
    return bool(start) and head != start


def _same_tree(path: str, tree: Path) -> bool:
    """Whether a `git -C` path, read from the worktree as the client's call is, names the worktree."""
    def norm(p: str) -> str:
        return os.path.normcase(os.path.abspath(p))
    return norm(os.path.join(str(tree), path)) == norm(str(tree))


def own_push(command: str, tree: Path, branch: str) -> bool:
    """Whether the shell command is the push of the job's own branch and nothing more: `git [-C <its worktree>] push
    [-u | --set-upstream] origin <ref>`, the ref HEAD, the branch or HEAD:<branch>; false for one joined with another
    command, a redirect or substitution, or naming another remote, ref, tree or git option."""
    try:
        words = shlex.split(command.replace("\\", "/"))
    except ValueError:
        return False
    if not words or any(SHELL_JOIN & set(w) for w in words) or words[0].rsplit("/", 1)[-1].lower() not in ("git", "git.exe"):
        return False
    rest = words[1:]
    while rest[:1] == ["-C"] and len(rest) > 1:
        if not _same_tree(rest[1], tree):
            return False
        rest = rest[2:]
    named = [w for w in rest[1:] if w not in PUSH_FLAGS]
    refs = {"HEAD", branch, f"refs/heads/{branch}", f"HEAD:{branch}", f"HEAD:refs/heads/{branch}"}
    return bool(branch) and rest[:1] == ["push"] and len(named) == 2 and named[0] == "origin" and named[1] in refs


def _at_end(cfg: Config, rec: dict, tree: Path) -> bool:
    """Whether the lost round's stream log shows the round was at its end: its stream closed in a clean result
    (dispatch_job.clean_end) whose final message does not end on a `RESUME:` line (dispatch_pause.left: a round told its
    budget is ending commits, pushes and ends cleanly on one with work left; the lost record cannot show whether it was
    told, so the line alone decides), or its own last tool call (none nested under another call) has no result and is the
    push of the job's own branch (own_push), the brief's last step. False for anything else: a pending edit, test or build
    call after a pass of a first item, a last call with its result, no call, no log on the record or one that cannot be
    read."""
    if not rec.get("log"):
        return False
    log = Path(rec["log"])
    if dispatch_job.clean_end(cfg, log):
        return dispatch_pause.left(cfg, log) is None
    client, last, done = client_adapter.of(cfg), None, set()
    for event in client.events(log):
        if event.get("parent_tool_use_id"):
            continue
        for block in client.blocks(event):
            if block.get("type") == "tool_use":
                last = block
            elif block.get("type") == "tool_result":
                done.add(block.get("tool_use_id"))
    args = last.get("input") if last is not None and isinstance(last.get("input"), dict) else {}
    return (last is not None and last.get("id") not in done and last.get("name") == "Bash"
            and own_push(str(args.get("command") or ""), tree, str(rec.get("branch") or "")))


def _move(src: Path, dst: Path) -> None:
    """`src` moved to `dst`, tried again a short while (dispatch_state.REPLACE_TRIES) while Windows refuses it, as it does
    while a reader holds either file; the last refusal raised."""
    for attempt in range(dispatch_state.REPLACE_TRIES):
        try:
            os.replace(src, dst)
            return
        except OSError:
            if attempt == dispatch_state.REPLACE_TRIES - 1:
                raise
            time.sleep(dispatch_state.REPLACE_WAIT_S)


def _put_back(aside: Path, body: Path, when: str) -> None:
    """The body file moved from the git folder back into the worktree; a move that still fails is said on stderr, the file
    left in the git folder for the next read to put back."""
    try:
        _move(aside, body)
    except OSError as exc:
        print(f"dispatch: {body} not put back from {aside} {when}: {exc}; the next read of the tree puts it back",
              file=sys.stderr)


@contextlib.contextmanager
def _body_aside(tree: Path, run: Callable) -> Iterator[bool]:
    """The runner's untracked body file moved into the worktree's git folder while the block runs, then back, since
    precheck's read of a clean tree counts any untracked file where dispatch_unpushed.changed skips this one; each move
    tried again a short while, and a put-back that still fails said on stderr. A body file an earlier read left in the git
    folder is put back first when the worktree has none, and is replaced by the worktree's when the worktree has one, a
    later round's runner having written it since. False when the body file is there and cannot be moved aside."""
    body = tree / dispatch_unpushed.BODY_FILE
    folder = _out(tree, run, "rev-parse", "--absolute-git-dir")
    aside = Path(folder) / f"aside{dispatch_unpushed.BODY_FILE}" if folder else None
    if aside is not None and aside.is_file() and not body.exists():
        _put_back(aside, body, "where an earlier read left it")
    if not body.is_file() or _out(tree, run, "ls-files", "--", dispatch_unpushed.BODY_FILE):
        yield True
        return
    try:
        if aside is None:
            raise OSError("no git folder to set the body file aside in")
        if aside.exists():
            print(f"dispatch: {aside}, a body file an earlier read left, is replaced by the worktree's newer {body}",
                  file=sys.stderr)
        _move(body, aside)
    except OSError as exc:
        print(f"dispatch: {body} not set aside for the read of a kept pass: {exc}", file=sys.stderr)
        yield False
        return
    try:
        yield True
    finally:
        _put_back(aside, body, "after the read of a kept pass")


def kept_pass(cfg: Config, tree: Path, rec: dict, run: Callable = subprocess.run) -> Optional[str]:
    """The worktree's HEAD when the lost round `rec` made it and precheck checked it: its tree is clean (no change, no WIP
    stop commit at HEAD; the untracked `.dispatch-*` files a dead job left at the root do not count), the round moved HEAD
    off its recorded start (made), its stream log shows it was at its end (_at_end: a pass of a head the round made does
    not show it finished, as a round that checked its first of several items and died has not), those files removed then,
    before the read, but the runner's body file, which is set aside for it, and the repository's own pre-push
    hook is precheck's (precheck_hook.installed) whose `--reuse-only --kept` step, run from the hook's root so the job's
    own tree never decides its own pass, with no remote and `--since` the round's start, finds a pass of this HEAD and
    base under the hook's check set stamped since then, or a sha the project records as passed. None otherwise, also when
    the hook, the log or git cannot be read; origin holding the head never counts, since the sweep's push of it checks
    nothing."""
    if dispatch_unpushed.dirty(tree, run):
        return None
    tip = tree_head(tree, run)
    if not tip or not made(rec, tip) or not _at_end(cfg, rec, tree):
        return None
    dispatch_unpushed.clear(tree, run)
    try:
        since = datetime.fromisoformat(str(rec["started"])).timestamp()
        hook = dispatch_push_guard.own_hooks(cfg.repo, run) / "pre-push"
        found = precheck_hook.installed(hook.read_text(encoding="utf-8", errors="replace"))
    except (KeyError, ValueError, dispatch_push_guard.GuardError, OSError):
        return None
    if found is None:
        return None
    root, project = os.environ.get("LLMORC_DIR") or found[0], found[1]
    argv = [sys.executable, "-m", "agent_tools", "precheck", "--pre-push", "--reuse-only", "--kept", "--since",
            str(int(since)), "--project", project, "--repo", str(tree)]
    try:
        with _body_aside(tree, run) as aside:
            out = aside and run(argv, input=f"HEAD {tip} refs/heads/{rec['branch']} {precheck_hook.ZERO}\n",
                                capture_output=True, text=True, encoding="utf-8", check=False, timeout=READ_S,
                                cwd=root, env={**os.environ, "PYTHONPATH": root})
    except (OSError, subprocess.TimeoutExpired):
        return None
    return tip if out and out.returncode == 0 else None


def sweep(cfg: Config, records: List[dict], hub: Optional[Hub], say: Callable[[str], object], run: Callable = subprocess.run) -> List[dict]:
    """No model: each item's latest record that ended with its process dead (not running, no live record of the item) and a
    worktree whose commits origin lacks is pushed as a job's end pushes; a lost job's tree with changes is committed first.
    Each rescue is recorded on the record and said; a worktree seen at the same head is not read again, and a head whose
    hook-on push at the round's end failed (`round_push_failed`, dispatch_round_push), or that holds a refused commit the
    round took and origin still lacks (held_back), is never pushed past its hook. A task
    stopped, lost or blocked whose branch origin holds at the worktree's head and that has no pull request gets its draft
    first (dispatch_unfinished.open_draft), said too."""
    saved = []
    for rec in dispatch_state.latest_per_item(records):
        tree = Path(rec["worktree"]) if rec.get("worktree") else None
        if rec["state"] not in STRAND or not tree or not tree.is_dir() or rec.get("report") or rec.get("batch"):
            continue
        if any(r["item"] == rec["item"] and dispatch_state.live(r) for r in records):
            continue
        head = _out(tree, run, "rev-parse", "HEAD")
        if not head or rec.get("rescue_seen") == head or rec.get("round_push_failed") == head or held_back(rec, tree, run):
            continue
        changes = dispatch_unfinished.open_draft(cfg, hub, rec, tree, rec.get("note"), run)
        if changes.get("unfinished_pr"):
            say(f"{rec['item']}: draft #{changes['pr']} opened at {head[:7]} (the job was {rec['state']} and did not finish)")
        if rec["state"] == "lost":
            changes.update(dispatch_wip.save(cfg, rec, {"state": "lost", "stop": rec.get("stop")}, tree, run))
        changes.update(push(cfg, hub, rec, tree, run))
        rec.update(changes)
        if not changes.get("rescue_failed"):
            rec.pop("rescue_failed", None)
            rec["rescue_seen"] = _out(tree, run, "rev-parse", "HEAD")
        dispatch_state.write(cfg.state_dir, rec)
        if changes.get("rescued"):
            saved.append(rec)
            say(f"{rec['item']}: rescued {changes['rescued'][:7]} to origin/{rec['branch']} (the job was {rec['state']})")
        elif changes.get("rescue_failed"):
            say(f"{rec['item']}: not rescued: {changes['rescue_failed']}")
    return saved
