"""One line's history with no model: its blame commit, that commit's pull request, the recorded review and its blockers, the ADRs cited and the later commits on the line (ADR-0107)."""

import json
import os
import re
import subprocess
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone

from agent_tools import review
from agent_tools.logtext import shorten
from agent_tools.runlog import fit
from tasks import github_host
from tasks.board import records_dir

BUDGET = 2048
MAX_BLOCKERS = 6
MAX_LATER = 8
MAX_TRACKED = 40
CLAIM_CHARS = 100
TEXT_CHARS = 100
ADR_NAME = re.compile(r"\bADR[- ]?0*(\d{1,4})\b", re.IGNORECASE)
SUBJECT_PR = re.compile(r"\(#(\d+)\)\s*$")
HUNK = re.compile(r"^@@ -(\d+)(?:,(\d+))? \+(\d+)(?:,(\d+))? @@")
RECORD_SEP = "\x01"


class WhyError(Exception):
    """A checkout, revision, file or line that cannot be read; the message says why."""


@dataclass
class Blame:
    sha: str
    author: str
    date: str
    subject: str
    path: str
    line: int
    text: str
    message: str = ""


@dataclass
class Later:
    sha: str
    date: str
    subject: str
    ended: str = ""


@dataclass
class Answer:
    target: str
    at: str
    blame: Blame
    github: str | None
    pull: dict | None = None
    pull_note: str = ""
    review: dict | None = None
    adrs: list[dict] = field(default_factory=list)
    later: list[Later] = field(default_factory=list)
    later_note: str = ""
    failed: bool = False


def _git(repo: str, args: list[str], ok=(0,)) -> str:
    try:
        out = subprocess.run(["git", "--no-optional-locks", "-C", repo, *args],
                             capture_output=True, check=False)
    except OSError as exc:
        raise WhyError(f"git could not run: {exc}") from None
    if out.returncode not in ok:
        detail = out.stderr.decode("utf-8", "replace").strip()
        raise WhyError(f"git {args[0]} failed: {detail[:300] or out.returncode}")
    return out.stdout.decode("utf-8", "replace")


def parse_target(target: str, repo: str) -> tuple[str, int]:
    """(path relative to the checkout, line) of file:line."""
    path, _, number = target.rpartition(":")
    if not path or not number.isdigit() or int(number) < 1:
        raise WhyError(f"not a file:line: {target!r} (src/app.py:12)")
    if os.path.isabs(path):
        top = _git(repo, ["rev-parse", "--show-toplevel"]).strip()
        path = os.path.relpath(path, top)
    path = path.replace("\\", "/")
    return (path[2:] if path.startswith("./") else path), int(number)


def split_target(target: str) -> tuple[str, int]:
    path, _, number = target.rpartition(":")
    return path, int(number)


def resolve(repo: str, rev: str) -> str:
    out = _git(repo, ["rev-parse", "--verify", "--quiet", f"{rev}^{{commit}}"], ok=(0, 1))
    if not out.strip():
        raise WhyError(f"no commit {rev!r} in {repo}")
    return out.strip()


def _ancestor(repo: str, older: str, newer: str) -> bool:
    try:
        done = subprocess.run(["git", "-C", repo, "merge-base", "--is-ancestor", older, newer],
                              capture_output=True, check=False)
    except OSError as exc:
        raise WhyError(f"git could not run: {exc}") from None
    return done.returncode == 0


def github_repo(repo: str, host: str = github_host.DEFAULT_HOST) -> str | None:
    """OWNER/NAME from the origin remote, or None when it does not name the host."""
    try:
        url = _git(repo, ["remote", "get-url", "origin"]).strip()
    except WhyError:
        return None
    return github_host.remote_repo(url, host)


