"""Pull requests to board reads, and back as GitHub reviews, through gh only (ADR-0013)."""

import hashlib
import json
import os
import re
import subprocess
import time
from collections import Counter
from pathlib import Path
from typing import Callable, Dict, Iterable, List, NamedTuple, Optional, Tuple

from tasks import kinds, pr_pair, pr_rules
from tasks.board import CLAIMED, DONE, FAILED, OPEN, WITHDRAWN, Board, TaskError, _now
from tasks.projects import Project, ProjectError, load_project

TOKEN_VAR = "LLMORC_GH_TOKEN"
APPROVE, REQUEST_CHANGES, COMMENT = "APPROVE", "REQUEST_CHANGES", "COMMENT"
QUESTION = "Pull request #{n}. Report the defects this change brings in."
MENTION = re.compile(r"@(?=[A-Za-z0-9])")
FULL_READ_LABELS = frozenset({"safety", "abi"})
PASSED_CHECKS = {"success", "neutral", "skipped"}
CHECKS_POLL_S = 30.0
STDIO = "stdio"
WORKTREE = "board-pr{n}-{head}"
FRESH_READS = 2
MERGE_FIELDS = ("allow_merge_commit", "allow_rebase_merge", "squash_merge_commit_title",
                "squash_merge_commit_message")
SQUASH_MESSAGES_WITHOUT_COMMITS = ("PR_BODY", "BLANK")


class Checks(NamedTuple):
    passed: List[str]
    pending: List[str]
    failed: List[str]
    excused: List[str]

    @property
    def green(self) -> bool:
        return bool(self.passed) and not self.pending and not self.failed

    def passed_text(self) -> str:
        out = f"every check at this head passed ({', '.join(self.passed)})"
        if self.excused:
            out += (f", apart from {', '.join(self.excused)}, canceled before a runner "
                    "took it")
        return out

    def waiting(self) -> str:
        """The pending checks as a count per state, such as "24 queued, 2 in progress"."""
        states = Counter(p.rpartition("=")[2].replace("_", " ") for p in self.pending)
        return ", ".join(f"{n} {state}" for state, n in states.most_common())

    def why(self, commit: str) -> str:
        parts = [f"failed {', '.join(self.failed)}"] if self.failed else []
        parts += [self.waiting()] if self.pending else []
        return (f"the checks at {commit[:12]} have not all passed: "
                f"{'; '.join(parts) or 'none ran'}")


class NotGreen(TaskError):
    """An approval refused because a check at the head failed, is pending or none ran."""

    def __init__(self, commit: str, checks: Checks):
        super().__init__(checks.why(commit))
        self.checks = checks


class NotEligible(TaskError):
    """A head that pr-reapprove does not cover: it needs a full read."""


class Attributed(TaskError):
    """An approval refused because the pull request's title, body or a commit
    message holds text the project refuses; matches are (where, line) pairs."""

    def __init__(self, number: int, matches: List[Tuple[str, str]]):
        super().__init__(f"#{number} is not approved while it carries refused text: "
                         + "; ".join(f"{where}: {line}" for where, line in matches))
        self.matches = matches


def _pull(data: dict) -> dict:
    return {"number": data.get("number"), "state": data["state"], "draft": bool(data.get("draft")),
            "head": data["head"]["sha"], "base": data["base"]["sha"],
            "labels": [label["name"] for label in data.get("labels") or []],
            "author": (data.get("user") or {}).get("login")}


def _started(run: dict) -> Tuple[bool, str, int]:
    """A check run's order among runs of its name: a run not yet started is
    the newest, then the latest started_at, then the highest id."""
    return run.get("started_at") is None, run.get("started_at") or "", run.get("id") or 0


def _origin(run: dict, workflows: dict) -> Tuple[str, object]:
    """What a check run reruns within: its workflow, else its suite, else itself."""
    suite = (run.get("check_suite") or {}).get("id")
    if suite is not None and workflows.get(suite) is not None:
        return "workflow", workflows[suite]
    return ("suite", suite) if suite is not None else ("run", id(run))


def _created(workflow_run: dict) -> Tuple[bool, str, int, int]:
    """A workflow run's order among its workflow's runs: one with no created_at
    is the newest, then the latest created_at, the highest attempt, the highest id."""
    created = workflow_run.get("created_at")
    return (created is None, created or "", workflow_run.get("run_attempt") or 0,
            workflow_run.get("id") or 0)


def _newest_workflow_runs(workflow_runs: List[dict]) -> Dict[object, dict]:
    newest = {}
    for wr in workflow_runs:
        flow = wr.get("workflow_id")
        if flow is not None and (flow not in newest or _created(wr) > _created(newest[flow])):
            newest[flow] = wr
    return newest


def _unsettled(newest: Dict[object, dict], kept: List[dict]) -> List[dict]:
    """A check run standing for each newest workflow run that is unfinished or
    did not pass while none of its kept check runs shows that."""
    shown = {(run.get("check_suite") or {}).get("id") for run in kept
             if run["status"] != "completed" or run["conclusion"] not in PASSED_CHECKS}
    out = []
    for wr in newest.values():
        done = wr.get("status") == "completed"
        if (done and wr.get("conclusion") in PASSED_CHECKS) or wr.get("check_suite_id") in shown:
            continue
        out.append({"name": f"workflow {wr.get('name') or wr['workflow_id']} run {wr.get('id')}",
                    "status": wr.get("status") or "unknown",
                    "conclusion": wr.get("conclusion") if done else None, "app": {}})
    return out


