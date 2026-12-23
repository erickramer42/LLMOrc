"""The dispatcher's reads and writes of GitHub through the gh command line; each write checks the stop-writes switch first."""

import json
import os
import re
import subprocess
import tempfile
from typing import Callable, List, Optional, Tuple

from agent_tools import person_review
from tasks import stop_writes
from tasks.pr_github import TOKEN_VAR

FIELDS = ("number,state,isDraft,headRefOid,headRefName,files,changedFiles,labels,body,autoMergeRequest,mergeable,"
          "reviewDecision,statusCheckRollup")
FAILING = ("FAILURE", "TIMED_OUT", "STARTUP_FAILURE", "ERROR", "ACTION_REQUIRED")
PASSING = ("SUCCESS", "SKIPPED", "NEUTRAL")
STANDING = ("APPROVED", "CHANGES_REQUESTED", "DISMISSED")


class HubError(OSError):
    """GitHub could not be read or written; the message says what gh answered."""


class Pull(dict):
    @property
    def checks(self) -> str:
        rollup = self["rollup"]
        if any((c.get("conclusion") or c.get("state")) in FAILING for c in rollup):
            return "red"
        if not rollup or any(c.get("status", "COMPLETED") != "COMPLETED" or (c.get("conclusion") or c.get("state"))
                             not in PASSING for c in rollup):
            return "pending"
        return "green"

    @property
    def running(self) -> bool:
        """Whether a check has not finished, so a failed one may not be all its run will fail."""
        return any(c.get("status", "COMPLETED") != "COMPLETED" or c.get("state") == "PENDING" for c in self["rollup"])


def _armed_by(request: Optional[dict]) -> Optional[str]:
    who = (request or {}).get("enabledBy")
    return who.get("login") if isinstance(who, dict) else who


def _pull(raw: dict) -> Pull:
    return Pull(number=raw["number"], state=raw["state"], draft=bool(raw.get("isDraft")), head=raw.get("headRefOid"),
                branch=raw.get("headRefName"), files=[f["path"] for f in raw.get("files") or []],
                labels=[lab["name"] for lab in raw.get("labels") or []], body=raw.get("body") or "",
                armed=bool(raw.get("autoMergeRequest")), armed_by=_armed_by(raw.get("autoMergeRequest")), mergeable=raw.get("mergeable"),
                review=raw.get("reviewDecision") or "", rollup=raw.get("statusCheckRollup") or [])