def blame(repo: str, path: str, line: int, rev: str) -> Blame:
    """The commit that last wrote the line as of rev, ignoring whitespace changes and moved lines."""
    out = _git(repo, ["blame", "--porcelain", "-w", "-M", "-L", f"{line},{line}", rev, "--", path])
    rows = out.split("\n")
    head = rows[0].split()
    if len(head) < 3 or not re.fullmatch(r"[0-9a-f]{40}", head[0]):
        raise WhyError(f"cannot read blame of {path}:{line}")
    fields = {}
    for row in rows[1:]:
        if row.startswith("\t"):
            fields["text"] = row[1:]
            break
        key, _, value = row.partition(" ")
        fields.setdefault(key, value)
    zone = fields.get("author-tz", "+0000")
    offset = timedelta(hours=int(zone[1:3]), minutes=int(zone[3:5])) * (-1 if zone[0] == "-" else 1)
    date = datetime.fromtimestamp(int(fields["author-time"]), timezone(offset)).date().isoformat()
    message = _git(repo, ["show", "-s", "--format=%B", head[0]])
    return Blame(head[0], fields.get("author", ""), date, fields.get("summary", ""),
                 fields.get("filename", path), int(head[1]), fields.get("text", ""), message)


def pull_of(github: str, sha: str, subject: str, run=None, host: str = github_host.DEFAULT_HOST) -> tuple[dict | None, str, bool]:
    """(the commit's pull request, a note, whether gh failed): the merged one whose merge
    commit it is, else any merged, else the first listed; the subject's (#N) when gh lists none."""
    args = ["gh", "api", "-X", "GET", f"repos/{github}/commits/{sha}/pulls"]
    try:
        out = (run or subprocess.run)(args, capture_output=True, check=False, **github_host.gh_kwargs(host))
    except OSError as exc:
        return None, f"gh could not run: {exc}", True
    if out.returncode != 0:
        detail = (out.stderr or b"").decode("utf-8", "replace").strip()
        return None, f"gh failed: {detail[:200] or out.returncode}", True
    try:
        listed = json.loads(out.stdout.decode("utf-8") or "[]")
    except ValueError:
        return None, "gh answered with no JSON", True
    ranked = sorted(listed, key=lambda p: (p.get("merge_commit_sha") != sha,
                                           not p.get("merged_at"), p.get("number", 0)))
    if ranked:
        return ranked[0], "", False
    cited = SUBJECT_PR.search(subject)
    if cited:
        return {"number": int(cited.group(1))}, "named by the subject; gh lists no pull request", False
    return None, "no pull request lists this commit", False


def pull_view(pull: dict, github: str | None, host: str = github_host.DEFAULT_HOST) -> dict:
    state = "merged" if pull.get("merged_at") else pull.get("state") or "unknown"
    return {"number": pull["number"], "title": pull.get("title"), "state": state,
            "merged_at": pull.get("merged_at"), "into": (pull.get("base") or {}).get("ref"),
            "from": (pull.get("head") or {}).get("ref"), "url": pull.get("html_url")
            or (github_host.page_url(github, f"pull/{pull['number']}", host) if github else None)}


def _blockers(records: list[dict], text: str, path: str) -> list[dict]:
    """Every blocker a posted review stood on, once per file and quote, with the head it first
    stood at and whether it is still open after the last review."""
    still = {(i.file, i.quote) for i in review.open_items(records)}
    seen: dict[tuple[str, str], dict] = {}
    for record in records:
        for item in record.get("standing") or []:
            key = (item["file"], item["quote"])
            if item.get("severity") == "blocker" and key not in seen:
                seen[key] = {"file": item["file"], "head": record["head"], "claim": item["claim"],
                             "open": key in still, "names_line": bool(text.strip()) and (
                                 item["quote"].strip() in text or text.strip() in item["quote"]),
                             "same_file": item["file"] == path}
    return sorted(seen.values(), key=lambda b: (not b["names_line"], not b["same_file"], not b["open"]))