class GitHub:
    """One repository's pull requests, as the account whose token is in TOKEN_VAR."""

    def __init__(self, repo: str, token: Optional[str] = None, run=subprocess.run):
        token = os.environ.get(TOKEN_VAR, "") if token is None else token
        if not token.strip():
            raise TaskError(f"set {TOKEN_VAR} to the reviewing account's token")
        self.repo, self._token, self._run = repo, token, run

    def _gh(self, args: List[str], what: str, data: Optional[bytes] = None) -> bytes:
        env = {k: v for k, v in os.environ.items() if k != "GITHUB_TOKEN"}
        env["GH_TOKEN"] = self._token
        try:
            out = self._run(["gh", "api", *args], input=data, capture_output=True, env=env,
                            check=False)
        except OSError as exc:
            raise TaskError(f"gh could not run: {exc}") from None
        if out.returncode != 0:
            detail = (out.stderr or b"").decode("utf-8", "replace").strip()[:300]
            raise TaskError(f"gh api {what} failed: {detail}")
        return out.stdout or b""

    def _api(self, path: str, method: str = "GET", body: Optional[dict] = None):
        args = ["-X", method, f"repos/{self.repo}/{path}"]
        data = None
        if body is not None:
            args += ["--input", "-"]
            data = json.dumps(body).encode("utf-8")
        out = self._gh(args, f"{method} {path}", data)
        return json.loads(out.decode("utf-8") or "null")

    def token_expiry(self) -> Optional[str]:
        """When GitHub says the token expires, such as "2027-03-03 02:46:55 UTC",
        or None for a token without an expiry; a rejected token raises."""
        head = self._gh(["-i", "rate_limit"], "GET rate_limit").decode("utf-8", "replace")
        for line in head.replace("\r", "").split("\n\n", 1)[0].splitlines():
            name, sep, value = line.partition(":")
            if sep and name.strip().lower() == "github-authentication-token-expiration":
                return value.strip()
        return None

    def pull(self, number: int) -> dict:
        return _pull(self._api(f"pulls/{number}"))

    def pulls(self) -> List[dict]:
        """The open pull requests, lowest number first."""
        return sorted((_pull(p) for p in self._api("pulls?state=open&per_page=100") or []),
                      key=lambda p: p["number"])

    def replies(self, number: int, author: str) -> List[dict]:
        """The author's comments, review comments and review bodies on the
        pull request, each {id, author, created_utc, text}, oldest first."""
        out = []
        for prefix, path, stamp in (("c", f"issues/{number}/comments", "created_at"),
                                    ("rc", f"pulls/{number}/comments", "created_at"),
                                    ("r", f"pulls/{number}/reviews", "submitted_at")):
            page = 1
            while True:
                got = self._api(f"{path}?per_page=100&page={page}") or []
                out += [{"id": f"{prefix}{c['id']}", "author": author,
                         "created_utc": c[stamp], "text": c["body"]} for c in got
                        if (c.get("user") or {}).get("login") == author and c.get(stamp)
                        and (c.get("body") or "").strip()]
                if len(got) < 100:
                    break
                page += 1
        return sorted(out, key=lambda r: (r["created_utc"], r["id"]))

    def checks(self, commit: str, unrun_cancels: Iterable[str] = ()) -> Checks:
        """The commit's statuses and check runs, each "name=state". A canceled
        Actions run whose name starts with one of unrun_cancels is excused when
        its job had no runner and ran no step."""
        out = Checks([], [], [], [])
        for st in (self._api(f"commits/{commit}/status") or {}).get("statuses", []):
            kind = {"success": out.passed, "pending": out.pending}.get(st["state"], out.failed)
            kind.append(f"{st['context']}={st['state']}")
        for run in self._check_runs(commit):
            kind = (out.pending if run["status"] != "completed" else
                    out.passed if run["conclusion"] in PASSED_CHECKS else out.failed)
            if kind is out.failed and self._never_ran(run, tuple(unrun_cancels)):
                out.excused.append(run["name"])
                continue
            kind.append(f"{run['name']}={run['conclusion'] or run['status']}")
        return out

    def _listed(self, path: str, key: str, what: str) -> List[dict]:
        """Every item of a paged listing, path ending in "?" or "&"; raises
        when GitHub lists fewer than it counts."""
        items, page, total = [], 1, None
        while True:
            data = self._api(f"{path}per_page=100&page={page}") or {}
            got, total = data.get(key, []), data.get("total_count")
            items += got
            if len(got) < 100 or (isinstance(total, int) and len(items) >= total):
                break
            page += 1
        if isinstance(total, int) and len(items) < total:
            raise TaskError(f"GitHub lists {len(items)} of the {total} {what}, "
                            "so they cannot all be checked")
        return items

    def _check_runs(self, commit: str) -> List[dict]:
        """The check runs that decide the commit, in GitHub's order. Only the
        check runs of each workflow's newest run count, so a run that
        concurrency canceled, its matrix names never expanded, is superseded
        by the next run, and a newer canceled run supersedes an older green
        one. Within those, the newest check run of each app, origin and name
        counts. A run whose suite no workflow run names stands alone. A newest
        workflow run that is unfinished or did not pass, with no check run
        showing it, adds one standing for it."""
        runs = self._listed(f"commits/{commit}/check-runs?", "check_runs",
                            f"check runs at {commit[:12]}")
        workflow_runs = self._listed(f"actions/runs?head_sha={commit}&", "workflow_runs",
                                     f"workflow runs at {commit[:12]}")
        workflows = {r.get("check_suite_id"): r.get("workflow_id") for r in workflow_runs}
        latest = _newest_workflow_runs(workflow_runs)
        current = {wr.get("check_suite_id") for wr in latest.values()}
        newest = {}
        for run in runs:
            suite = (run.get("check_suite") or {}).get("id")
            if workflows.get(suite) is not None and suite not in current:
                continue
            key = ((run.get("app") or {}).get("slug"), _origin(run, workflows), run["name"])
            if key not in newest or _started(run) > _started(newest[key]):
                newest[key] = run
        kept = {id(run) for run in newest.values()}
        kept_runs = [run for run in runs if id(run) in kept]
        return kept_runs + _unsettled(latest, kept_runs)

    def _never_ran(self, run: dict, prefixes: Tuple[str, ...]) -> bool:
        if (not prefixes or run["conclusion"] != "cancelled"
                or not run["name"].startswith(prefixes)
                or (run.get("app") or {}).get("slug") != "github-actions"):
            return False
        job = self._api(f"actions/jobs/{int(run['id'])}") or {}
        return not job.get("runner_name") and not job.get("steps")

    def merge_settings(self) -> dict:
        """The repository's settings as GitHub returns them; the merge fields
        are missing when the token may not read them."""
        out = self._gh(["-X", "GET", f"repos/{self.repo}"], "GET the repository")
        return json.loads(out.decode("utf-8") or "null") or {}

    def pull_text(self, number: int, commits: bool = True) -> List[Tuple[str, str]]:
        """(where, text) for the pull request's title, its body and, with
        commits, each commit's message; raises when GitHub lists fewer commits
        than the pull request has."""
        data = self._api(f"pulls/{number}") or {}
        out = [("title", data.get("title") or ""), ("body", data.get("body") or "")]
        if not commits:
            return out
        commits, page = [], 1
        while True:
            got = self._api(f"pulls/{number}/commits?per_page=100&page={page}") or []
            commits += got
            if len(got) < 100:
                break
            page += 1
        count = data.get("commits")
        if isinstance(count, int) and len(commits) < count:
            raise TaskError(f"GitHub lists {len(commits)} of #{number}'s {count} commits, "
                            "so their messages cannot all be checked")
        return out + [(f"commit {c['sha'][:12]}", c["commit"]["message"] or "") for c in commits]

    def post_review(self, number: int, commit: str, event: str, body: str):
        data = self._api(f"pulls/{number}/reviews", "POST",
                         {"commit_id": commit, "event": event, "body": body})
        return (data or {}).get("id")


