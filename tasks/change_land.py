"""A person's change-land of a plain git project's approved change at its tested head, from the trunk tip read, under a lease on it (plain-git design item 5, ADR-0233)."""

import subprocess
from datetime import datetime, timezone
from pathlib import Path
from typing import Callable, List, Optional

from tasks import change_record as cr
from tasks import code_host, dispatch_iso, job_guard, local_ci, stop_writes
from tasks.projects import Project, ProjectError, load_project

COMMANDS = ("change-land",)
METHODS = ("ff", "squash", "merge")
SITE = "change-land"
STALE_LEASE = "stale info"


class LandRefused(cr.RecordError):
    """The land was refused before anything moved, or the push was refused; the message says why and what to do."""


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _git(root: Path, run: Callable, *args: str) -> subprocess.CompletedProcess:
    try:
        return run(["git", "-C", str(root), *args], capture_output=True, text=True, encoding="utf-8", check=False,
                   timeout=cr.GIT_S)
    except (OSError, subprocess.TimeoutExpired) as exc:
        return subprocess.CompletedProcess(args, 255, "", str(exc))


def _last(out: subprocess.CompletedProcess) -> str:
    lines = (out.stderr or out.stdout or "").strip().splitlines()
    return lines[-1] if lines else f"exit {out.returncode}"


def check_job() -> None:
    job_guard.refuse("a change land")


def check_kind(proj: Project) -> str:
    """The project's land method; refused for a project that is not plain git or lands by hand-off."""
    if proj.host.kind != "git":
        raise LandRefused(f"{SITE}: project {proj.name} is a {proj.host.kind} project; its changes are pull requests on "
                          "its host")
    if proj.host.land not in METHODS:
        raise LandRefused(f"{SITE}: project {proj.name} lands by {proj.host.land!r}, which this command never lands; "
                          f"a person hands a {code_host.HANDOFF} project's change off with change-handoff")
    return proj.host.land


def check_approved(rec: dict, head: str) -> None:
    if not cr.approved_at(rec, head):
        raise LandRefused(f"change {rec['number']} is {rec['state']}, not approved at {head}: approve it with "
                          "change-approve at its tested head first")


def check_gates(rec: dict, head: str, proj: Project, run: Callable) -> None:
    """change_record.refusal at this moment: approved_at outlives a later red result, a moved branch or a new finding."""
    why = cr.refusal(rec, head, cr.remote_head(proj.root, rec["branch"], run), cr.tree_of(proj.root, head, run))
    if why:
        raise LandRefused(f"change {rec['number']} does not land at {head}: {why}")


def check_fresh(rec: dict, head: str, proj: Project, run_in: Optional[dispatch_iso.RunIn]) -> None:
    """local_ci's staleness test: the passing result ran today's test command and image."""
    try:
        test = local_ci._test(proj)
    except local_ci.LocalCiError as exc:
        raise LandRefused(f"change {rec['number']} does not land: {exc}") from None
    why = local_ci._stale(rec, rec.get("result"), head, test, run_in)
    if why:
        raise LandRefused(f"change {rec['number']} does not land at {head}: {why}")


def is_ancestor(root: Path, run: Callable, old: str, new: str) -> bool:
    out = _git(root, run, "merge-base", "--is-ancestor", old, new)
    if out.returncode not in (0, 1):
        raise LandRefused(f"git cannot tell whether {old} is an ancestor of {new}: {_last(out)}")
    return out.returncode == 0


def read_trunk(rec: dict, proj: Project, run: Callable) -> str:
    """The trunk tip T by one ls-remote, with its commits fetched into the clone; LandRefused when it cannot be read."""
    fetched = _git(proj.root, run, "fetch", "--quiet", "origin", f"refs/heads/{rec['base']}")
    if fetched.returncode != 0:
        raise LandRefused(f"origin's {rec['base']} cannot be fetched: {_last(fetched)}")
    tip = cr.remote_head(proj.root, rec["base"], run)
    if not tip:
        raise LandRefused(f"origin's {rec['base']} could not be read as one commit; nothing was pushed")
    if _git(proj.root, run, "cat-file", "-e", f"{tip}^{{commit}}").returncode != 0:
        raise LandRefused(f"origin's {rec['base']} moved to {tip} while it was fetched; run it again")
    return tip


def check_trunk_in_head(rec: dict, head: str, tip: str, proj: Project, run: Callable) -> None:
    if not is_ancestor(proj.root, run, tip, head):
        raise LandRefused(f"origin's {rec['base']} is at {tip}, which {head} does not contain: merge {rec['base']} into "
                          f"{rec['branch']}, which needs a new passing result and a new approval")


def landing(rec: dict, head: str, tip: str, method: str, proj: Project, run: Callable) -> str:
    """L: the head itself (ff), or a new commit of the head's tree on T (squash) or on T and the head (merge)."""
    if method == "ff":
        return head
    parents = ["-p", tip] + (["-p", head] if method == "merge" else [])
    text = (f"{rec['title']}\n\nChange {rec['number']} of {rec['branch']} at {head}, squashed onto {rec['base']}."
            if method == "squash" else f"Merge {rec['branch']} (change {rec['number']}) into {rec['base']}\n\n{rec['title']}")
    made = _git(proj.root, run, "commit-tree", rec["tree"], *parents, "-m", text)
    sha = (made.stdout or "").strip()
    if made.returncode != 0 or not cr.FULL_SHA.fullmatch(sha):
        raise LandRefused(f"git commit-tree could not make the {method} commit: {_last(made)}")
    return sha