def review_of(github: str, number: int, text: str, path: str, folder=None) -> dict | None:
    records = review.posted(github, number, folder)
    if not records:
        return None
    latest = records[-1]
    return {"reads": len(records), "latest": latest["review"]["event"], "head": latest["head"],
            "posted_utc": latest["review"]["posted_utc"], "kept_standing": "standing" in latest,
            "blockers": _blockers(records, text, path)}


def adrs_cited(repo: str, rev: str, texts: list[str]) -> list[dict]:
    """Each ADR number the texts name, with its heading and file at the revision when the docs hold it."""
    numbers = list(dict.fromkeys(f"{int(n):04d}" for t in texts for n in ADR_NAME.findall(t)))
    if not numbers:
        return []
    pattern = rf"^#{{1,3}} ADR-({'|'.join(numbers)})([^0-9]|$)"
    out = _git(repo, ["grep", "-n", "-E", "-I", "-e", pattern, rev, "--", "*.md"], ok=(0, 1))
    found = {}
    for row in out.splitlines():
        parts = row[len(rev) + 1:].split(":", 2)
        heading = parts[2].lstrip("# ").strip()
        found.setdefault(re.match(r"ADR-(\d+)", heading).group(1), (heading, f"{parts[0]}:{parts[1]}"))
    return [{"adr": f"ADR-{n}", "heading": found[n][0] if n in found else None,
             "where": found[n][1] if n in found else None} for n in numbers]


def _hunks(patch: list[str]) -> list[tuple[int, int, int, int]]:
    rows = []
    for row in patch:
        found = HUNK.match(row)
        if found:
            a, b, c, d = found.groups()
            rows.append((int(a), 1 if b is None else int(b), int(c), 1 if d is None else int(d)))
    return rows


def advance(lines: set[int], hunks: list[tuple[int, int, int, int]]) -> tuple[set[int], bool]:
    """The tracked lines after one commit's zero-context hunks, and whether it rewrote any."""
    moved, touched = set(), False
    for n in lines:
        shift, mapped = 0, None
        for a, b, c, d in hunks:
            if b and a <= n <= a + b - 1:
                touched = True
                mapped = set() if d == 0 else {c + n - a} if d == b else set(range(c, c + d))
                break
            if (a + b - 1 if b else a) >= n:
                break
            shift += d - b
        moved |= {n + shift} if mapped is None else mapped
    return set(sorted(moved)[:MAX_TRACKED]), touched


def later_commits(repo: str, path: str, line: int, at: str, tip: str) -> list[Later]:
    """The commits after `at` up to the tip that rewrote the line or what it became, oldest first;
    tracking ends when a commit removes the line or the file."""
    fmt = f"{RECORD_SEP}%H%x00%as%x00%s"
    log = _git(repo, ["log", "--reverse", "--no-merges", "-p", "-U0", "--no-renames", "--no-color",
                      f"--format={fmt}", f"{at}..{tip}", "--", path])
    tracked, found = {line}, []
    for block in log.split(RECORD_SEP)[1:]:
        head, _, patch = block.partition("\n")
        sha, date, subject = head.split("\x00", 2)
        rows = patch.split("\n")
        tracked, touched = advance(tracked, _hunks(rows))
        deleted = any(r.startswith("deleted file mode") for r in rows)
        if touched or deleted:
            ended = "the file is deleted or renamed" if deleted else "" if tracked else "the line is removed"
            found.append(Later(sha, date, subject, ended))
        if deleted or not tracked:
            break
    return found