def decide(view: dict, confirmed: Iterable[int] = ()) -> Tuple[Optional[str], str]:
    """The review event for a task's view and why, or (None, "") while it is
    unanswered. A confirmed finding is an unverified concern checked by hand."""
    if view["state"] == FAILED:
        return COMMENT, f"The read failed: {view.get('failure') or 'no reason given'}."
    if view["state"] != DONE:
        return None, ""
    result = view["result"]
    if result["blockers"]:
        return REQUEST_CHANGES, ""
    if {u["finding"] for u in result["unverified"]} - set(confirmed):
        return COMMENT, ("Not every quote could be checked against the code, "
                         "so this is not an approval.")
    if result.get("unread"):
        return COMMENT, ("The answer does not name these changed files as read: "
                         + ", ".join(result["unread"]) + ". This is not an approval.")
    if not result["concerns"] and not result.get("note", "").strip():
        return COMMENT, "Nothing in the answer shows the diff was read, so this is not an approval."
    return APPROVE, ""


def _read_in_part(view: dict) -> List[str]:
    """The changed files a done read does not show read in full; every
    changed file when the result predates the marks."""
    result = view.get("result") or {}
    if "partial" in result:
        return list(result["partial"])
    return ["every changed file (the read does not mark how each was read)"]


def refused_lines(texts: List[Tuple[str, str]], refused: Iterable[str]) -> List[Tuple[str, str]]:
    """(where, line) for each line of the texts holding a refused string, in any case."""
    folded = [r.casefold() for r in refused]
    out = []
    for where, text in texts:
        lines = text.splitlines()
        for n, line in enumerate(lines, 1):
            if any(r in line.casefold() for r in folded):
                at = where if where == "title" else f"{where} line {n}"
                out.append((at, line.strip()[:200]))
    return out


def refused_headings(texts: List[Tuple[str, str]], refused: Iterable[str]
                     ) -> List[Tuple[str, str]]:
    """(where, line) for each Markdown heading line of the body holding a
    refused string, in any case."""
    return [(where, line) for where, line in
            refused_lines([(w, t) for w, t in texts if w == "body"], refused)
            if line.startswith("#")]


def commit_waiver(gh: GitHub) -> Tuple[bool, str]:
    """Whether commit messages may go unchecked, because no merge the
    repository allows carries them to the base branch, and the note to log."""
    try:
        got = gh.merge_settings()
    except (TaskError, ValueError) as exc:
        return False, f"commit messages checked: the merge settings could not be read ({exc})"
    if not isinstance(got, dict) or any(got.get(f) is None for f in MERGE_FIELDS):
        return False, "commit messages checked: the token cannot read the merge settings"
    if (got["allow_merge_commit"] is False and got["allow_rebase_merge"] is False
            and got["squash_merge_commit_title"] == "PR_TITLE"
            and got["squash_merge_commit_message"] in SQUASH_MESSAGES_WITHOUT_COMMITS):
        return True, ("commit messages not checked: only squash merges, titled PR_TITLE "
                      f"with message {got['squash_merge_commit_message']}")
    return False, ""


def check_attribution(gh: GitHub, proj: Project, number: int) -> str:
    """Raises Attributed when the pull request's text holds a string the
    project refuses; returns the commit waiver's note, or ""."""
    if not proj.refuse_pr_text and not proj.refuse_pr_headings:
        return ""
    waived, note = commit_waiver(gh)
    texts = gh.pull_text(number, commits=not waived)
    matches = refused_lines(texts, proj.refuse_pr_text)
    matches += [m for m in refused_headings(texts, proj.refuse_pr_headings) if m not in matches]
    if matches:
        raise Attributed(number, matches)
    return note