class Hub:
    def __init__(self, repo: str, run: Callable = subprocess.run, token: Optional[str] = None):
        self.repo, self._run = repo, run
        self._env = {k: v for k, v in os.environ.items() if k != "GITHUB_TOKEN"}
        token = os.environ.get(TOKEN_VAR, "") if token is None else token
        if token.strip():
            self._env["GH_TOKEN"] = token

    def _gh(self, *args: str) -> str:
        try:
            out = self._run(["gh", *args], capture_output=True, env=self._env, check=False, text=True, encoding="utf-8")
        except OSError as exc:
            raise HubError(f"gh could not run: {exc}") from None
        if out.returncode != 0:
            raise HubError(f"gh {' '.join(args[:2])} failed: {(out.stderr or '').strip()[:300]}")
        return out.stdout or ""

    def view(self, number: int) -> Pull:
        """The pull request; HubError when gh shows fewer changed files than it counts, since the safety globs read them all."""
        try:
            raw = json.loads(self._gh("pr", "view", str(number), "--repo", self.repo, "--json", FIELDS))
            pull = _pull(raw)
        except (ValueError, KeyError, TypeError) as exc:
            raise HubError(f"gh pr view {number}: unreadable answer ({type(exc).__name__})") from None
        count = raw.get("changedFiles")
        if not isinstance(count, int) or len(pull["files"]) < count:
            raise HubError(f"gh pr view {number}: {len(pull['files'])} of {count} changed files listed, so the safety globs "
                           "cannot read them all: a person checks and arms it")
        return pull

    def merge_sha(self, number: int) -> str:
        """The commit a merged pull request landed as."""
        try:
            sha = json.loads(self._gh("pr", "view", str(number), "--repo", self.repo, "--json", "mergeCommit"))["mergeCommit"]["oid"]
        except (ValueError, KeyError, TypeError) as exc:
            raise HubError(f"gh pr view {number}: no merge commit in the answer ({type(exc).__name__})") from None
        if not isinstance(sha, str) or not sha:
            raise HubError(f"gh pr view {number}: no merge commit in the answer")
        return sha

    def for_branch(self, branch: str) -> List[int]:
        """The numbers of the open pull requests whose head is the branch."""
        try:
            listed = json.loads(self._gh("pr", "list", "--repo", self.repo, "--head", branch, "--state", "open",
                                         "--json", "number") or "[]")
            return [p["number"] for p in listed]
        except (ValueError, KeyError, TypeError) as exc:
            raise HubError(f"gh pr list: unreadable answer ({type(exc).__name__})") from None

    def open_pulls(self) -> List[dict]:
        """Every open pull request as its number, branch and changed files."""
        try:
            listed = json.loads(self._gh("pr", "list", "--repo", self.repo, "--state", "open", "--limit", "100",
                                         "--json", "number,headRefName,files") or "[]")
            return [{"number": p["number"], "branch": p.get("headRefName") or "", "files": [f["path"] for f in p.get("files") or []]}
                    for p in listed]
        except (ValueError, KeyError, TypeError) as exc:
            raise HubError(f"gh pr list: unreadable answer ({type(exc).__name__})") from None

    def person_reviews(self, number: int, login: str, head: str) -> List[dict]:
        """The login's reviews at the head that comment or ask for changes, each with its inline comments."""
        base = f"repos/{self.repo}/pulls/{int(number)}"
        try:
            reviews = json.loads(self._gh("api", "-X", "GET", f"{base}/reviews?per_page=100") or "[]")
            if not person_review.at_head(reviews, [], login, head):
                return []
            return person_review.at_head(reviews, json.loads(self._gh("api", "-X", "GET", f"{base}/comments?per_page=100") or "[]"),
                                         login, head)
        except (ValueError, TypeError, AttributeError) as exc:
            raise HubError(f"gh api pulls/{number}/reviews: unreadable answer ({type(exc).__name__})") from None

    def change_heads(self, number: int) -> List[str]:
        """The head each reviewer's standing request for changes was made at: a reviewer's newest approval, request or dismissal decides, a comment does not."""
        try:
            reviews = json.loads(self._gh("api", "-X", "GET", f"repos/{self.repo}/pulls/{int(number)}/reviews?per_page=100") or "[]")
            latest = {(r.get("user") or {}).get("login"): r for r in reviews if r.get("state") in STANDING}
            return [r.get("commit_id") or "" for r in latest.values() if r["state"] == "CHANGES_REQUESTED"]
        except (ValueError, TypeError, AttributeError) as exc:
            raise HubError(f"gh api pulls/{number}/reviews: unreadable answer ({type(exc).__name__})") from None

    def commits(self, number: int) -> List[Tuple[str, str]]:
        """The pull request's commits as (sha, committed date), oldest first."""
        try:
            raw = json.loads(self._gh("pr", "view", str(number), "--repo", self.repo, "--json", "commits"))
            return [(c["oid"], c["committedDate"]) for c in raw["commits"]]
        except (ValueError, KeyError, TypeError) as exc:
            raise HubError(f"gh pr view {number}: unreadable answer ({type(exc).__name__})") from None

    def arm(self, number: int, method: str = "merge") -> None:
        stop_writes.check("dispatch arm", repo=self.repo)
        self._gh("pr", "merge", str(number), "--repo", self.repo, "--auto", f"--{method}")

    def disarm(self, number: int) -> None:
        stop_writes.check("dispatch disarm", repo=self.repo)
        self._gh("pr", "merge", str(number), "--repo", self.repo, "--disable-auto")

    def _with_body(self, text: str, *args: str) -> str:
        with tempfile.TemporaryDirectory() as folder:
            path = os.path.join(folder, "body.md")
            with open(path, "w", encoding="utf-8", newline="\n") as out:
                out.write(text)
            return self._gh(*args, "--body-file", path)

    def create(self, branch: str, title: str, body: str, base: str, labels: List[str]) -> int:
        """A draft pull request for the branch with the labels; its number."""
        stop_writes.check("dispatch create", repo=self.repo)
        extra = [a for label in labels for a in ("--label", label)]
        out = self._with_body(body, "pr", "create", "--repo", self.repo, "--head", branch, "--base", base,
                              "--title", title, "--draft", *extra)
        found = re.search(r"/pull/(\d+)", out)
        if not found:
            raise HubError(f"gh pr create: no pull request number in the answer: {out.strip()[:200]}")
        return int(found.group(1))

    def close(self, number: int, comment: str) -> None:
        stop_writes.check("dispatch close", repo=self.repo)
        self._gh("pr", "close", str(number), "--repo", self.repo, "--comment", comment)

    def label(self, number: int, name: str) -> None:
        stop_writes.check("dispatch label", repo=self.repo)
        self._gh("pr", "edit", str(number), "--repo", self.repo, "--add-label", name)

    def edit_body(self, number: int, body: str) -> None:
        stop_writes.check("dispatch edit body", repo=self.repo)
        self._with_body(body, "pr", "edit", str(number), "--repo", self.repo)
