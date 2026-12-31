"""A pull request's open review items from the PR review records, checked against the head through the project's git (ADR-0040); gh only for the head."""

import json
import os
import re
import subprocess
from dataclasses import dataclass
from pathlib import Path

from agent_tools import review_cleared, review_decided
from agent_tools.findings import Repo, quote_lines
from agent_tools.logtext import shorten
from agent_tools.runlog import fit
from tasks import github_host, profile_pin
from tasks.board import records_dir
from tasks.projects import ProjectError, load_project, projects_path

HOLDS, QUOTE_GONE, FILE_GONE, DECIDED, CLEARED = "holds", "quote gone", "file gone", "decided", "cleared"
STALE = "stale at head"
UNSETTLED = (HOLDS, STALE)
STALE_FIX = "fix: re-read the pull request at its head, or decide the item with pr-decide"
CLAIM_CHARS = 80
FOLLOW_UP_RULES = 13


class ReviewError(Exception):
    """The records, the project, gh or git could not answer."""


@dataclass
class Item:
    severity: str
    file: str
    quote: str
    claim: str
    head: str
    latest: bool
    state: str = ""
    line: int | None = None
    decision: str = ""
    cited: int | None = None


@dataclass
class Report:
    number: int
    head: str
    pr_state: str
    latest: dict
    items: list[Item]


def _common_dir(where: str) -> str | None:
    try:
        with subprocess.Popen(["git", "-C", where, "rev-parse", "--path-format=absolute", "--git-common-dir"],
                              stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, text=True) as proc:
            out = proc.communicate()[0]
    except OSError:
        return None
    return os.path.normcase(os.path.realpath(out.strip())) if proc.returncode == 0 and out.strip() else None


def _folders(name: str, entry: dict) -> list[str]:
    """The project's root, its worktrees folder and its dispatch worktree_root, each resolved and normcased."""
    try:
        proj = load_project(name)
    except ProjectError:
        return []
    out = [proj.root]
    if proj.worktrees:
        out.append(proj.root / proj.worktrees)
    trees = (entry.get("dispatch") or {}).get("worktree_root") if isinstance(entry.get("dispatch"), dict) else None
    if isinstance(trees, str) and trees.strip():
        out.append(projects_path().parent / Path(trees).expanduser())
    return [os.path.normcase(os.path.realpath(str(f))) for f in out]


def _holds(folder: str, where: str) -> bool:
    return where == folder or where.startswith(folder.rstrip("\\/") + os.sep)


def _by_folder(entries: dict, where: str) -> str | None:
    """The project whose root or worktree folder holds `where`, the deepest folder winning; None on none or a tie."""
    here = os.path.normcase(os.path.realpath(where))
    depth = {n: max((len(f) for f in _folders(n, e) if _holds(f, here)), default=-1)
             for n, e in entries.items() if isinstance(e, dict) and e.get("github") and e.get("root")}
    best = max(depth.values(), default=-1)
    found = [n for n, d in depth.items() if d == best]
    return found[0] if best >= 0 and len(found) == 1 else None


def _from_cwd(entries: dict, where: str = ".") -> str | None:
    """The project whose root or worktree folder holds `where` (the working directory by default), else the one
    whose repository (a worktree of it too) holds it."""
    found = _by_folder(entries, where)
    if found:
        return found
    here = _common_dir(where)
    if here is None:
        return None
    found = [n for n, e in entries.items()
             if isinstance(e, dict) and e.get("github") and e.get("root")
             and _common_dir(str(load_project(n).root)) == here]
    return found[0] if len(found) == 1 else None


def project_of_checkout(where: str):
    """The projects.json project whose repository (a worktree of it too) holds `where`; None when none does."""
    try:
        path = projects_path()
        entries = json.loads(profile_pin.read_path(path).read_text(encoding="utf-8")).get("projects", {}) if path.is_file() else {}
        found = _from_cwd(entries, where)
        return load_project(found) if found else None
    except (ProjectError, OSError, json.JSONDecodeError) as exc:
        raise ReviewError(str(exc)) from None


def checkout_host(where: str) -> str:
    """The github_host of the project whose repository holds `where`; the default host when none does or projects.json cannot
    be read (gh then reads the host from the checkout's own remote, as it always has)."""
    try:
        found = project_of_checkout(where)
    except ReviewError:
        return github_host.DEFAULT_HOST
    return found.github_host if found else github_host.DEFAULT_HOST