def post_attribution(gh: GitHub, proj: Project, number: int, head: str,
                     matches: List[Tuple[str, str]], event: str = COMMENT) -> dict:
    """Posts the review, a COMMENT by default, that names each refused line
    and where it is."""
    lines = [f"Not approved: this pull request carries text that {proj.name} refuses in a "
             "pull request (attribution). Remove each line below; the title and body can be "
             "edited without a push, a commit message needs a new commit. The approval is "
             "checked again on the next pass, with no new read.", ""]
    lines += [f"- {where}: {_code(line)}" for where, line in matches]
    return _post(gh, proj, number, head, event, MENTION.sub("&#64;", "\n".join(lines)))

def attribution_digest(matches: List[Tuple[str, str]]) -> str:
    return hashlib.sha256(json.dumps(matches).encode("utf-8")).hexdigest()


def recheck(gh: GitHub, proj: Project, number: int, head: str, path: Path,
            record: dict) -> Optional[str]:
    """For a head with an APPROVE: refused text found since posts one
    REQUEST_CHANGES naming it, and once the text is gone the approval is
    posted again from the same read, with every check passed. The line for
    what was done or still holds, or None when the text stays clean."""
    hold = record.get("attribution_hold")
    try:
        check_attribution(gh, proj, number)
        matches = []
    except Attributed as exc:
        matches = exc.matches
    if matches:
        where = ", ".join(w for w, _ in matches)
        digest = attribution_digest(matches)
        if hold and hold["digest"] == digest:
            return f"blocked: refused text in {where}; the REQUEST_CHANGES naming it is posted"
        posted = post_attribution(gh, proj, number, head, matches, REQUEST_CHANGES)
        record["attribution_hold"] = {"digest": digest, "matches": [list(m) for m in matches]}
        record.setdefault("attribution_reviews", []).append(posted)
        _save(path, record)
        return f"posted: REQUEST_CHANGES at {head[:12]}, refused text in {where} after the approval"
    if not hold:
        return None
    got = gh.checks(head, proj.unrun_cancels)
    if not got.green:
        raise NotGreen(head, got)
    body = ("The refused text is gone, so the approval of this head from the same read "
            "stands again.\n\n" + record["review"]["body"])
    posted = _post(gh, proj, number, head, APPROVE, body)
    del record["attribution_hold"]
    record["attribution_reviews"].append(posted)
    _save(path, record)
    return f"reapproved: {head[:12]} again, the refused text is gone"


def _code(text: str) -> str:
    fence = "`" * (max((len(r) for r in re.findall(r"`+", text)), default=0) + 1)
    return f"{fence} {text} {fence}"


def line_of(text: Optional[str], quote: str) -> Optional[int]:
    """The line where a quote starts in a file's text, or None."""
    if not text:
        return None
    at = text.find(quote)
    if at >= 0:
        return text.count("\n", 0, at) + 1
    first = next((q.strip() for q in quote.splitlines() if q.strip()), "")
    for n, line in enumerate(text.splitlines(), 1):
        if first and line.strip() == first:
            return n
    return None


def _fenced(text: str) -> str:
    runs = [len(r) for r in re.findall(r"`+", text)]
    fence = "`" * max(3, max(runs, default=0) + 1)
    return "\n".join("  " + line for line in [fence, *text.splitlines(), fence])


def _item(item: dict, show: Callable[[str], Optional[str]], with_quote: bool) -> str:
    line = line_of(show(item["file"]), item["quote"])
    where = f"{item['file']}:{line}" if line else item["file"]
    out = f"- `{where}`: {item['claim']}"
    return out + "\n\n" + _fenced(item["quote"]) if with_quote else out


def render(view: dict, event: str, why: str, show: Callable[[str], Optional[str]],
           confirmed: Iterable[Tuple[dict, str]] = (),
           refuted: Iterable[Tuple[dict, str]] = (), extra: Iterable[str] = (),
           reread: Optional[Tuple[str, List[Tuple[dict, dict]]]] = None) -> str:
    """The review's body: what was read, why, the blockers with their quotes,
    the concerns that stand, each unverified concern checked by hand with
    how, each blocker and concern refuted by hand with how, each concern a re-read
    refuted with its reason and quote, then the extra lines."""
    diff = view.get("diff") or {}
    out = [f"Reviewed {view['commit'][:12]} against {str(diff.get('base', ''))[:12]}: "
           f"{diff.get('changed_lines')} changed lines in {diff.get('changed_files')} files, "
           f"{pr_pair.readers(view, _reader)}."]
    if why:
        out += ["", why]
    result = view.get("result") or {}
    if result.get("blockers"):
        out += ["", "Blockers:", ""] + [_item(i, show, True) for i in result["blockers"]]
    refuted = list(refuted)
    dropped = reread[1] if reread else []
    concerns = _standing(result.get("concerns") or [], refuted + [(c, "") for c, _ in dropped])
    if concerns:
        out += ["", "Concerns:", ""] + [_item(i, show, False) for i in concerns]
    confirmed = list(confirmed)
    if confirmed:
        out += ["", "Concerns the board could not check, checked by hand at this head:", ""]
        out += [_item(i, show, False) + f" Checked: {how}" for i, how in confirmed]
    for severity, title in (("blocker", "Blockers"), ("concern", "Concerns")):
        rows = [(i, how) for i, how in refuted if i["severity"] == severity]
        if rows:
            out += ["", f"{title} refuted by hand at this head:", ""]
            out += [_item(i, show, False) + f" Refuted: {how}" for i, how in rows]
    if dropped:
        out += ["", f"Concerns the re-read {reread[0]} refuted after the author's reply:", ""]
        out += [_item(c, show, False) + f" Refuted from `{r['file']}`: {r['reason']}\n\n"
                + _fenced(r["quote"]) for c, r in dropped]
    extra = list(extra)
    out += extra
    if event == APPROVE and not concerns and not confirmed and not extra:
        out += ["", "No defects found."]
    return MENTION.sub("&#64;", "\n".join(out))


