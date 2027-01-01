"""The runner's precheck mode for a job's push, written into its guard folder (ADR-0192)."""

import json
import subprocess
import sys
from datetime import datetime
from pathlib import Path
from typing import List, Optional

from agent_tools import lane_config, precheck_quick
from tasks import dispatch_end, dispatch_state
from tasks.dispatch_config import Config
from tasks.dispatch_hub import Hub, HubError, Pull
from tasks.projects import _glob


def with_mode(cfg: Config, proj, rec: dict, hub: Hub, files, tree: Optional[Path] = None):
    """The job's files, after the mode file is written into their push guard folder and its line said on stderr; `tree` is
    the job's worktree as it starts, whose HEAD a first push's own diff is read from."""
    said = write(cfg, proj, rec, hub, getattr(files, "hooks", None), tree)
    if said:
        print(f"dispatch: {said}", file=sys.stderr)
    return files


def write(cfg: Config, proj, rec: dict, hub: Hub, folder: Optional[Path], tree: Optional[Path] = None) -> str:
    """The mode file written for a quick fix round or first push; one line naming the mode the job's push gets and why,
    empty when the project sets neither fix_rounds nor first_pushes quick, so nothing is read or written then."""
    if not isinstance(getattr(proj, "profile", None), Path):
        return ""
    try:
        section = lane_config.precheck(proj)
    except lane_config.LaneConfigError:
        return ""
    if not precheck_quick.on(section):
        return ""
    push = precheck_quick.FIX if rec.get("kind") == "fix" else precheck_quick.FIRST
    if not precheck_quick.quick_for(section, push):
        return "precheck: full, " + ("a job's first push" if push == precheck_quick.FIRST else "fix_rounds is full")
    why = _job_full(cfg, rec, folder, push) or (_batch_full(cfg, rec, tree, push) if rec.get("batch") else "")
    if why:
        return f"precheck: full, {why}"
    if push == precheck_quick.FIRST:
        return _first(cfg, rec, hub, folder, tree)
    try:
        pull = hub.view(int(rec["pr"]))
    except (HubError, ValueError, TypeError) as exc:
        return f"precheck: full, #{rec['pr']} cannot be read ({exc})"
    why = _pull_full(cfg, rec, pull)
    if why:
        return f"precheck: full, {why}"
    said = _save(cfg, rec, folder, precheck_quick.FIX, pull["number"], pull["branch"], pull["head"])
    return said or f"precheck: quick for #{pull['number']}'s fix round since {pull['head'][:12]}"


def _first(cfg: Config, rec: dict, hub: Hub, folder: Path, tree: Optional[Path]) -> str:
    """A first push's mode: quick only when the branch has no open pull request (gh read) and the worktree's HEAD is the
    remote base it started from, so the push's own diff from that HEAD is the whole pull request's."""
    try:
        open_now = hub.for_branch(rec["branch"])
    except HubError as exc:
        return f"precheck: full, {rec['branch']}'s pull requests cannot be read ({exc})"
    if open_now:
        return f"precheck: full, {rec['branch']} already has #{open_now[0]} open, so this is not a first push"
    base = f"origin/{rec.get('base') or cfg.trunk}"
    head, start = _rev(tree, "HEAD"), _rev(tree, base)
    if not head or not precheck_quick.SHA.fullmatch(head):
        return "precheck: full, the worktree's HEAD cannot be read"
    if head != start:
        return f"precheck: full, the worktree does not start at {base}, so the pull request's diff cannot be read from it"
    return _save(cfg, rec, folder, precheck_quick.FIRST, None, rec["branch"], head) or (
        f"precheck: quick for {rec['branch']}'s first push since {head[:12]}")


def _rev(tree: Optional[Path], ref: str) -> str:
    if not isinstance(tree, Path) or not tree.is_dir():
        return ""
    try:
        out = subprocess.run(["git", "--no-optional-locks", "-C", str(tree), "rev-parse", "--verify", "--quiet",
                              f"{ref}^{{commit}}"], capture_output=True, text=True, timeout=60)
    except (OSError, subprocess.TimeoutExpired):
        return ""
    return out.stdout.strip() if out.returncode == 0 else ""


