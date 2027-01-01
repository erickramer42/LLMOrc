"""Which ready changes one integration verify can hold: open pull requests or queued lanes on disjoint areas, read through gh (the user's own login, reads only) and local git; it writes no ref, a missing head fetched by its pull ref."""

import json
import os
import re
import subprocess
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable, Dict, Iterable, List, Optional, Tuple

from agent_tools import lane_status, owner, precheck, prs, review, test_lock
from tasks import dispatch_config, dispatch_state, github_host, pr_hand_check
from tasks.board import Board, records_dir
from tasks.pr_followups import area
from tasks.pr_github import USER_DROPS

MIN, MAX = 2, 4
LIST_FIELDS = "number,headRefOid,headRefName,baseRefName,isDraft,latestReviews"
MAX_PULLS = 100


class BatchError(Exception):
    """gh, git or the project cannot answer; the message names the fix."""


@dataclass
class Member:
    name: str
    kind: str
    head: str
    branch: str
    files: Tuple[str, ...]
    areas: frozenset
    top: str = ""
    pr: Optional[int] = None
    lane: str = ""


@dataclass
class Pick:
    chosen: List[Member] = field(default_factory=list)
    left: List[Tuple[str, str]] = field(default_factory=list)


def areas_of(files: Iterable[str], tag: str = "") -> frozenset:
    """The dispatcher's area tag when the change has one, else each changed file's top folder as a tag word."""
    return frozenset([tag]) if tag else frozenset(area(f) for f in files)


def pick(candidates: List[Tuple[Member, str]], wanted: Optional[List[str]] = None, limit: int = MAX) -> Pick:
    """The members in order whose areas and files no earlier member holds, up to `limit`; every other candidate with
    why it is left out. `wanted` names the only candidates taken, in its order."""
    out = Pick()
    by_name = {m.name: (m, why) for m, why in candidates}
    order = [by_name[n] for n in wanted if n in by_name] if wanted else candidates
    out.left += [(n, "not an open pull request or a lane the project lists") for n in wanted or [] if n not in by_name]
    for member, why in order:
        if why:
            out.left.append((member.name, why))
            continue
        clash = next((m for m in out.chosen if m.areas & member.areas or set(m.files) & set(member.files)), None)
        if clash is not None:
            shared = sorted(clash.areas & member.areas) or sorted(set(clash.files) & set(member.files))[:1]
            out.left.append((member.name, f"shares {', '.join(shared)} with {clash.name}"))
        elif len(out.chosen) >= limit:
            out.left.append((member.name, f"the batch holds {limit} already"))
        else:
            out.chosen.append(member)
    return out


def pr_candidate(row: dict, green: Callable[[str], str], approved: Callable[[int, str, list], str], tag: str,
                 tops: Dict[str, str], trunk: str, files: Optional[Tuple[str, ...]]) -> Tuple[Member, str]:
    """One open pull request as a member, its files those its head changes against the trunk (what the merge takes),
    with why it cannot be batched ("" when it can): a draft, a base other than the trunk, a head not readable here,
    a head whose CI is not green, or why `approved` says it is not ready at that head."""
    number, head = int(row["number"]), row["headRefOid"]
    member = Member(f"#{number}", "pr", head, row.get("headRefName") or "", files or (), areas_of(files or (), tag),
                    tops.get(head, ""), pr=number)
    if row.get("isDraft"):
        return member, "a draft"
    if row.get("baseRefName") != trunk:
        return member, f"based on {row.get('baseRefName') or 'no branch'}, not the trunk {trunk}"
    if files is None:
        return member, f"cannot read {head[:12]} here to diff it against the trunk"
    red = green(head)
    if red:
        return member, red
    return member, approved(number, head, row.get("latestReviews") or [])


def verify_paths(commands: Iterable[List[str]]) -> Tuple[str, ...]:
    """The repository folders (a root file itself) of each relative script path the verify commands name: a member
    that changes one changes what verifies it."""
    found = set()
    for word in (w for argv in commands for w in argv):
        if "{" in word or "$" in word or Path(word).is_absolute() or not re.search(r"[\w-]\.(sh|py|ps1|cmd|bat)$|/", word):
            continue
        folder = word.replace("\\", "/").lstrip("./").rpartition("/")[0]
        found.add(f"{folder}/" if folder else word)
    return tuple(sorted(found))