def _standing(concerns: List[dict], refuted: Iterable[Tuple[dict, str]]) -> List[dict]:
    gone = {item["finding"] for item, _ in refuted}
    return [c for c in concerns if c["finding"] not in gone]


def _reader(worker: Optional[str]) -> str:
    if not worker:
        return "no worker"
    return "a local MCP client (stdio)" if worker == STDIO else f"`{worker}`"


def record_path(board: Board, repo: str, number: int, head: str) -> Path:
    name = f"{repo.replace('/', '__')}_pr{number}_{head[:12]}.json"
    return board.dir.parent / "pr_reviews" / name


def _save(path: Path, record: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(record, indent=2, ensure_ascii=False), encoding="utf-8")


def _post(gh: GitHub, proj: Project, number: int, head: str, event: str, body: str) -> dict:
    if any(p.search(body) for p in proj.deny_patterns()):
        raise TaskError(f"the review matches {proj.name}'s denylist; nothing was posted")
    review_id = gh.post_review(number, head, event, body)
    return {"event": event, "id": review_id, "posted_utc": _now(), "body": body}


def _open_pull(gh: GitHub, number: int) -> dict:
    pull = gh.pull(number)
    if pull["state"] != "open":
        raise TaskError(f"pull request #{number} is {pull['state']}")
    return pull


def github_project(board: Board, name: str) -> Project:
    try:
        proj = load_project(name, board.projects_file)
    except ProjectError as exc:
        raise TaskError(str(exc)) from None
    if not proj.github:
        raise TaskError(f"project {name!r} names no github repository in projects.json")
    return proj


def fetch(proj: Project, pulls: List[dict]) -> List[str]:
    """Fetches into the clone each open pull request's head and base it lacks, by
    commit id over https with no credentials; one line when the fetch failed."""
    missing = []
    for sha in dict.fromkeys(s for p in pulls for s in (p["head"], p["base"])):
        try:
            proj.resolve(sha)
        except ProjectError:
            missing.append(sha)
    if not missing:
        return []
    try:
        proj.git("fetch", "--quiet", "--no-tags", f"https://github.com/{proj.github}.git",
                 *missing)
    except ProjectError as exc:
        return [f"fetch error: {exc}"]
    return []


def submit(board: Board, project: str, number: int, gh: Optional[GitHub] = None,
           pair: Optional[bool] = None, fresh: bool = False) -> dict:
    """Posts a large_diff_read of the pull request's change at its head, or a
    COMMENT when the change is over the kind's cap. A pair (pr_pair.sides)
    keeps side A's copy as the record's task and side B's as pair_task: two
    first readers whose review takes both answers, or side B measured only
    under a rule without first_read. With fresh,
    a read at the head that failed or was withdrawn before any review is
    replaced, at most FRESH_READS times, and kept in earlier_reads."""
    proj = github_project(board, project)
    gh = gh or GitHub(proj.github)
    pull = _open_pull(gh, number)
    path = record_path(board, proj.github, number, pull["head"])
    old = None
    if path.is_file():
        if not fresh:
            raise TaskError(f"#{number} at {pull['head'][:12]} already has a read: {path.name}")
        old = json.loads(path.read_text(encoding="utf-8"))
        earlier = _earlier_reads(board, old)
    try:
        head = proj.resolve(pull["head"])
        base = proj.git("merge-base", proj.resolve(pull["base"]), head).strip()
        _, changed, lines, files = proj.diff(base, head)
    except ProjectError as exc:
        raise TaskError(f"{exc}; fetch the pull request's head and base into the clone") from None
    records = [r for _, r in pr_records(board, proj.github, number)]
    record = {"repo": proj.github, "pr": number, "head": head, "base": base,
              "labels": pull["labels"], "created_utc": _now(), "task_id": None, "review": None,
              **pr_rules.plan(proj, records, head)}
    record.update(pr_rules.frozen(board, proj, records, head,
                                  lambda r: pr_pair.view(board, proj, r)))
    sides = pr_pair.sides(board, proj, records, record, changed, pull["labels"], pair)
    if lines > kinds.MAX_DIFF_LINES or files > kinds.MAX_DIFF_FILES:
        body = (f"Not reviewed: {lines} changed lines in {files} files, over the review cap of "
                f"{kinds.MAX_DIFF_LINES} lines and {kinds.MAX_DIFF_FILES} files. "
                "Split the change to get a review.")
        record["review"] = _post(gh, proj, number, head, COMMENT, body)
    else:
        made = _checkout(proj, number, head)
        try:
            payload = {"base": record.get("delta_from", base), "files": [],
                       "question": QUESTION.format(n=number),
                       "earlier": record.get("earlier_findings") or []}
            if sides:
                out = board.submit_pair(kinds.LARGE_DIFF_READ, project, head, payload,
                                        sides, caller=f"pr-{number}")
                out, record["pair_task"] = out["tasks"][0], out["tasks"][1]["task_id"]
            else:
                out = board.submit(kinds.LARGE_DIFF_READ, project, head, payload,
                                   caller=f"pr-{number}")
        except TaskError:
            if made:
                proj.remove_worktree(made, head)
            raise
        record["task_id"] = out["task_id"]
        if made:
            record["worktree"] = str(made)
    if old is not None:
        _replaced(board, old, record, earlier)
    _save(path, record)
    return record