def _save(cfg: Config, rec: dict, folder: Path, push: str, pr: Optional[int], branch: str, since: str) -> str:
    """The mode file written; empty, or the full line when it cannot be."""
    body = {"mode": "quick", "push": push, "pr": pr, "branch": branch, "since": since,
            "safety_globs": list(cfg.safety_globs), "item": rec.get("item"), "round": rec.get("round"),
            "set": datetime.now().astimezone().isoformat(timespec="seconds")}
    try:
        (folder / precheck_quick.FILE).write_text(json.dumps(body, indent=2) + "\n", encoding="utf-8")
    except OSError as exc:
        return f"precheck: full, the mode file cannot be written ({exc})"
    return ""


def _job_full(cfg: Config, rec: dict, folder: Optional[Path], push: str) -> str:
    if push == precheck_quick.FIX and not rec.get("pr"):
        return "a fix round with no pull request"
    if push == precheck_quick.FIRST and rec.get("kind") != "task":
        return "not a task job's first push"
    if push == precheck_quick.FIRST and (rec.get("retry") or rec.get("answer") or rec.get("pr")):
        return "a resumed or retried job, whose branch may hold earlier work"
    if rec.get("report"):
        return "not a fix round's push" if push == precheck_quick.FIX else "a report job"
    if rec.get("safety"):
        return "a safety task"
    if not isinstance(folder, Path) or not folder.is_dir():
        return "the job has no push guard folder"
    if not cfg.safety_label and not cfg.safety_globs:
        return "the project names no safety label or paths, so the safety rule cannot be read"
    return ""


def _batch_full(cfg: Config, rec: dict, tree: Optional[Path], push: str) -> str:
    """Why a batch job's push is full, empty when it may be quick: an item of the batch is a safety one, or an item it names
    has no record, or the records cannot be read; for a first push also a file on a safety path, or a diff that cannot be
    read, in the batch's commits before the job (the trunk's merge base to the job's start). The push's own diff is the
    hook's to read, and a fix round's whole pull request _pull_full's."""
    batch = rec["batch"]
    try:
        records = dispatch_state.latest_per_item(dispatch_state.read_all(cfg.state_dir))
    except (AttributeError, OSError, TypeError, KeyError) as exc:
        return f"batch {batch}'s records cannot be read ({exc})"
    members = {r["item"]: r for r in records if r.get("batch") == batch}
    members[rec.get("item")] = rec
    gone = [item for item in rec.get("batch_with") or [] if item not in members]
    if gone:
        return f"batch {batch}'s item {gone[0]} has no record to read"
    held = next((item for item, r in members.items() if r.get("safety")), None)
    if held:
        return f"batch {batch} holds the safety item {held}"
    if push == precheck_quick.FIX:
        return ""
    files = _changed(tree, f"origin/{cfg.trunk}...HEAD")
    if files is None:
        return f"batch {batch}'s diff from origin/{cfg.trunk} cannot be read"
    patterns = [_glob(g) for g in cfg.safety_globs]
    hit = next((f for f in files if any(p.fullmatch(f) for p in patterns)), "")
    return f"batch {batch}'s earlier items change {hit}, on a safety path" if hit else ""


def _changed(tree: Optional[Path], spec: str) -> Optional[List[str]]:
    """The files the range changes in the worktree, renames as a delete and an add; None when it cannot be read."""
    if not isinstance(tree, Path) or not tree.is_dir():
        return None
    try:
        out = subprocess.run(["git", "--no-optional-locks", "-C", str(tree), "-c", "core.quotePath=false", "diff",
                              "--name-only", "--no-renames", spec], capture_output=True, text=True, timeout=60)
    except (OSError, subprocess.TimeoutExpired):
        return None
    return out.stdout.splitlines() if out.returncode == 0 else None


def _pull_full(cfg: Config, rec: dict, pull: Pull) -> str:
    number = pull.get("number")
    if str(pull.get("state") or "").lower() != "open":
        return f"#{number} is {str(pull.get('state') or 'unread').lower()}, not open"
    if not rec.get("branch") or pull.get("branch") != rec.get("branch"):
        return f"#{number}'s head branch is not the job's"
    if not isinstance(pull.get("head"), str) or not precheck_quick.SHA.fullmatch(pull["head"]):
        return f"#{number}'s head cannot be read"
    if dispatch_end.is_safety(cfg, pull):
        return f"#{number} carries the safety label or changes a file on a safety path"
    return ""