def project(name: str | None, github: bool = True):
    """The named project, or the one projects.json names with a github repository; github=False takes a named
    project that has none (a repository with no remote)."""
    try:
        if name:
            proj = load_project(name)
        else:
            path = projects_path()
            if not path.is_file():
                raise ReviewError(f"no {path.name}: copy examples/projects.example.json and name "
                                  "your projects")
            entries = json.loads(profile_pin.read_path(path).read_text(encoding="utf-8")).get("projects", {})
            names = [n for n, e in entries.items() if isinstance(e, dict) and e.get("github")]
            here = _from_cwd(entries)
            names = [here] if here else names
            if len(names) != 1:
                raise ReviewError(f"{path.name} names {len(names)} projects with a github "
                                  "repository: pass --project, or run it in one's root or worktree folder")
            proj = load_project(names[0])
    except (ProjectError, OSError, json.JSONDecodeError) as exc:
        raise ReviewError(str(exc)) from None
    if github and not proj.github:
        raise ReviewError(f"project {proj.name!r} names no github repository")
    return proj


def pull_head(github: str, number: int, run=None, host: str = github_host.DEFAULT_HOST) -> tuple[str, str]:
    """The pull request's head commit and state, read through gh."""
    args = ["gh", "pr", "view", str(number), "--repo", github, "--json", "headRefOid,state"]
    try:
        out = (run or subprocess.run)(args, capture_output=True, check=False, **github_host.gh_kwargs(host))
    except OSError as exc:
        raise ReviewError(f"gh could not run: {exc}") from None
    if out.returncode != 0:
        detail = (out.stderr or b"").decode("utf-8", "replace").strip()
        raise ReviewError(f"gh pr view {number} failed: {detail[:300] or out.returncode}")
    answer = json.loads(out.stdout.decode("utf-8"))
    return answer["headRefOid"], answer["state"].lower()


def repo_at(proj, head: str) -> Repo:
    try:
        return Repo(str(proj.root), head)
    except ValueError as exc:
        raise ReviewError(f"{exc}: fetch the pull request's head into {proj.root}") from None


def posted(github: str, number: int, folder=None) -> list[dict]:
    """The pull request's records with a posted review, oldest posting first."""
    folder = folder or records_dir() / "pr_reviews"
    name = re.compile(rf"{re.escape(github.replace('/', '__'))}_pr{number}_[0-9a-f]{{12}}[.]json")
    paths = sorted(folder.iterdir()) if folder.is_dir() else []
    records = [json.loads(p.read_text(encoding="utf-8")) for p in paths if name.fullmatch(p.name)]
    records = [r for r in records if (r.get("review") or {}).get("event")]
    return sorted(records, key=lambda r: (r["review"]["posted_utc"], r.get("round", 0)))


def _key(item: dict) -> tuple[str, str]:
    return item["file"], item["quote"]


def _refuted(record: dict) -> set[tuple[str, str]]:
    """The items refuted on the record's reviews: by hand or by a re-read, and each blocker a person's hand check at
    the head refuted, which the review keeps as a concern."""
    reviews = [record.get("review") or {}] + list(record.get("earlier") or [])
    return ({_key(row["item"]) for review in reviews for row in review.get("refuted") or [] if row.get("item")}
            | {_key(row) for review in reviews for row in review.get("hand_checks") or []
               if row.get("verdict") == "refuted" and row.get("file") and row.get("quote")})


def _follow_up_rules(record: dict) -> bool:
    """Whether the record's review was posted under review rules r13 or later, where a concern after the first posted
    review is a follow-up (ADR-0092)."""
    rules = str((record.get("review") or {}).get("review_rules") or "")
    return rules[:1] == "r" and rules[1:].isdigit() and int(rules[1:]) >= FOLLOW_UP_RULES


def open_items(records: list[dict]) -> list[Item]:
    """What stands on the latest review, then each earlier standing item no
    later review refuted, no later delta read, handed it, dropped, and, for a
    blocker, no later full read left out; one per file and quote, as it last
    stood, oldest first. From review rules r13 a later read keeps a concern as
    a follow-up, never standing (ADR-0092), so a concern such a full read is
    silent on, or such a read lists again as a follow-up, stays open. A review
    that kept no standing list closes nothing."""
    found: dict[tuple[str, str], Item] = {}
    for record in records:
        later = _follow_up_rules(record)
        standing = {_key(f) for f in record.get("standing") or []}
        standing |= {_key(f) for f in (record.get("review") or {}).get("followups") or []
                     if later and f.get("file") and f.get("quote")}
        handed = {_key(f) for f in record.get("earlier_findings") or []}
        if "standing" in record and record.get("read") != "delta":
            handed = {key for key, item in found.items() if not later or item.severity != "concern"}
        refuted = _refuted(record)
        for key in (handed - standing) | refuted:
            found.pop(key, None)
        for f in (f for f in record.get("standing") or [] if _key(f) not in refuted):
            found.pop(_key(f), None)
            found[_key(f)] = Item(f["severity"], f["file"], f["quote"], f["claim"],
                                  record["head"], False)
    latest = records[-1]["head"] if records else ""
    for item in found.values():
        item.latest = item.head == latest
    return list(found.values())