def _earlier_reads(board: Board, record: dict) -> List[dict]:
    """The record's earlier reads with its own added, when its read failed or
    was withdrawn before any review and the head has fresh reads left."""
    at = f"#{record['pr']} at {record['head'][:12]}"
    if record.get("review") or not record.get("task_id"):
        raise TaskError(f"{at} already has a review")
    view = {**board.peek(record["task_id"]), "state": pr_pair.state(board, record)}
    if view["state"] not in (FAILED, WITHDRAWN):
        raise TaskError(f"{at}: read {record['task_id']} is {view['state']}; only a failed "
                        "or withdrawn read is replaced")
    earlier = list(record.get("earlier_reads") or [])
    if len(earlier) >= FRESH_READS:
        raise TaskError(f"{at} already had {FRESH_READS} fresh reads")
    why = view.get("failure") or (view.get("withdrawn") or {}).get("reason") or ""
    entry = {"task_id": record["task_id"], "state": view["state"], "why": why,
             "created_utc": record["created_utc"], "replaced_utc": _now()}
    if record.get("pair_task"):
        entry["pair_task"] = record["pair_task"]
    return earlier + [entry]


def _replaced(board: Board, old: dict, record: dict, earlier: List[dict]) -> None:
    """Carries the old read into the new record: its history, its worktree when
    the new read made none, and its side B withdrawn while open."""
    record["earlier_reads"] = earlier
    if old.get("worktree") and not old.get("worktree_removed_utc") and "worktree" not in record:
        record["worktree"] = old["worktree"]
    other = old.get("pair_task")
    if other and board.peek(other)["state"] in (OPEN, CLAIMED):
        board.withdraw(other, f"read {old['task_id']} was {earlier[-1]['state']}; "
                              f"{record['task_id']} replaces it")


def _checkout(proj: Project, number: int, head: str) -> Optional[Path]:
    """None when a checkout is at the head, else the worktree made for it."""
    try:
        proj.checkout(head)
        return None
    except ProjectError:
        pass
    try:
        return proj.add_worktree(head, WORKTREE.format(n=number, head=head[:12]))
    except ProjectError as exc:
        raise TaskError(str(exc)) from None


def prune_worktrees(board: Board, proj: Project) -> List[str]:
    """Removes each worktree pr-submit made once its read is over (its review
    posted, or its task failed or withdrawn) and no open task is at its commit.
    One line per worktree removed or kept for a reason."""
    out, busy = [], None
    for path, record in pr_records(board, proj.github):
        tree = record.get("worktree")
        if not tree or record.get("worktree_removed_utc"):
            continue
        try:
            state = pr_pair.state(board, record) if record.get("task_id") else None
        except TaskError:
            continue
        if not record.get("review") and state not in (FAILED, WITHDRAWN):
            continue
        if busy is None:
            busy = {row["commit"] for s in (OPEN, CLAIMED) for row in board.list(s, 10 ** 6)}
        if record["head"][:12] in busy:
            continue
        try:
            gone = proj.remove_worktree(Path(tree), record["head"])
        except ProjectError as exc:
            out.append(f"kept {tree}: {exc}")
            continue
        record["worktree_removed_utc"] = _now()
        _save(path, record)
        out.append(f"removed {tree}" if gone else f"{tree} was already gone")
    return out


def _confirmations(board: Board, view: dict, confirmed: Dict[int, str]) -> List[Tuple[dict, str]]:
    unverified = {u["finding"]: u for u in (view.get("result") or {}).get("unverified", [])}
    out = []
    for finding, how in sorted(confirmed.items()):
        item = pr_rules.sent(board, view, unverified[finding]) if finding in unverified else None
        if item is None:
            raise TaskError(f"finding {finding} is not unverified in this read")
        if item.get("severity") != "concern":
            raise TaskError(f"finding {finding} was sent as a {item.get('severity')}; "
                            "only an unverified concern can be confirmed by hand")
        if not how.strip():
            raise TaskError(f"finding {finding}: say how it was checked")
        out.append((item, how.strip()))
    return out


def _label_holds(view: dict, labels: List[str], event: str, why: str, checked: bool,
                 gone: List[Tuple[dict, str]], by_hand: bool = False) -> Tuple[str, str, List[str]]:
    """A safety or abi approval held: REQUEST_CHANGES while a concern stands
    or was confirmed by hand, else COMMENT while one of two first readers
    did not answer or a changed file was read in part and not read in
    full by hand (by_hand). Returns the event, why, and the files read in part."""
    if event != APPROVE or not labels:
        return event, why, []
    if _standing((view.get("result") or {}).get("concerns") or [], gone) or checked:
        return REQUEST_CHANGES, (f"This pull request is labeled {', '.join(labels)}, so its "
                                 "concerns are fixed before it is approved."), []
    if view.get("one_side"):
        return COMMENT, (f"This pull request is labeled {', '.join(labels)}, so it is approved "
                         "only when both first readers answered. This is not an approval."), []
    in_part = _read_in_part(view)
    if in_part and not by_hand:
        return COMMENT, (f"This pull request is labeled {', '.join(labels)}, so it is approved "
                         "only from a read of every changed file in full; the read shows "
                         f"{', '.join(in_part)} in part. This is not an approval."), in_part
    return event, why, []


