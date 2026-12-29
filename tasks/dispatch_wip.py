"""A job that ends with work in its worktree keeps it as a commit on its job branch, mirrored to the project's backup remote; dispatch_strand pushes it to origin (ADR-0143)."""

import shlex
import stat
import subprocess
from pathlib import Path
from typing import Callable, Optional

from tasks import dispatch_job, dispatch_push_guard, dispatch_unpushed, stop_writes
from tasks.dispatch_config import Config

KINDS = ("cost", "tokens", "wall", "tool", "repeat", "stall")
ENDS = ("stopped", "held", "blocked", "failed", "unfinished", "lost", "question")
MIRROR_KEY = "precheck.mirror"
SUBJECT = "wip({item}): stopped at {kind}"
SHOWN = 300
SCRATCH_GLOB = ".dispatch-*"
HOOKS = "wip-hooks"
LINT_ENV = "LLMORCH_WIP_COMMIT"
SUBJECT_ERE = r"^wip\([A-Za-z0-9._/-]+\): stopped at [a-z]+$"
SUBJECT_HOOK = "\n".join([
    "#!/bin/sh", ": dispatch wip commit hook", "OWN={own}", "BODY=$(grep -v '^#' \"$1\")",
    "if [ \"$(printf '%s\\n' \"$BODY\" | grep -c .)\" = 1 ] && printf '%s\\n' \"$BODY\" | grep -Eq '" + SUBJECT_ERE + "'; then exit 0; fi",
    "[ -x \"$OWN\" ] || exit 0", "exec \"$OWN\" \"$@\"", ""])
LINT_HOOK = "\n".join(["#!/bin/sh", ": dispatch wip commit hook", "OWN={own}", "[ -x \"$OWN\" ] || exit 0",
                       f"export {LINT_ENV}=1", "exec \"$OWN\" \"$@\"", ""])


def _git(tree: Path, run: Callable, *args: str):
    return run(["git", "-C", str(tree), *args], capture_output=True, text=True, encoding="utf-8", check=False)


def _said(out) -> str:
    return " ".join(((out.stderr or "") + " " + (out.stdout or "")).split())[:SHOWN] or f"git exited {out.returncode}"


def commit_hooks(tree: Path, run: Callable) -> Optional[Path]:
    """The hooks folder of the runner's own WIP commit, written beside the tree's hooks folder: each hook the tree has is
    forwarded to it, except that commit-msg passes the one-line WIP subject without running it and pre-commit runs with
    LINT_ENV set, which the project's comment and lint checks read as a request to skip (its secret and personal-data
    checks do not). Only `git -c core.hooksPath=<it> commit` of the runner reaches it: a job's own git keeps the tree's
    folder, and its deny rules refuse a hooks path. None when git does not name the tree's hooks folder."""
    got = _git(tree, run, "rev-parse", "--path-format=absolute", "--git-path", "hooks")
    said = got.stdout.strip() if got.returncode == 0 and isinstance(got.stdout, str) else ""
    if not said:
        return None
    own = Path(said)
    folder = own.parent / HOOKS
    try:
        folder.mkdir(parents=True, exist_ok=True)
        for old in folder.iterdir():
            if old.is_file():
                old.unlink()
        for name in dispatch_push_guard.HOOK_NAMES:
            if name == "pre-push" or not (own / name).is_file():
                continue
            text = {"commit-msg": SUBJECT_HOOK, "pre-commit": LINT_HOOK}.get(name)
            text = text.replace("{own}", shlex.quote((own / name).as_posix())) if text else dispatch_push_guard.forward_text(name, own)
            (folder / name).write_text(text, encoding="utf-8", newline="\n")
            (folder / name).chmod((folder / name).stat().st_mode | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH)
    except OSError:
        return None
    return folder


def mirror(cfg: Config, tree: Path, branch: str, run: Callable) -> str:
    """The backup remote the work was mirrored to, an empty string when none is configured, or `failed: <why>`."""
    got = _git(tree, run, "config", "--get", MIRROR_KEY)
    remote = (got.stdout or "").strip() if got.returncode == 0 else ""
    if not remote or remote == "origin":
        return ""
    try:
        stop_writes.check("dispatch wip mirror", repo=str(cfg.repo))
    except stop_writes.WritesStopped as exc:
        return f"failed: {exc}"
    sent = _git(tree, run, "push", "--no-verify", "--quiet", remote, f"+HEAD:refs/heads/{branch}")
    return remote if sent.returncode == 0 else f"failed: {_said(sent)}"


def save(cfg: Config, rec: dict, changes: dict, tree: Path, run: Callable = subprocess.run) -> dict:
    """The record's change for an end that leaves a tree with work in the worktree (a budget stop, or a stopped, held, blocked,
    failed, unfinished, lost or question end): its changes committed with hooks on, the branch mirrored to the backup remote,
    the worktree locked. A hook that refuses the commit is recorded in `wip_refused` and the note, and the tree stays as it
    is; a clean tree, or an end that leaves no work behind, changes nothing."""
    stop, state = changes.get("stop"), changes.get("state")
    kind = stop if stop in KINDS else (stop or state) if state in ENDS else None
    if not kind or rec.get("report") or not dispatch_unpushed.changed(tree, run):
        return {}
    # trap: -A leaves an untracked root scratch file out (clear may not have run or removed it); add -u stages a tracked one changed
    added = _git(tree, run, "add", "-A", "--", ".", f":(exclude,glob){SCRATCH_GLOB}")
    if added.returncode == 0:
        added = _git(tree, run, "add", "-u", "--", ".", f":(exclude){dispatch_job.BODY_FILE}")
    hooks = commit_hooks(tree, run) if added.returncode == 0 else None
    via = ["-c", f"core.hooksPath={hooks.as_posix()}"] if hooks else []
    done = added if added.returncode != 0 else _git(tree, run, *via, "commit", "--quiet", "-m", SUBJECT.format(item=rec["item"], kind=kind))
    if done.returncode != 0:
        why = _said(done)
        _git(tree, run, "reset", "--quiet")
        return {"wip_refused": why, "note": f"{changes.get('note') or kind}; the WIP stop commit was refused, the work stays uncommitted: {why}"}
    out = {"wip": (_git(tree, run, "rev-parse", "HEAD").stdout or "").strip(), "wip_kind": kind}
    mirrored = mirror(cfg, tree, rec["branch"], run)
    if mirrored:
        out["wip_mirror"] = mirrored
    dispatch_job.keep_worktree(cfg, tree, run)
    return out