def guard(candidates: List[Tuple[Member, str]], paths: Tuple[str, ...]) -> List[Tuple[Member, str]]:
    """Each candidate left as it is, or with why when it changes a file under a path the verify runs."""
    out = []
    for member, why in candidates:
        hit = next((f for f in member.files if any(f == p or (p.endswith("/") and f.startswith(p)) for p in paths)), "")
        out.append((member, why or (f"changes {hit}, under what the verify runs" if hit else "")))
    return out


def lane_candidate(lane: str, path: str, head: str, branch: str, queued: set, dirty: bool, unpushed: bool,
                   files: Tuple[str, ...]) -> Tuple[Member, str]:
    """One lane's worktree as a member, with why it cannot be batched: not waiting in a verify or build queue,
    uncommitted changes, nothing unpushed, or no change on the trunk."""
    member = Member(lane, "lane", head, branch, files, areas_of(files), path, lane=lane)
    if lane_status.native(path) not in queued:
        return member, "not waiting in the verify or build queue"
    if dirty:
        return member, "uncommitted changes in its worktree"
    if not unpushed:
        return member, "no committed work that is not pushed"
    if not files:
        return member, "no change against the trunk"
    return member, ""


def user_run(argv, **kw):
    """subprocess.run with the review account's tokens dropped, so gh reads as the user's own login."""
    return subprocess.run(argv, env={k: v for k, v in os.environ.items() if k not in USER_DROPS}, **kw)


def _git(repo, args: List[str]) -> Tuple[int, str]:
    return precheck.run_process(["git", "--no-optional-locks", "-C", str(repo), *args], str(repo))


def heads(root) -> Dict[str, str]:
    """Each local worktree's HEAD sha to its path (the first one when several hold it)."""
    found: Dict[str, str] = {}
    for tree in owner.parse_trees(owner.git_read(root, ("worktree", "list", "--porcelain"))):
        found.setdefault(tree.head, tree.path)
    return found


def _ci(gh: prs.Gh, cancels) -> Callable[[str], str]:
    def red(head: str) -> str:
        checks = gh.checks(head, cancels)
        return "" if checks.green else (f"CI at {head[:12]} is not green: {len(checks.failed)} failed, "
                                        f"{len(checks.pending)} pending, {len(checks.passed)} passed")
    return red


def readiness(latest: list, posted: list, checked: bool, blockers: list, head: str) -> str:
    """Why a pull request is not ready at its head, "" when it is: any changes requested on GitHub, the review
    account's last review there asking for changes, or a hand check's open blocker there, else neither the review
    account's approval nor a hand check at that head."""
    if any(r.get("state") == "CHANGES_REQUESTED" for r in latest):
        return "changes requested on GitHub"
    last = [r for r in posted if r.get("head") == head][-1:]
    if last and last[0]["review"]["event"] == "REQUEST_CHANGES":
        return f"the review account asks for changes at {head[:12]}"
    if blockers:
        return f"a hand check at {head[:12]} holds {len(blockers)} open blocker(s)"
    if (last and last[0]["review"]["event"] == "APPROVE") or checked:
        return ""
    return f"not approved by the review account or hand-checked at {head[:12]}"


def _approval(github: str, board: Board, folder: Path) -> Callable[[int, str, list], str]:
    def approved(number: int, head: str, latest: list) -> str:
        return readiness(latest, review.posted(github, number, folder),
                         pr_hand_check.read(board, github, number, head) is not None,
                         pr_hand_check.open_blockers(board, github, number, head), head)
    return approved


def _tags(name: str) -> Dict[int, str]:
    try:
        recs = dispatch_state.read_all(dispatch_config.load(name).state_dir)
    except (dispatch_config.DispatchError, OSError, ValueError, KeyError):
        return {}
    return {int(r["pr"]): r.get("area") or "" for r in dispatch_state.latest_per_pr(recs)}