def review(board: Board, project: str, number: int, gh: Optional[GitHub] = None,
           wait: float = 0, confirmed: Optional[Dict[int, str]] = None,
           comment: Optional[str] = None, require_checks: bool = False,
           refuted: Optional[Dict[int, str]] = None,
           reread: Optional[Tuple[str, List[Tuple[dict, dict]]]] = None,
           read_by_hand: Optional[Tuple[List[str], str]] = None, full_read: bool = False) -> dict:
    """Posts the review of the pull request's head once its task is answered;
    before that, returns the task's state. Confirmed findings replace a
    COMMENT posted for them; refuted findings replace a COMMENT or a
    REQUEST_CHANGES, and those refuted earlier at the head stay refuted; a
    REQUEST_CHANGES stays posted unless a blocker was refuted. A re-read, its
    task and each (concern, refuting item), replaces either whatever the
    outcome (pr_reread). A full read by hand, (files or ["all"], how), kept at
    the head (pr_rules.hand_read), or with full_read the answer of the full
    read (pr_full_read), replaces the COMMENT of a safety or abi read in part.
    A comment reason turns an APPROVE into a COMMENT that states it, and never
    raises an event. With require_checks, an APPROVE waits within `wait` for
    every check to pass, raising NotGreen instead when one fails, is pending or none ran."""
    if comment is not None and not comment.strip():
        raise TaskError("--comment needs the reason this is not an approval")
    until = time.monotonic() + wait
    proj = github_project(board, project)
    gh = gh or GitHub(proj.github)
    pull = _open_pull(gh, number)
    head = pull["head"]
    path = record_path(board, proj.github, number, head)
    if not path.is_file():
        raise TaskError(f"no read of #{number} at its head {head[:12]}: run pr-submit")
    record = json.loads(path.read_text(encoding="utf-8"))
    confirmed, refuted = confirmed or {}, refuted or {}
    if record["review"] and not (confirmed or refuted or reread or read_by_hand or full_read):
        return record
    replaces = (COMMENT, REQUEST_CHANGES) if refuted or reread else (COMMENT,)
    if record["review"] and record["review"]["event"] not in replaces:
        raise TaskError(f"#{number} at {head[:12]} already has a {record['review']['event']} review")
    if wait:
        pr_pair.wait(board, record, wait)
    raw = pr_pair.view(board, proj, record, board.get)
    labels = sorted(FULL_READ_LABELS.intersection(pull.get("labels") or []))
    view, rows = pr_rules.apply(board, proj, record, raw, bool(labels), set(confirmed))
    view, gone = pr_rules.refutations(board, view, record, refuted, confirmed)
    checked = _confirmations(board, raw, confirmed)
    hand, missing = pr_rules.hand_read(proj, record, view, read_by_hand)
    dropped = [(c, f"re-read {reread[0]}: {r['reason']}") for c, r in reread[1]] if reread else []
    event, why = decide(view, set(confirmed) | set(refuted) | {c["finding"] for c, _ in dropped})
    if event is None:
        return {**record, "state": view["state"]}
    if (checked or gone) and event != APPROVE and not reread:
        raise TaskError(f"the hand checks leave this review a {event}: {why}")
    event, why, in_part = _label_holds(view, labels, event, why, bool(checked), gone + dropped,
                                       bool(hand) and not missing)
    if read_by_hand is not None:
        pr_rules.refuse_hand_read(bool(labels), view, event == APPROVE, event, why)
    lifted = any(i["severity"] == "blocker" and i["finding"] in refuted for i, _ in gone)
    if (gone and not reread and not lifted and event == REQUEST_CHANGES
            and (record["review"] or {}).get("event") == event):
        raise TaskError("the refutations leave a concern holding this review a "
                        "REQUEST_CHANGES; nothing was posted")
    if comment is not None:
        event = COMMENT if event == APPROVE else event
        why = f"{why} Not an approval: {comment.strip()}".strip()
    _known_readers(proj, number, view)
    note = check_attribution(gh, proj, number) if event == APPROVE else ""
    if event == APPROVE and require_checks:
        passed = _green(gh, head, until, proj.unrun_cancels).passed_text()
        why = passed[0].upper() + passed[1:] + "."
    show = _shower(proj, head)
    if record["review"]:
        record.setdefault("earlier", []).append(record["review"])
    record["worker"] = view.get("worker")
    extra = pr_rules.body_lines(rows, lambda f, q: line_of(show(f), q)) + pr_rules.hand_lines(hand)
    record["review"] = _post(gh, proj, number, head, event,
                             render(view, event, why, show, checked, gone, extra, reread))
    pr_rules.keep_refuted(record, in_part, gone, reread, hand)
    pr_rules.keep(board, record, view, rows, gone + dropped)
    pr_pair.settle(board, record, view)
    _note(record, note)
    _save(path, record)
    return record


def _shower(proj: Project, head: str) -> Callable[[str], Optional[str]]:
    def show(file: str) -> Optional[str]:
        try:
            return proj.show(head, file)
        except ProjectError:
            return None
    return show


def _known_readers(proj: Project, number: int, view: dict) -> None:
    for worker in pr_pair.workers(view):
        if proj.workers and worker not in proj.workers:
            raise TaskError(f"#{number} was read by {worker or 'no worker'}, not one of "
                            f"{proj.name}'s workers in projects.json; nothing was posted")


def _note(record: dict, note: str) -> None:
    if note:
        record["attribution_note"] = note
    else:
        record.pop("attribution_note", None)


def _green(gh: GitHub, head: str, until: float, unrun_cancels: Tuple[str, ...]) -> Checks:
    """The head's checks once all passed, polling until a deadline; NotGreen
    as soon as one fails, or at the deadline while any is pending or none ran."""
    while True:
        checks = gh.checks(head, unrun_cancels)
        if checks.green:
            return checks
        if checks.failed or time.monotonic() >= until:
            raise NotGreen(head, checks)
        time.sleep(min(CHECKS_POLL_S, max(0.0, until - time.monotonic())))