def find(repo: str, target: str, at: str = "HEAD", run=None, folder=None, host: str = github_host.DEFAULT_HOST) -> Answer:
    path, line = parse_target(target, repo)
    sha = resolve(repo, at)
    tip = resolve(repo, "HEAD")
    hit = blame(repo, path, line, sha)
    github = github_repo(repo, host)
    answer = Answer(f"{path}:{line}", sha, hit, github)
    texts = [hit.message]
    if github is None:
        answer.pull_note = "origin is not a GitHub repository: no pull request or review"
    else:
        pull, answer.pull_note, answer.failed = pull_of(github, hit.sha, hit.subject, run, host)
        if pull:
            answer.pull = pull_view(pull, github, host)
            texts += [pull.get("title") or "", pull.get("body") or ""]
            answer.review = review_of(github, pull["number"], hit.text, path,
                                      folder or records_dir() / "pr_reviews")
    answer.adrs = adrs_cited(repo, sha, texts)
    if sha == tip:
        answer.later_note = "the checkout's HEAD: nothing is later"
    elif not _ancestor(repo, sha, tip):
        answer.later_note = f"{at} is not an ancestor of HEAD: no later commits"
    else:
        answer.later = later_commits(repo, path, line, sha, tip)
        answer.later_note = f"none rewrote it up to HEAD {tip[:12]}"
    return answer


def _blocker_line(b: dict) -> str:
    tags = [t for t, on in (("names this line", b["names_line"]), ("this file", b["same_file"])) if on]
    state = "open" if b["open"] else "settled"
    return (f"- blocker {state} {b['file']} from {b['head'][:8]}"
            + (f" [{', '.join(tags)}]" if tags else "") + ": " + shorten(b["claim"], CLAIM_CHARS))


def _review_lines(rev: dict) -> list[str]:
    blockers = rev["blockers"]
    open_ = sum(b["open"] for b in blockers)
    out = [f"review: {rev['reads']} recorded reads, latest {rev['latest']} at {rev['head'][:12]} "
           f"{rev['posted_utc'][:16]}Z; {len(blockers)} blockers raised, {open_} open"]
    out += [_blocker_line(b) for b in blockers[:MAX_BLOCKERS]]
    if len(blockers) > MAX_BLOCKERS:
        out.append(f"... {len(blockers) - MAX_BLOCKERS} more blockers: --json lists all")
    return out


def describe(a: Answer) -> list[str]:
    b = a.blame
    there = f" (as {b.path}:{b.line} there)" if (b.path, b.line) != tuple(split_target(a.target)) else ""
    out = [f"why {a.target} at {a.at[:12]}: {shorten(b.text.strip(), TEXT_CHARS)}",
           f"commit {b.sha[:12]} {b.date} {b.author}: {b.subject}{there}"]
    if a.pull:
        p = a.pull
        ref = f" {p['from']} into {p['into']}" if p.get("from") and p.get("into") else ""
        out.append(f"pull request #{p['number']} {p['state']}{ref}"
                   + (f" \"{p['title']}\"" if p.get("title") else "") + (f" {p['url']}" if p["url"] else "")
                   + (f" ({a.pull_note})" if a.pull_note else ""))
        out += _review_lines(a.review) if a.review else ["review: none in the records"]
    else:
        out.append(f"pull request: {a.pull_note}")
    out += [f"cited: {x['heading']} ({x['where']})" if x["heading"]
            else f"cited: {x['adr']} (not in the docs at {a.at[:12]})" for x in a.adrs]
    if a.later:
        out.append(f"later commits on the line: {len(a.later)}")
        out += [f"- {x.sha[:12]} {x.date} {x.subject}" + (f" [{x.ended}]" if x.ended else "")
                for x in a.later[:MAX_LATER]]
        if len(a.later) > MAX_LATER:
            out.append(f"... {len(a.later) - MAX_LATER} more commits: --json lists all")
    else:
        out.append(f"later commits on the line: none ({a.later_note})")
    lines, cut = fit(out[:2], out[2:], BUDGET)
    return lines + ([f"... {cut} more lines: --json lists all"] if cut else [])


def as_json(a: Answer) -> dict:
    b = a.blame
    return {"target": a.target, "at": a.at, "github": a.github,
            "blame": {"commit": b.sha, "author": b.author, "date": b.date, "subject": b.subject,
                      "path": b.path, "line": b.line, "text": b.text},
            "pull": a.pull, "pull_note": a.pull_note, "review": a.review, "adrs": a.adrs,
            "later": [vars(x) for x in a.later], "later_note": a.later_note}
