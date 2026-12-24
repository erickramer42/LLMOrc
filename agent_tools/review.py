"""A pull request's open review items from the PR review records, checked against the head through the project's git (ADR-0040); gh only for the head."""

import json
import os
import re
import subprocess
from dataclasses import dataclass

from agent_tools import review_cleared, review_decided
from agent_tools.findings import Repo, quote_lines
from agent_tools.logtext import shorten
from agent_tools.runlog import fit
from tasks.board import records_dir
from tasks.projects import ProjectError, load_project, projects_path

HOLDS, QUOTE_GONE, FILE_GONE, DECIDED, CLEARED = "holds", "quote gone", "file gone", "decided", "cleared"
CLAIM_CHARS = 80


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


def _from_cwd(entries: dict) -> str | None:
    """The project whose repository (a worktree of it too) holds the working directory."""
    here = _common_dir(".")
    if here is None:
        return None
    found = [n for n, e in entries.items()
             if isinstance(e, dict) and e.get("github") and e.get("root")
             and _common_dir(str(load_project(n).root)) == here]
    return found[0] if len(found) == 1 else None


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
            entries = json.loads(path.read_text(encoding="utf-8")).get("projects", {})
            names = [n for n, e in entries.items() if isinstance(e, dict) and e.get("github")]
            here = _from_cwd(entries)
            names = [here] if here else names
            if len(names) != 1:
                raise ReviewError(f"{path.name} names {len(names)} projects with a github "
                                  "repository: pass --project")
            proj = load_project(names[0])
    except (ProjectError, OSError, json.JSONDecodeError) as exc:
        raise ReviewError(str(exc)) from None
    if github and not proj.github:
        raise ReviewError(f"project {proj.name!r} names no github repository")
    return proj


def pull_head(github: str, number: int, run=None) -> tuple[str, str]:
    """The pull request's head commit and state, read through gh."""
    args = ["gh", "pr", "view", str(number), "--repo", github, "--json", "headRefOid,state"]
    try:
        out = (run or subprocess.run)(args, capture_output=True, check=False)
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
    reviews = [record.get("review") or {}] + list(record.get("earlier") or [])
    return {_key(row["item"]) for review in reviews for row in review.get("refuted") or []
            if row.get("item")}


def open_items(records: list[dict]) -> list[Item]:
    """What stands on the latest review, then each earlier standing item no
    later review refuted, no later full read left out and no later delta
    read, handed it, dropped; one per file and quote, as it last stood,
    oldest first. A review that kept no standing list closes nothing."""
    found: dict[tuple[str, str], Item] = {}
    for record in records:
        standing = {_key(f) for f in record.get("standing") or []}
        handed = {_key(f) for f in record.get("earlier_findings") or []}
        if "standing" in record and record.get("read") != "delta":
            handed = set(found)
        for key in (handed - standing) | _refuted(record):
            found.pop(key, None)
        for f in record.get("standing") or []:
            found.pop(_key(f), None)
            found[_key(f)] = Item(f["severity"], f["file"], f["quote"], f["claim"],
                                  record["head"], False)
    latest = records[-1]["head"] if records else ""
    for item in found.values():
        item.latest = item.head == latest
    return list(found.values())


def check(items: list[Item], repo: Repo) -> None:
    """Marks each item holding at the repository's commit (its quote is in
    its file there, at the first line it starts on) or not."""
    for item in items:
        lines = repo.lines(item.file)
        if lines is None:
            item.state = FILE_GONE
            continue
        hits = quote_lines(lines, item.quote)
        item.state, item.line = (HOLDS, hits[0]) if hits else (QUOTE_GONE, None)


def report(github: str, number: int, pr_state: str, repo: Repo, folder=None) -> Report:
    records = posted(github, number, folder)
    if not records:
        raise ReviewError(f"no posted review of #{number} in the records")
    items = open_items(records)
    check(items, repo)
    decided = review_decided.load(github, number)
    cleared = review_cleared.load(github, number)
    for item in items:
        row = decided.get((item.file, item.quote))
        if row and item.state == HOLDS:
            item.state, item.decision = DECIDED, row["id"]
        row = cleared.get((item.file, item.quote))
        if row and item.state == HOLDS and row["head"] == repo.commit:
            item.state = CLEARED
    return Report(number, repo.commit, pr_state, records[-1], items)


def _order(item: Item) -> tuple:
    return item.state != HOLDS, item.severity != "blocker", not item.latest


def describe(rep: Report) -> list[str]:
    latest = rep.latest
    holding = sum(i.state == HOLDS for i in rep.items)
    head = [f"review #{rep.number} at {rep.head[:12]} ({rep.pr_state}): latest "
            f"{latest['review']['event']} at {latest['head'][:12]} "
            f"{latest['review']['posted_utc'][:16]}Z; {len(rep.items)} open, {holding} hold; "
            "reviews posted outside the records are not seen"]
    if "standing" not in latest:
        head.append("the latest review kept no list of what stands: its body has its items")
    body = []
    for item in sorted(rep.items, key=_order):
        where = f"{item.file}:{item.line}" if item.line else item.file
        tag = "" if item.latest else f" [from {item.head[:8]}]"
        state = f"{item.state} {item.decision}" if item.decision else item.state
        body.append(f"- [{rep.items.index(item) + 1}] {item.severity} {state} {where}{tag}: "
                    + shorten(item.claim, CLAIM_CHARS))
    out, cut = fit(head, body)
    if cut:
        out.append(f"... {cut} more items: --json lists all")
    return out


def describe_holds(rep: Report) -> list[str]:
    """Each holding item with its whole claim, one line each."""
    return [f"- [{rep.items.index(i) + 1}] {i.severity} {i.file}:{i.line}: {i.claim}"
            for i in sorted(rep.items, key=_order) if i.state == HOLDS] or ["no open holds"]


def as_json(rep: Report) -> dict:
    latest = rep.latest
    return {"pr": rep.number, "head": rep.head, "state": rep.pr_state,
            "latest": {"event": latest["review"]["event"], "head": latest["head"],
                       "posted_utc": latest["review"]["posted_utc"],
                       "kept_standing": "standing" in latest},
            "items": [{"severity": i.severity, "file": i.file, "line": i.line,
                       "quote": i.quote, "claim": i.claim, "state": i.state,
                       "number": rep.items.index(i) + 1, "decision": i.decision or None,
                       "stood_at": i.head, "latest": i.latest}
                      for i in sorted(rep.items, key=_order)]}