def pr_records(board: Board, repo: str, number: Optional[int] = None) -> List[Tuple[Path, dict]]:
    """The records of one pull request, or of every one, with their paths."""
    folder = board.dir.parent / "pr_reviews"
    pr = str(number) if number is not None else r"\d+"
    name = re.compile(rf"{re.escape(repo.replace('/', '__'))}_pr{pr}_[0-9a-f]{{12}}[.]json")
    paths = sorted(folder.iterdir()) if folder.is_dir() else []
    return [(p, json.loads(p.read_text(encoding="utf-8"))) for p in paths if name.fullmatch(p.name)]


def _posted(board: Board, repo: str, number: int) -> List[dict]:
    """This pull request's records with a posted review, latest first."""
    return sorted((r for _, r in pr_records(board, repo, number) if r.get("review")),
                  key=lambda r: r["review"]["posted_utc"], reverse=True)


def _concern_files(board: Board, proj: Project, record: dict) -> List[str]:
    if not record.get("task_id"):
        return list(record.get("concern_files") or [])
    view = pr_pair.view(board, proj, record, board.get)
    result = view.get("result") or {}
    gone = {r["finding"] for r in (record.get("review") or {}).get("refuted") or []}
    files = {c["file"] for c in result.get("concerns", []) if c["finding"] not in gone}
    for u in result.get("unverified", []):
        item = pr_rules.sent(board, view, u) if u["finding"] not in gone else None
        files.update([item["file"]] if item else [])
    return sorted(files)


def _fix_base(proj: Project, posted: List[dict], head: str) -> dict:
    """The review at the nearest earlier head the new head descends from (by
    commits, the latest posted on a tie), when it is an APPROVE."""
    behind = []
    for record in posted:
        try:
            if proj.git("merge-base", record["head"], head).strip() != record["head"]:
                continue
            behind.append((int(proj.git("rev-list", "--count", f"{record['head']}..{head}")),
                           record))
        except ProjectError:
            continue
    if not behind:
        raise NotEligible("no approval at an earlier head that the new head descends from: "
                          "run pr-submit")
    record = min(behind, key=lambda b: b[0])[1]
    if record["review"]["event"] != APPROVE:
        raise NotEligible(f"the latest review this head descends from, at {record['head'][:12]}, "
                          f"is a {record['review']['event']}: run pr-submit")
    return record


def _same_change(proj: Project, prior: dict, head: str, main: str) -> Tuple[str, List[str]]:
    """The head's merge base with main and the paths main deleted, when the change
    against that base is byte for byte the approved one apart from those paths."""
    base = proj.git("merge-base", main, head).strip()
    gone = [n for n in proj.git("diff", "-z", "--name-only", "--diff-filter=D", prior["base"], base)
            .split("\0") if n]
    spec = ["--", "."] + [f":(exclude,literal){n}" for n in gone]
    old = proj.git("diff", "--no-color", "--no-ext-diff", prior["base"], prior["head"], *spec)
    new = proj.git("diff", "--no-color", "--no-ext-diff", base, head, *spec)
    if not old or old != new:
        raise TaskError("the change against main differs from the approved one")
    return base, gone


def reapprove(board: Board, project: str, number: int, gh: Optional[GitHub] = None) -> dict:
    """Approves a new head whose commits since an approved head change only the
    files that approval's concerns name, or only merge main in, with every check
    at the head passed (ADR-0013); anything else needs a full read from pr-submit."""
    proj = github_project(board, project)
    gh = gh or GitHub(proj.github)
    pull = _open_pull(gh, number)
    labels = sorted(FULL_READ_LABELS.intersection(pull.get("labels") or []))
    if labels:
        raise NotEligible(f"#{number} is labeled {', '.join(labels)}: "
                          "run pr-submit for a full read")
    path = record_path(board, proj.github, number, pull["head"])
    if path.is_file():
        raise TaskError(f"#{number} at {pull['head'][:12]} already has a record: {path.name}")
    try:
        head = proj.resolve(pull["head"])
        prior = _fix_base(proj, _posted(board, proj.github, number), head)
        commits = int(proj.git("rev-list", "--count", f"{prior['head']}..{head}").strip())
        changed = sorted(n for n in proj.git("diff", "-z", "--name-only", prior["head"], head)
                         .split("\0") if n)
    except ProjectError as exc:
        raise TaskError(f"{exc}; fetch the pull request's head into the clone") from None
    files = _concern_files(board, proj, prior)
    outside = [n for n in changed if n not in files]
    base, gone = prior["base"], None
    if not commits or outside:
        try:
            base, gone = _same_change(proj, prior, head, proj.resolve(pull["base"]))
        except (TaskError, ProjectError) as exc:
            raise NotEligible(f"the commits since {prior['head'][:12]} change files no concern "
                              f"names: {', '.join(outside) or 'none changed'}, and {exc}; "
                              "run pr-submit") from None
    note = check_attribution(gh, proj, number)
    got = gh.checks(head, proj.unrun_cancels)
    if not got.green:
        raise NotGreen(head, got)
    checks = got.passed_text()
    if gone is None:
        body = (f"Re-approved {head[:12]}: the {commits} commits since the approval at "
                f"{prior['head'][:12]} change only {', '.join(changed)}, files that approval's "
                f"concerns name, and {checks}. This is not a full read: the commits are "
                "taken to address those concerns.")
    else:
        body = (f"Re-approved {head[:12]}: it merges main into the approval at "
                f"{prior['head'][:12]}, its change against main is byte-identical to the "
                f"approved one apart from files main deleted ({', '.join(gone) or 'none'}), "
                f"and {checks}. This is not a full read of the merged tree.")
    record = {"repo": proj.github, "pr": number, "head": head, "base": base,
              "created_utc": _now(), "task_id": None, "reapproved_from": prior["head"],
              "concern_files": files, "review": _post(gh, proj, number, head, APPROVE, body)}
    _note(record, note)
    _save(path, record)
    return record