def check_landing(rec: dict, tip: str, sha: str, proj: Project, run: Callable) -> None:
    """L holds the approved head's tree and descends from T, so the push only moves the trunk forward to that tree."""
    tree = cr.tree_of(proj.root, sha, run)
    if tree != rec["tree"]:
        raise LandRefused(f"the commit to land {sha} has tree {tree or 'unreadable'}, not the approved {rec['tree']}; "
                          "nothing was pushed")
    if not is_ancestor(proj.root, run, tip, sha):
        raise LandRefused(f"the commit to land {sha} does not descend from origin's {rec['base']} at {tip}; nothing was pushed")


def lease_args(trunk: str, tip: str, sha: str) -> List[str]:
    """The push's arguments: L to the trunk under a lease naming the trunk's ref and T in full; never a bare lease, a plus
    sign, --force or --mirror, so git refuses it unless the trunk is at T."""
    cr.full_sha(tip, "the lease's trunk tip")
    cr.full_sha(sha, "the commit to land")
    return ["--porcelain", f"--force-with-lease=refs/heads/{trunk}:{tip}", "origin", f"{sha}:refs/heads/{trunk}"]


def push(rec: dict, proj: Project, tip: str, sha: str, run: Callable, stop: Optional[Path]) -> subprocess.CompletedProcess:
    stop_writes.check(f"{SITE} push", project=proj.name, records=stop)
    return _git(proj.root, run, "push", *lease_args(rec["base"], tip, sha))


def check_readback(rec: dict, proj: Project, sha: str, run: Callable, stop: Optional[Path]) -> None:
    """The trunk read back after the push; anything but L turns the project's stop-writes switch on."""
    back = cr.remote_head(proj.root, rec["base"], run)
    if back == sha:
        return
    seen = back or "unreadable"
    text = (f"{SITE}: change {rec['number']} pushed {sha} to {rec['base']}, and the trunk reads back as {seen}; a person "
            "checks the trunk before writes go on")
    stop_writes.set_switch(True, project=proj.name, text=text, records=stop)
    raise LandRefused(f"{text}; stop-writes is on for {proj.name}, and change {rec['number']} is not recorded as landed")


def land(records: Path, proj: Project, run_in: Optional[dispatch_iso.RunIn], number: int, head: str,
         run: Callable = subprocess.run, stop: Optional[Path] = None) -> dict:
    """Lands change `number` of the plain git project at the full commit id head; the landed record, which keeps L and T
    for a trunk watcher. LandRefused (the record as it was) for every refusal and for a push the lease refused."""
    check_job()
    method = check_kind(proj)
    cr.full_sha(head, "--head")
    where = cr.path(records, proj.name, number)
    with cr.locked(records, proj.name):
        stop_writes.check(f"{SITE} push", project=proj.name, records=stop)
        rec = cr._load(where)
        check_approved(rec, head)
        check_gates(rec, head, proj, run)
        check_fresh(rec, head, proj, run_in)
        tip = read_trunk(rec, proj, run)
        check_trunk_in_head(rec, head, tip, proj, run)
        sha = landing(rec, head, tip, method, proj, run)
        check_landing(rec, tip, sha, proj, run)
        pushed = push(rec, proj, tip, sha, run, stop)
        if pushed.returncode != 0:
            if STALE_LEASE in (pushed.stdout or "") + (pushed.stderr or ""):
                raise LandRefused(f"origin's {rec['base']} moved off {tip} before the push, so the lease refused it and "
                                  f"nothing moved; change {number} stays approved: run it again")
            raise LandRefused(f"the push of {sha} to {rec['base']} was refused ({_last(pushed)}); change {number} stays "
                              "approved")
        check_readback(rec, proj, sha, run, stop)
        by = cr._person()
        rec["state"] = cr.LANDED
        rec["landed"] = {"commit": sha, "trunk_was": tip, "method": method, "head": head, "by": by, "at": _now()}
        cr._event(rec, "land", by, commit=sha, trunk_was=tip, method=method)
        cr.check(rec, str(where))
        cr._write(where, rec)
    return rec


def add_parser(sub) -> None:
    p = sub.add_parser("change-land", help="Land a plain git project's approved change at its tested head on the trunk, "
                                           "under a lease on the trunk tip read")
    p.add_argument("--project", required=True)
    p.add_argument("--number", type=int, required=True)
    p.add_argument("--head", required=True, help="the full 40-character commit id")


def command(board, args, run: Callable = subprocess.run) -> int:
    """change-land; 1 with the reason for a refusal."""
    records = board.dir.parent
    try:
        proj = load_project(args.project, board.projects_file)
        got = local_ci.git_project(board.projects_file, args.project)
        rec = land(records, proj, got[1] if got else None, args.number, args.head, run, stop=records)
    except (cr.RecordError, job_guard.JobRefused, local_ci.LocalCiError, ProjectError, ValueError, OSError) as exc:
        print(f"refused: {exc}")
        return 1
    done = rec["landed"]
    print(f"change {rec['number']} landed: {rec['base']} moved from {done['trunk_was']} to {done['commit']} ({done['method']})")
    return 0