def fetch_head(root, number: int, head: str) -> bool:
    """Whether the head is readable here, fetched first from origin by its pull ref, writing no ref or FETCH_HEAD,
    when it is not."""
    if _git(root, ["cat-file", "-e", f"{head}^{{commit}}"])[0] == 0:
        return True
    _git(root, ["fetch", "--no-tags", "--no-write-fetch-head", "origin", f"refs/pull/{number}/head"])
    return _git(root, ["cat-file", "-e", f"{head}^{{commit}}"])[0] == 0


def _paths(out: str) -> Tuple[str, ...]:
    """The paths of `git diff --name-only -z`: NUL-separated and never quoted, so a non-ASCII name reads whole."""
    return tuple(sorted(p for p in out.split("\0") if p.strip()))


def trunk_files(root, trunk_ref: str, number: int, head: str) -> Optional[Tuple[str, ...]]:
    """The files the head changes against its merge base with the trunk, read locally; None when the head cannot be
    read here."""
    if not fetch_head(root, number, head):
        return None
    code, out = _git(root, ["diff", "--name-only", "--no-renames", "-z", f"{trunk_ref}...{head}"])
    return _paths(out) if code == 0 else None


def read_prs(proj, trunk_ref: str, run=user_run) -> List[Tuple[Member, str]]:
    """The project's open pull requests as candidates, lowest number first."""
    if not proj.github:
        raise BatchError(f"project {proj.name} names no github repository in projects.json")
    out = run(["gh", "pr", "list", "--repo", proj.github, "--state", "open", "--limit", str(MAX_PULLS),
               "--json", LIST_FIELDS], capture_output=True, check=False, **github_host.gh_kwargs(proj.github_host))
    if out.returncode != 0:
        raise BatchError(f"gh pr list failed: {(out.stderr or b'').decode('utf-8', 'replace').strip()[:300]}")
    rows = sorted(json.loads(out.stdout.decode("utf-8") or "[]"), key=lambda r: r["number"])
    records = records_dir()
    board = Board(records / "tasks")
    green = _ci(prs.Gh(proj.github, run, proj.github_host), proj.unrun_cancels)
    approved = _approval(proj.github, board, records / "pr_reviews")
    tags, tops = _tags(proj.name), heads(proj.root)
    trunk = trunk_ref.removeprefix("origin/")
    return [pr_candidate(r, green, approved, tags.get(int(r["number"]), ""), tops, trunk,
                         trunk_files(proj.root, trunk_ref, int(r["number"]), r["headRefOid"])
                         if r.get("baseRefName") == trunk else ()) for r in rows]


def queued_trees(verify_dir: Optional[Path], now: Optional[float] = None) -> set:
    """The trees a live ticket names in any verify or build queue folder of the state folder."""
    now = time.time() if now is None else now
    me = test_lock.Who(0, 0, "")
    found = set()
    try:
        folders = [p for p in verify_dir.iterdir() if p.is_dir() and p.name.endswith(".queue")]
    except (OSError, AttributeError):
        return found
    for folder in folders:
        for ticket in (p for p in folder.iterdir() if p.is_file()):
            text = lane_status.LABEL.sub("", test_lock.file_text(ticket)).strip()
            if text and test_lock.ticket_alive(ticket, me, now):
                found.add(lane_status.native(text))
    return found


def changed(path: str, trunk: str, head: str) -> Tuple[str, ...]:
    code, base = _git(path, ["merge-base", trunk, head])
    code2, out = _git(path, ["diff", "--name-only", "--no-renames", "-z", base.strip(), head]) if code == 0 else (1, "")
    return _paths(out) if code2 == 0 else ()


def read_lanes(proj, trunk: str) -> List[Tuple[Member, str]]:
    """The project's lanes with a worktree, in board order, as candidates."""
    queued = queued_trees(lane_status.verify_dir(proj))
    out = []
    for key, _ in lane_status.table(proj)[1]:
        status = lane_status.find(proj, key)
        tree = status.tree
        if tree is None or lane_status.native(tree.path) == lane_status.native(str(proj.root)):
            continue
        code, dirty = _git(tree.path, ["status", "--porcelain", "--untracked-files=normal"])
        unpushed = not status.upstream or bool(status.ahead)
        out.append(lane_candidate(key, tree.path, tree.head, tree.branch or "", queued, code != 0 or bool(dirty.strip()),
                                  unpushed, changed(tree.path, trunk, tree.head)))
    return out
