"""GitHub through gh with the reviewing account's token: pull requests, checks, reviews and workflow runs (ADR-0013)."""

import json
import os
import subprocess
from typing import Dict, FrozenSet, Iterable, List, Optional, Tuple
from urllib.parse import quote

from tasks import github_host, host_cli, stop_writes
from tasks.board import TaskError
from tasks.host_cli import GH_BACKOFF_S, GH_TIMEOUT_S, RATE_LIMITED  # noqa: F401  (re-exported)
from tasks.host_types import (  # noqa: F401  (some are only re-exported)
    PASSED_CHECKS,
    PULL_REQUEST_EVENTS,
    Checks,
    NotGreen,
    _created,
    _origin,
    _pull,
    _started,
    _unsettled,
    newest_workflow_runs,
    pull_request_runs,
)

TOKEN_VAR = "LLMORC_GH_TOKEN"
USER_DROPS = ("GH_TOKEN", "GITHUB_TOKEN", TOKEN_VAR)
JOB_VAR = "LLMORCH_JOB_DENY_FILE"


class GitHub:
    """One repository's pull requests, as the account whose token is in TOKEN_VAR; with user, as
    the user's own gh login and no token at all. A ready move or a label taken off is always the
    user's login: the review account only reviews."""

    def __init__(self, repo: str, token: Optional[str] = None, run=subprocess.run, user: bool = False,
                 host: str = github_host.DEFAULT_HOST):
        """host is the project's github_host; token is that host's own (github_host.token_var), never another's."""
        token = "" if user else github_host.token(host) if token is None else token
        if not user and not token.strip():
            raise TaskError(f"set {github_host.token_var(host)} to the reviewing account's token")
        self.repo, self._token, self._run, self.host = repo, (None if user else token), run, host
        self._down: Optional[Tuple[str, float]] = None

    def _call(self, args: List[str], data: Optional[bytes] = None, user: bool = False, sub: Tuple[str, ...] = ("api",)):
        """gh's answer, within GH_TIMEOUT_S. A timeout, or a refusal for a rate limit, makes
        every call of this client for GH_BACKOFF_S a TaskError that runs no gh, so a pass
        ends or moves on without asking GitHub again and the next pass tries."""
        what = " ".join(a for a in args if not a.startswith("-"))[:200]
        env = github_host.gh_env(self.host, {k: v for k, v in os.environ.items() if k not in USER_DROPS},
                                 self._token if self._token is not None and not user else None)
        return host_cli.call("gh", "GitHub", self, what, [*sub, *args], data, env)

    def _gh(self, args: List[str], what: str, data: Optional[bytes] = None, user: bool = False) -> bytes:
        out = self._call(args, data, user)
        if out.returncode != 0:
            detail = (out.stderr or b"").decode("utf-8", "replace").strip()[:300]
            raise TaskError(f"gh api {what} failed: {detail}")
        return out.stdout or b""

    def _api(self, path: str, method: str = "GET", body: Optional[dict] = None):
        if method != "GET":
            stop_writes.check(f"github {method}", repo=self.repo)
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

    def branch_runs(self, branch: str, etag: Optional[str],
                    event: Optional[str] = None) -> Tuple[Optional[str], Optional[List[dict]]]:
        """The branch's newest hundred workflow runs (of the event only, when
        given) and the answer's ETag, or (etag, None) when GitHub answers 304
        to If-None-Match: nothing changed."""
        only = f"&event={quote(event, safe='')}" if event else ""
        path = f"actions/runs?branch={quote(branch, safe='')}{only}&per_page=100"
        args = ["-i", "-X", "GET", f"repos/{self.repo}/{path}"]
        out = self._call((["-H", f"If-None-Match: {etag}"] if etag else []) + args)
        text = (out.stdout or b"").decode("utf-8", "replace").replace("\r\n", "\n")
        head, _, body = text.partition("\n\n")
        status = head.split(" ", 2)[1] if head.startswith("HTTP/") and " " in head else ""
        if status == "304":
            return etag, None
        if out.returncode != 0 or status != "200":
            detail = (out.stderr or b"").decode("utf-8", "replace").strip()[:300]
            raise TaskError(f"gh api GET {path} failed: {detail or status or 'no status'}")
        tags = [line.partition(":")[2].strip() for line in head.splitlines()
                if line.partition(":")[0].strip().lower() == "etag"]
        return (tags[0] if tags else None), (json.loads(body or "null") or {}).get(
            "workflow_runs", [])

    def sha_runs(self, sha: str) -> List[dict]:
        """Every workflow run of the commit, as GitHub lists them."""
        return self._listed(f"actions/runs?head_sha={quote(sha, safe='')}&", "workflow_runs", f"runs of {sha[:12]}")

    def red_jobs(self, run_id: int) -> List[dict]:
        """The run's finished jobs that did not pass, in GitHub's order."""
        jobs = self._listed(f"actions/runs/{int(run_id)}/jobs?", "jobs", f"jobs of run {run_id}")
        return [j for j in jobs
                if j.get("status") == "completed" and j.get("conclusion") not in PASSED_CHECKS]

    def failed_jobs(self, run_id: int) -> List[str]:
        return [j["name"] for j in self.red_jobs(run_id)]

    def job_log(self, job_id: int) -> Optional[str]:
        """The job's log, or None when GitHub no longer has it."""
        path = f"actions/jobs/{int(job_id)}/logs"
        args = ["-X", "GET", f"repos/{self.repo}/{path}"]
        out = self._call(["--allow-escape-sequences", *args])
        if out.returncode != 0 and b"unknown flag" in (out.stderr or b""):
            out = self._call(args)
        if out.returncode != 0:
            detail = (out.stderr or b"").decode("utf-8", "replace").strip()[:300]
            if "HTTP 404" in detail or "HTTP 410" in detail:
                return None
            raise TaskError(f"gh api GET {path} failed: {detail}")
        return (out.stdout or b"").decode("utf-8", "replace")

    def branch_head(self, branch: str) -> str:
        """The branch's head commit as GitHub has it now; raises when GitHub names none."""
        sha = ((self._api(f"git/ref/heads/{quote(branch)}") or {}).get("object") or {}).get("sha")
        if not isinstance(sha, str) or not sha:
            raise TaskError(f"gh api GET git/ref/heads/{branch} named no commit")
        return sha

    def rerun_failed(self, run_id: int) -> None:
        """Reruns the run's failed jobs (the one write the CI watchers make)."""
        self._api(f"actions/runs/{int(run_id)}/rerun-failed-jobs", "POST")

    def commit_files(self, sha: str) -> Optional[List[str]]:
        """The commit's changed files, or None when GitHub cut the list short."""
        files = (self._api(f"commits/{sha}") or {}).get("files") or []
        return None if len(files) >= 300 else [f["filename"] for f in files]

    def pull_files(self, number: int) -> Optional[List[str]]:
        """The pull request's changed files, or None when it changes more than 3000."""
        out = []
        for page in range(1, 31):
            got = self._api(f"pulls/{int(number)}/files?per_page=100&page={page}") or []
            out += [f["filename"] for f in got]
            if len(got) < 100:
                return out
        return None

    def commit_pulls(self, sha: str) -> List[dict]:
        """The pull requests GitHub associates with the commit, as it lists them."""
        return self._api(f"commits/{sha}/pulls?per_page=100") or []

    def pull(self, number: int) -> dict:
        return _pull(self._api(f"pulls/{number}"))

    def pulls(self) -> List[dict]:
        """The open pull requests, lowest number first."""
        return sorted((_pull(p) for p in self._api("pulls?state=open&per_page=100") or []),
                      key=lambda p: p["number"])

    def branch_pull(self, branch: str) -> Optional[dict]:
        """The open pull request whose head is the branch, as {number, base_ref, mergeable}, or None when there is none;
        mergeable is True or False as GitHub says, and None while GitHub has not worked it out."""
        owner = self.repo.partition("/")[0]
        listed = self._api(f"pulls?state=open&head={quote(owner + ':' + branch, safe='')}&per_page=1") or []
        if not listed:
            return None
        data = self._api(f"pulls/{int(listed[0]['number'])}") or {}
        mergeable = data.get("mergeable")
        return {"number": data.get("number"), "base_ref": (data.get("base") or {}).get("ref") or "the base",
                "mergeable": mergeable if isinstance(mergeable, bool) else None}

    def commit_date(self, sha: str) -> Optional[str]:
        """When the commit was committed, as GitHub's UTC stamp such as "2026-12-31T10:00:00Z", or None when it names none."""
        date = (((self._api(f"commits/{sha}") or {}).get("commit") or {}).get("committer") or {}).get("date")
        return date if isinstance(date, str) and date else None

    def closed_labeled(self, label: str) -> List[int]:
        """The numbers of the closed pull requests that still carry the label."""
        out, page = [], 1
        while True:
            got = self._api(f"issues?state=closed&labels={quote(label, safe='')}"
                            f"&per_page=100&page={page}") or []
            out += [i["number"] for i in got if i.get("pull_request")]
            if len(got) < 100:
                return sorted(out)
            page += 1

    def remove_label(self, number: int, label: str) -> None:
        """Takes the label off the pull request as the user's own login; one already gone is no error."""
        stop_writes.check("github DELETE label", repo=self.repo)
        out = self._call(["-X", "DELETE",
                          f"repos/{self.repo}/issues/{number}/labels/{quote(label, safe='')}"], user=True)
        detail = (out.stderr or b"").decode("utf-8", "replace").strip()[:300]
        if out.returncode != 0 and "404" not in detail:
            raise TaskError(f"gh api DELETE label {label!r} failed: {detail}")

    def comment(self, number: int, body: str) -> None:
        self._api(f"issues/{number}/comments", "POST", {"body": body})

    def replies(self, number: int, author: str) -> List[dict]:
        """The author's comments, review comments and review bodies on the
        pull request, each {id, author, created_utc, text}, oldest first."""
        return self.comments(number, (author,))

    def comments(self, number: int, logins: Iterable[str]) -> List[dict]:
        """The comments, review comments and review bodies on the pull request
        by any of the logins, each {id, author, created_utc, text}, oldest first."""
        wanted = {x.lower(): x for x in logins}
        out = []
        for prefix, path, stamp in (("c", f"issues/{number}/comments", "created_at"),
                                    ("rc", f"pulls/{number}/comments", "created_at"),
                                    ("r", f"pulls/{number}/reviews", "submitted_at")):
            page = 1
            while True:
                got = self._api(f"{path}?per_page=100&page={page}") or []
                out += [{"id": f"{prefix}{c['id']}", "author": c["user"]["login"],
                         "created_utc": c[stamp], "text": c["body"]} for c in got
                        if ((c.get("user") or {}).get("login") or "").lower() in wanted
                        and c.get(stamp) and (c.get("body") or "").strip()]
                if len(got) < 100:
                    break
                page += 1
        return sorted(out, key=lambda r: (r["created_utc"], r["id"]))

    def checks(self, commit: str, unrun_cancels: Iterable[str] = (), advisory: Iterable[str] = (),
               required: Optional[FrozenSet[str]] = None) -> Checks:
        """The commit's statuses and check runs, each "name=state". A canceled
        Actions run whose name starts with one of unrun_cancels is excused when
        its job had no runner and ran no step. A failed, canceled or pending
        check whose name starts with one of advisory is excused into
        Checks.advisory, counted neither failed nor pending, only when required
        (the names the base branch's rules require, required_checks) was read
        and does not name it: with required None nothing is excused so."""
        out = Checks([], [], [], [], [])
        prefixes = tuple(advisory) if required is not None else ()

        def put(kind: List[str], name: str, state: str) -> None:
            if kind is not out.passed and prefixes and name.startswith(prefixes) and name not in required:
                out.advisory.append(f"{name}={state}")
            else:
                kind.append(f"{name}={state}")
        for st in self._listed(f"commits/{commit}/status?", "statuses", f"statuses of {commit[:12]}"):
            put({"success": out.passed, "pending": out.pending}.get(st["state"], out.failed), st["context"], st["state"])
        for run in self._check_runs(commit):
            kind = (out.pending if run["status"] != "completed" else
                    out.passed if run["conclusion"] in PASSED_CHECKS else out.failed)
            if kind is out.failed and self._never_ran(run, tuple(unrun_cancels)):
                out.excused.append(run["name"])
                continue
            put(kind, run["name"], run["conclusion"] or run["status"])
        return out

    def required_checks(self, branch: Optional[str]) -> Optional[FrozenSet[str]]:
        """The check names the branch's rules require before a merge: its rulesets' required status checks and its
        classic protection's. None when the branch is unnamed or any of it cannot be read, so the caller excuses
        nothing (checks)."""
        if not branch:
            return None
        names = set()
        try:
            page = 1
            while True:
                got = self._api(f"rules/branches/{quote(branch, safe='')}?per_page=100&page={page}")
                if not isinstance(got, list):
                    return None
                for rule in got:
                    if rule.get("type") == "required_status_checks":
                        listed = (rule.get("parameters") or {}).get("required_status_checks")
                        if not isinstance(listed, list):
                            return None
                        names.update(c.get("context") for c in listed if isinstance(c, dict))
                if len(got) < 100:
                    break
                page += 1
            data = self._api(f"branches/{quote(branch, safe='')}")
        except TaskError:
            return None
        if not isinstance(data, dict) or not isinstance(data.get("protected"), bool):
            return None
        if data["protected"]:
            status = (data.get("protection") or {}).get("required_status_checks")
            if not isinstance(status, dict) or not isinstance(status.get("contexts", []), list):
                return None
            names.update(status.get("contexts") or [])
            names.update(c.get("context") for c in status.get("checks") or [] if isinstance(c, dict))
        names.discard(None)
        return frozenset(names)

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
        showing it, adds one standing for it. Of a workflow with a run of the pull request's own
        events, only those runs decide: a manual dispatch at the head, newer and red, does not
        supersede the pull request's green run. A workflow with no such run counts every run."""
        runs = self._listed(f"commits/{commit}/check-runs?", "check_runs",
                            f"check runs at {commit[:12]}")
        workflow_runs = self._listed(f"actions/runs?head_sha={commit}&", "workflow_runs",
                                     f"workflow runs at {commit[:12]}")
        workflow_runs, other_events = pull_request_runs(workflow_runs)
        workflows = {r.get("check_suite_id"): r.get("workflow_id") for r in workflow_runs}
        latest = newest_workflow_runs(workflow_runs)
        current = {wr.get("check_suite_id") for wr in latest.values()}
        newest = {}
        for run in runs:
            suite = (run.get("check_suite") or {}).get("id")
            if suite in other_events or (workflows.get(suite) is not None and suite not in current):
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

    def ready(self, number: int) -> None:
        """Takes the pull request out of draft as the user's own login; raises unless GitHub says it is no longer a draft."""
        stop_writes.check("github ready", repo=self.repo)
        node = (self._api(f"pulls/{number}") or {}).get("node_id")
        if not node:
            raise TaskError(f"GitHub gave no node id for #{number}")
        query = ("mutation($id: ID!) { markPullRequestReadyForReview(input: {pullRequestId: $id}) "
                 "{ pullRequest { isDraft } } }")
        out = self._gh(["graphql", "-f", f"query={query}", "-f", f"id={node}"],
                       f"graphql mark #{number} ready", user=True)
        data = json.loads(out.decode("utf-8") or "null") or {}
        marked = ((data.get("data") or {}).get("markPullRequestReadyForReview") or {}).get(
            "pullRequest") or {}
        if marked.get("isDraft") is not False:
            raise TaskError(f"GitHub did not take #{number} out of draft")

    def arm(self, number: int, method: str, head: str) -> None:
        """Turns auto-merge on as the user's own login with the repository's merge method, only while the head is still `head`;
        raises unless GitHub answers with an auto-merge request."""
        stop_writes.check("github arm", repo=self.repo)
        node = (self._api(f"pulls/{number}") or {}).get("node_id")
        if not node:
            raise TaskError(f"GitHub gave no node id for #{number}")
        if method not in ("merge", "squash", "rebase"):
            raise TaskError(f"merge method {method!r} is not merge, squash or rebase")
        query = ("mutation($id: ID!, $head: GitObjectID!) { enablePullRequestAutoMerge(input: {pullRequestId: $id, "
                 f"mergeMethod: {method.upper()}, expectedHeadOid: $head}}) {{ pullRequest {{ autoMergeRequest {{ enabledAt }} }} }} }}")
        out = self._gh(["graphql", "-f", f"query={query}", "-f", f"id={node}", "-f", f"head={head}"],
                       f"graphql arm #{number}", user=True)
        data = json.loads(out.decode("utf-8") or "null") or {}
        got = (((data.get("data") or {}).get("enablePullRequestAutoMerge") or {}).get("pullRequest") or {}).get(
            "autoMergeRequest")
        if not got:
            raise TaskError(f"GitHub did not arm auto-merge on #{number}")

    def merge(self, number: int, method: str, head: str) -> None:
        """Merges the pull request now as the user's own login with the repository's merge method, only while the head is still
        `head` (gh's --match-head-commit); raises on any gh error, so a refusal merges nothing."""
        stop_writes.check("github merge", repo=self.repo)
        if method not in ("merge", "squash", "rebase"):
            raise TaskError(f"merge method {method!r} is not merge, squash or rebase")
        out = self._call([str(int(number)), "--repo", self.repo, f"--{method}", "--match-head-commit", head],
                         user=True, sub=("pr", "merge"))
        if out.returncode != 0:
            detail = (out.stderr or b"").decode("utf-8", "replace").strip()[:300]
            raise TaskError(f"gh pr merge #{number} failed: {detail}")

    def armed_at(self, number: int) -> Optional[str]:
        """When GitHub says the pull request's standing auto-merge was enabled, or None when it names no time or no arm."""
        owner, _, name = self.repo.partition("/")
        query = ("query($owner: String!, $name: String!, $n: Int!) { repository(owner: $owner, name: $name) "
                 "{ pullRequest(number: $n) { autoMergeRequest { enabledAt } } } }")
        out = self._gh(["graphql", "-f", f"query={query}", "-f", f"owner={owner}", "-f", f"name={name}",
                        "-F", f"n={int(number)}"], f"graphql #{number} arm time")
        try:
            data = json.loads(out.decode("utf-8") or "null") or {}
            at = data["data"]["repository"]["pullRequest"]["autoMergeRequest"]["enabledAt"]
        except (ValueError, KeyError, TypeError):
            return None
        return at if isinstance(at, str) else None

    def review_threads(self, number: int) -> List[dict]:
        """Each review thread on the pull request: resolved or not, its path and line, and its first comment's author and
        body; a TaskError when GitHub's answer lacks the threads, so a caller never reads a failed read as none."""
        owner, _, name = self.repo.partition("/")
        out: List[dict] = []
        after: Optional[str] = None
        while True:
            page = self._threads_page(owner, name, int(number), after)
            out += [{"resolved": t.get("isResolved") is True, "path": t.get("path") or "", "line": t.get("line"),
                     "author": ((((t.get("comments") or {}).get("nodes") or [{}])[0].get("author") or {})
                                .get("login") or ""),
                     "body": (((t.get("comments") or {}).get("nodes") or [{}])[0].get("body") or "")}
                    for t in page["nodes"]]
            if not (page.get("pageInfo") or {}).get("hasNextPage"):
                return out
            after = page["pageInfo"]["endCursor"]

    def _threads_page(self, owner: str, name: str, number: int, after: Optional[str]) -> dict:
        query = ("query($owner: String!, $name: String!, $n: Int!, $after: String) { repository(owner: $owner, "
                 "name: $name) { pullRequest(number: $n) { reviewThreads(first: 100, after: $after) { pageInfo "
                 "{ hasNextPage endCursor } nodes { isResolved path line comments(first: 1) { nodes { author "
                 "{ login } body } } } } } } }")
        args = ["graphql", "-f", f"query={query}", "-f", f"owner={owner}", "-f", f"name={name}", "-F", f"n={number}"]
        out = self._gh(args + (["-f", f"after={after}"] if after else []), f"graphql #{number} review threads")
        try:
            page = json.loads(out.decode("utf-8") or "null")["data"]["repository"]["pullRequest"]["reviewThreads"]
            if not isinstance(page["nodes"], list):
                raise TypeError("no list of threads")
        except (ValueError, KeyError, TypeError) as exc:
            raise TaskError(f"GitHub gave no review threads for #{number}: {exc}") from None
        return page

    def reviews(self, number: int) -> List[dict]:
        """Every review on the pull request, as GitHub lists them."""
        out, page = [], 1
        while True:
            got = self._api(f"pulls/{number}/reviews?per_page=100&page={page}") or []
            out += got
            if len(got) < 100:
                return out
            page += 1

    def dismissals(self, number: int) -> Dict[int, dict]:
        """Each review dismissal on the pull request's timeline, by review id:
        the review's state, the message and dismissal_commit_id, the push
        that made it stale (None when a person dismissed it)."""
        out, page = {}, 1
        while True:
            got = self._api(f"issues/{number}/timeline?per_page=100&page={page}") or []
            out.update({int(e["dismissed_review"]["review_id"]): e["dismissed_review"]
                        for e in got if e.get("event") == "review_dismissed"})
            if len(got) < 100:
                return out
            page += 1

    def dismiss_review(self, number: int, review_id: int, message: str) -> None:
        self._api(f"pulls/{number}/reviews/{int(review_id)}/dismissals", "PUT",
                  {"message": message, "event": "DISMISS"})