def _cited(repo: Repo, item: Item, older: dict) -> int | None:
    """The line the item's quote started on at the head it last stood at; None when that head is the repository's commit or
    git cannot read the quote there."""
    if item.head == repo.commit:
        return None
    if item.head not in older:
        try:
            older[item.head] = repo.at(item.head)
        except ValueError:
            older[item.head] = None
    then = older[item.head]
    lines = then.lines(item.file) if then is not None else None
    hits = quote_lines(lines, item.quote) if lines is not None else []
    return hits[0] if hits else None


def check(items: list[Item], repo: Repo) -> None:
    """Marks each item holding at the repository's commit (its quote is in
    its file there, at the first line it starts on), stale at head (it stood
    at an older head and its quote is no longer at the line it was cited at
    there), or gone."""
    older: dict = {}
    for item in items:
        lines = repo.lines(item.file)
        if lines is None:
            item.state = FILE_GONE
            continue
        hits = quote_lines(lines, item.quote)
        item.state, item.line = (HOLDS, hits[0]) if hits else (QUOTE_GONE, None)
        cited = _cited(repo, item, older) if hits else None
        if cited is not None and cited not in hits:
            item.state, item.cited = STALE, cited


def report(github: str, number: int, pr_state: str, repo: Repo, folder=None, root=None,
           pending: dict | None = None) -> Report:
    """The open items checked at the repository's commit; root, a records folder, holds the review, decided and cleared
    records in place of the defaults, and pending, the record of a review about to post, comes last in place of the
    record at its head."""
    records = posted(github, number, folder or (root / "pr_reviews" if root else None))
    if pending is not None:
        records = [r for r in records if r["head"] != pending["head"]] + [pending]
    if not records:
        raise ReviewError(f"no posted review of #{number} in the records")
    items = open_items(records)
    check(items, repo)
    decided = review_decided.load(github, number, root / "pr_decided" if root else None)
    cleared = review_cleared.load(github, number, root / "pr_cleared" if root else None)
    for item in items:
        row = decided.get((item.file, item.quote))
        if row:
            item.state, item.decision = DECIDED, row["id"]
        row = cleared.get((item.file, item.quote))
        if row and item.state == HOLDS and row["head"] == repo.commit:
            item.state = CLEARED
    return Report(number, repo.commit, pr_state, records[-1], items)


def _order(item: Item) -> tuple:
    return item.state != HOLDS, item.state != STALE, item.severity != "blocker", not item.latest


def _stale_note(item: Item) -> str:
    return f" (cited at line {item.cited} of {item.head[:8]})" if item.state == STALE else ""


def describe(rep: Report) -> list[str]:
    latest = rep.latest
    holding = sum(i.state == HOLDS for i in rep.items)
    head = [f"review #{rep.number} at {rep.head[:12]} ({rep.pr_state}): latest "
            f"{latest['review']['event']} at {latest['head'][:12]} "
            f"{latest['review']['posted_utc'][:16]}Z; {len(rep.items)} open, {holding} hold; "
            "reviews posted outside the records are not seen"]
    stale = sum(i.state == STALE for i in rep.items)
    if stale:
        head.append(f"{stale} stale at head: not settled, it still blocks an approve; {STALE_FIX}")
    if "standing" not in latest:
        head.append("the latest review kept no list of what stands: its body has its items")
    body = []
    for item in sorted(rep.items, key=_order):
        where = f"{item.file}:{item.line}" if item.line else item.file
        tag = "" if item.latest else f" [from {item.head[:8]}]"
        state = f"{item.state} {item.decision}" if item.decision else item.state
        body.append(f"- [{rep.items.index(item) + 1}] {item.severity} {state} {where}{_stale_note(item)}{tag}: "
                    + shorten(item.claim, CLAIM_CHARS))
    out, cut = fit(head, body)
    if cut:
        out.append(f"... {cut} more items: --json lists all")
    return out


def describe_holds(rep: Report) -> list[str]:
    """Each holding item, then each stale at head with the fix, with its whole claim, one line each."""
    return [f"- [{rep.items.index(i) + 1}] {i.severity} {'' if i.state == HOLDS else STALE + ' '}{i.file}:{i.line}{_stale_note(i)}: {i.claim}"
            for i in sorted(rep.items, key=_order) if i.state in UNSETTLED] + (
        [STALE_FIX] if any(i.state == STALE for i in rep.items) else []) or ["no open holds"]


def as_json(rep: Report) -> dict:
    latest = rep.latest
    return {"pr": rep.number, "head": rep.head, "state": rep.pr_state,
            "latest": {"event": latest["review"]["event"], "head": latest["head"],
                       "posted_utc": latest["review"]["posted_utc"],
                       "kept_standing": "standing" in latest},
            "items": [{"severity": i.severity, "file": i.file, "line": i.line,
                       "quote": i.quote, "claim": i.claim, "state": i.state,
                       "number": rep.items.index(i) + 1, "decision": i.decision or None,
                       "stood_at": i.head, "latest": i.latest, "cited_line": i.cited}
                      for i in sorted(rep.items, key=_order)]}
