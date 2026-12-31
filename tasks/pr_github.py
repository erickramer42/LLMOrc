"""GitHub through gh with the reviewing account's token: pull requests, checks, reviews and workflow runs (ADR-0013)."""

import json
import os
import re
import subprocess
import time
from collections import Counter
from typing import Dict, Iterable, List, NamedTuple, Optional, Tuple
from urllib.parse import quote

from tasks import github_host, pr_intent, stop_writes
from tasks.board import TaskError

TOKEN_VAR = "LLMORC_GH_TOKEN"
USER_DROPS = ("GH_TOKEN", "GITHUB_TOKEN", TOKEN_VAR)
JOB_VAR = "LLMORCH_JOB_DENY_FILE"
GH_TIMEOUT_S = 120.0
GH_BACKOFF_S = 300.0
RATE_LIMITED = re.compile(r"rate limit|HTTP 429\b", re.IGNORECASE)
PASSED_CHECKS = {"success", "neutral", "skipped"}
PULL_REQUEST_EVENTS = ("pull_request", "pull_request_target")


class Checks(NamedTuple):
    passed: List[str]
    pending: List[str]
    failed: List[str]
    excused: List[str]

    @property
    def green(self) -> bool:
        return bool(self.passed) and not self.pending and not self.failed

    def passed_text(self) -> str:
        """A green head's checks line: the count passed, and by name only
        those excused, which did not pass (ADR-0036)."""
        n = len(self.passed)
        out = f"every check at this head passed ({n} check{'s' * (n != 1)})"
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


def _pull(data: dict) -> dict:
    return {"number": data.get("number"), "state": data["state"], "draft": bool(data.get("draft")),
            "merged": bool(data.get("merged_at")), "merge_sha": data.get("merge_commit_sha"),
            "head": data["head"]["sha"], "branch": data["head"].get("ref"),
            "head_repo": ((data["head"].get("repo") or {}).get("full_name") or ""), "base": data["base"]["sha"],
            "base_ref": data["base"].get("ref"),
            "labels": [label["name"] for label in data.get("labels") or []],
            "auto_merge": bool(data.get("auto_merge")),
            "armed_by": ((data.get("auto_merge") or {}).get("enabled_by") or {}).get("login"),
            "author": (data.get("user") or {}).get("login"),
            "intent": pr_intent.design_intent(data.get("body")), "body": data.get("body") or ""}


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


def pull_request_runs(workflow_runs: List[dict]) -> Tuple[List[dict], set]:
    """The workflow runs that decide a pull request's head, and the suites left out: where a
    workflow has a run of the pull request's own events, only those; a workflow with none
    keeps every run it has."""
    own = {wr.get("workflow_id") for wr in workflow_runs if wr.get("event") in PULL_REQUEST_EVENTS}
    kept = [wr for wr in workflow_runs
            if wr.get("workflow_id") not in own or wr.get("event") in PULL_REQUEST_EVENTS]
    return kept, {wr.get("check_suite_id") for wr in workflow_runs if wr not in kept} - {None}


def newest_workflow_runs(workflow_runs: List[dict]) -> Dict[object, dict]:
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
        if self._down and time.monotonic() < self._down[1]:
            raise TaskError(f"gh api {what} not run: {self._down[0]}; a later pass asks again")
        env = github_host.gh_env(self.host, {k: v for k, v in os.environ.items() if k not in USER_DROPS},
                                 self._token if self._token is not None and not user else None)
        try:
            out = self._run(["gh", *sub, *args], input=data, capture_output=True, env=env,
                            check=False, timeout=GH_TIMEOUT_S)
        except subprocess.TimeoutExpired:
            self._down = (f"gh timed out after {GH_TIMEOUT_S:g} s", time.monotonic() + GH_BACKOFF_S)
            raise TaskError(f"gh api {what} timed out after {GH_TIMEOUT_S:g} s") from None
        except OSError as exc:
            raise TaskError(f"gh could not run: {exc}") from None
        err = getattr(out, "stderr", None) or b""
        if out.returncode != 0 and RATE_LIMITED.search(err.decode("utf-8", "replace")
                                                       if isinstance(err, bytes) else str(err)):
            self._down = ("GitHub refused a call for a rate limit", time.monotonic() + GH_BACKOFF_S)
        return out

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

    def checks(self, commit: str, unrun_cancels: Iterable[str] = ()) -> Checks:
        """The commit's statuses and check runs, each "name=state". A canceled
        Actions run whose name starts with one of unrun_cancels is excused when
        its job had no runner and ran no step."""
        out = Checks([], [], [], [])
        for st in self._listed(f"commits/{commit}/status?", "statuses", f"statuses of {commit[:12]}"):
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
