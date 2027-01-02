"""The dispatcher's GitHub reads and writes through gh; a write checks the prose rules of its text, then stop-writes."""

import contextlib
import json
import os
import re
import subprocess
import tempfile
from datetime import datetime
from pathlib import Path
from typing import Callable, Dict, Iterator, List, Optional, Tuple

from agent_tools import person_review, prose_tells
from tasks import dispatch_acts, dispatch_env, github_host, stop_writes

FIELDS = ("number,state,isDraft,headRefOid,headRefName,files,changedFiles,labels,body,autoMergeRequest,mergeable,"
          "reviewDecision,statusCheckRollup,author,mergeStateStatus,baseRefName")
FAILING = ("FAILURE", "TIMED_OUT", "STARTUP_FAILURE", "ERROR", "ACTION_REQUIRED")
PASSING = ("SUCCESS", "SKIPPED", "NEUTRAL")
STANDING = ("APPROVED", "CHANGES_REQUESTED", "DISMISSED")
PER_PAGE = 100
MAX_PAGES = 10
OPEN_LIMIT = 100
GH_TIMEOUT_S = 120
ZERO_TIME = "0001-"


class HubError(OSError):
    """GitHub could not be read or written; the message says what gh answered."""


class TextHeld(HubError):
    """Text the prose rules hit, held for a person: gh was not run, so nothing posted. A HubError, so every caller's
    path for a write that failed records it (a blocked job, a drop refused) instead of going on as if it posted."""

    def __init__(self, what: str, findings: List[Tuple[str, prose_tells.Finding]]):
        self.what, self.findings = what, list(findings)
        shown = "; ".join(f"{where} line {f.line} {f.rule}: {f.text.strip()[:80]}" for where, f in self.findings[:3])
        more = f"; {len(self.findings) - 3} more" if len(self.findings) > 3 else ""
        super().__init__(f"{what} held for a person, nothing posted: {len(self.findings)} text findings: {shown}{more}")


def _pull_text(what: str, title: Optional[str], body: str) -> None:
    """The message rules of a pull request's text over the title, if one, and the body (prose_tells.check_message);
    the title's Conventional Commits form is left to the pull request text check in CI."""
    found = [("title", f) for f in prose_tells.check_message(title, subject=False, git_comments=False)] if title else []
    found += [("body", f) for f in prose_tells.check_message(body, subject=False, git_comments=False)]
    if found:
        raise TextHeld(what, found)


def _comment_text(what: str, text: str) -> None:
    """The review rules over a comment (prose_tells.check_review)."""
    found = [("comment", f) for f in prose_tells.check_review(text)]
    if found:
        raise TextHeld(what, found)


def _run_key(check: object) -> Optional[Tuple[str, str]]:
    """(workflow name, check name) of a check run, None for a status context or a run with no name."""
    if not isinstance(check, dict) or check.get("__typename") == "StatusContext" or "context" in check:
        return None
    name = check.get("name")
    return (str(check.get("workflowName") or ""), name) if isinstance(name, str) and name else None


def _started(check: dict) -> Optional[datetime]:
    """When the run started, None when it has no readable time with a zone or GitHub's zero time for a queued run."""
    at = check.get("startedAt")
    if not isinstance(at, str) or not at or at.startswith(ZERO_TIME):
        return None
    try:
        when = datetime.fromisoformat(at.replace("Z", "+00:00"))
    except ValueError:
        return None
    return when if when.tzinfo else None


def latest_checks(rollup: List[dict]) -> List[dict]:
    """The rollup with each check's superseded runs left out: GitHub lists every run of a check at one head, so of the runs
    sharing a (workflowName, name) only the one that started last stands. Fail closed: a status context, a run with no
    name or no readable start time, and runs tied at the newest time are all kept, so an unsure entry still counts."""
    timed = [(check, key, _started(check) if key else None) for check, key in ((c, _run_key(c)) for c in rollup)]
    newest: Dict[Tuple[str, str], datetime] = {}
    for _, key, at in timed:
        if key and at and (key not in newest or at > newest[key]):
            newest[key] = at
    return [check for check, key, at in timed if not key or not at or at == newest[key]]


class Pull(dict):
    @property
    def checks(self) -> str:
        rollup = latest_checks(self["rollup"])
        if any((c.get("conclusion") or c.get("state")) in FAILING for c in rollup):
            return "red"
        if not rollup or any(c.get("status", "COMPLETED") != "COMPLETED" or (c.get("conclusion") or c.get("state"))
                             not in PASSING for c in rollup):
            return "pending"
        return "green"

    @property
    def running(self) -> bool:
        """Whether a check has not finished, so a failed one may not be all its run will fail."""
        return any(c.get("status", "COMPLETED") != "COMPLETED" or c.get("state") == "PENDING" for c in latest_checks(self["rollup"]))


def _armed_by(request: Optional[dict]) -> Optional[str]:
    who = (request or {}).get("enabledBy")
    return who.get("login") if isinstance(who, dict) else who


def _login(who: object) -> Optional[str]:
    login = who.get("login") if isinstance(who, dict) else None
    return login if isinstance(login, str) and login else None


def _number(entry: dict) -> int:
    number = entry["number"]
    if not isinstance(number, int) or isinstance(number, bool):
        raise TypeError("number")
    return number


def _pull(raw: dict) -> Pull:
    return Pull(number=raw["number"], state=raw["state"], draft=bool(raw.get("isDraft")), head=raw.get("headRefOid"),
                branch=raw.get("headRefName"), files=[f["path"] for f in raw.get("files") or []],
                labels=[lab["name"] for lab in raw.get("labels") or []], body=raw.get("body") or "",
                armed=bool(raw.get("autoMergeRequest")), armed_by=_armed_by(raw.get("autoMergeRequest")),
                armed_at=(raw.get("autoMergeRequest") or {}).get("enabledAt"), mergeable=raw.get("mergeable"),
                review=raw.get("reviewDecision") or "", rollup=raw.get("statusCheckRollup") or [], author=_login(raw.get("author")),
                merge_state=raw.get("mergeStateStatus") or "UNKNOWN", base=raw.get("baseRefName"))


class Hub:
    def __init__(self, repo: str, run: Callable = subprocess.run, acts: Optional[Path] = None,
                 host: str = github_host.DEFAULT_HOST):
        """acts is the dispatcher's state folder, where each pull request write is recorded (dispatch_acts); a write with
        none refuses, since GitHub would name the user's login for it and a reader would take it for a person's.
        host is the project's github_host: gh runs against it, on the user's login for it."""
        self.repo, self._run, self.acts, self.host = repo, run, acts, host
        # trap: the review account's token never reaches gh here, so every pull request write is the user's own login
        self._env = github_host.gh_env(host, {k: v for k, v in os.environ.items() if k not in dispatch_env.GH_TOKEN_VARS})
        if acts is not None:
            with contextlib.suppress(OSError):
                dispatch_acts.begin(acts)

    def _gh(self, *args: str) -> str:
        try:
            out = self._run(["gh", *args], capture_output=True, env=self._env, check=False, text=True, encoding="utf-8",
                            timeout=GH_TIMEOUT_S)
        except OSError as exc:
            raise HubError(f"gh could not run: {exc}") from None
        except subprocess.TimeoutExpired:
            raise HubError(f"gh {' '.join(args[:2])} gave no answer in {GH_TIMEOUT_S} s") from None
        if out.returncode != 0:
            raise HubError(f"gh {' '.join(args[:2])} failed: {(out.stderr or '').strip()[:300]}")
        return out.stdout or ""

    def _all_files(self, number: int, count: int, seen: List[str]) -> List[str]:
        """The changed files of a pull request whose `gh pr view` or `gh pr list` listed `seen` of the `count` it counts: those
        when they are all, else the paths `gh api --paginate` reads from the pull request's files. HubError when that list is
        still shorter than the count, unreadable, or gives a path twice, so a list that is not whole never reaches the safety
        globs or the overlap rule."""
        if len(seen) >= count:
            return seen
        what = f"gh api pulls/{number}/files"
        out = self._gh("api", "--paginate", f"repos/{self.repo}/pulls/{int(number)}/files?per_page={PER_PAGE}",
                       "--jq", ".[] | .filename | @json")
        try:
            paths = [json.loads(line) for line in out.splitlines() if line.strip()]
        except ValueError:
            paths = None
        if not isinstance(paths, list) or not all(isinstance(p, str) and p for p in paths) or len(set(paths)) != len(paths):
            raise HubError(f"{what}: unreadable answer (not a list of distinct paths): a person checks it")
        if len(paths) < count:
            raise HubError(f"{what}: {len(paths)} of {count} changed files listed, so the safety globs cannot read them all: "
                           "a person checks and arms it")
        return paths

    def view(self, number: int) -> Pull:
        """The pull request; its files past the 100 gh lists are read from the REST list (_all_files), and HubError when they
        stay fewer than it counts, since the safety globs read them all."""
        try:
            raw = json.loads(self._gh("pr", "view", str(number), "--repo", self.repo, "--json", FIELDS))
            pull = _pull(raw)
        except (ValueError, KeyError, TypeError) as exc:
            raise HubError(f"gh pr view {number}: unreadable answer ({type(exc).__name__})") from None
        count = raw.get("changedFiles")
        if not isinstance(count, int) or isinstance(count, bool):
            raise HubError(f"gh pr view {number}: {len(pull['files'])} of {count} changed files listed, so the safety globs "
                           "cannot read them all: a person checks and arms it")
        pull["files"] = self._all_files(number, count, pull["files"])
        return pull

    def state(self, number: int) -> str:
        """open, merged or closed: the pull request's state, lower case, with no file list read."""
        try:
            got = json.loads(self._gh("pr", "view", str(number), "--repo", self.repo, "--json", "state"))["state"]
        except (ValueError, KeyError, TypeError) as exc:
            raise HubError(f"gh pr view {number}: no state in the answer ({type(exc).__name__})") from None
        return str(got).lower()

    def merge_sha(self, number: int) -> str:
        """The commit a merged pull request landed as."""
        try:
            sha = json.loads(self._gh("pr", "view", str(number), "--repo", self.repo, "--json", "mergeCommit"))["mergeCommit"]["oid"]
        except (ValueError, KeyError, TypeError) as exc:
            raise HubError(f"gh pr view {number}: no merge commit in the answer ({type(exc).__name__})") from None
        if not isinstance(sha, str) or not sha:
            raise HubError(f"gh pr view {number}: no merge commit in the answer")
        return sha

    def _listed(self, what: str, *args: str) -> List[dict]:
        """gh's answer as a list of objects; HubError for an empty answer, other JSON or an entry that is not an object, since
        each would read as no entry at all."""
        try:
            listed = json.loads(self._gh(*args))
        except ValueError:
            listed = None
        if not isinstance(listed, list) or not all(isinstance(e, dict) for e in listed):
            raise HubError(f"{what}: unreadable answer (not a list of objects): a person checks it")
        return listed

    def _pages(self, what: str, path: str) -> List[dict]:
        """Every entry of a paged REST list, page by page until a short page; HubError past MAX_PAGES, where the newest would be cut."""
        found: List[dict] = []
        for page in range(1, MAX_PAGES + 1):
            listed = self._listed(what, "api", "-X", "GET", f"{path}?per_page={PER_PAGE}&page={page}")
            found.extend(listed)
            if len(listed) < PER_PAGE:
                return found
        raise HubError(f"{what}: more than {MAX_PAGES * PER_PAGE} entries, so the newest may be unread: a person checks it")

    def for_branch(self, branch: str) -> List[int]:
        """The numbers of the open pull requests whose head is the branch."""
        listed = self._listed("gh pr list", "pr", "list", "--repo", self.repo, "--head", branch, "--state", "open", "--json", "number")
        try:
            return [_number(p) for p in listed]
        except (KeyError, TypeError) as exc:
            raise HubError(f"gh pr list: unreadable answer ({type(exc).__name__})") from None

    def open_pulls(self, base: Optional[str] = None) -> List[dict]:
        """Every open pull request, into the base branch when one is given, as its number, branch and changed files; HubError
        when the list reaches its limit, since the rest would read as none."""
        scope = ("--base", base) if base else ()
        listed = self._listed("gh pr list", "pr", "list", "--repo", self.repo, *scope, "--state", "open", "--limit", str(OPEN_LIMIT),
                              "--json", "number,headRefName,files,changedFiles")
        if len(listed) >= OPEN_LIMIT:
            raise HubError(f"gh pr list: {len(listed)} open pull requests reach the limit {OPEN_LIMIT}, so some may be unread: "
                           "close some or a person checks")
        for p in listed:
            count, seen = p.get("changedFiles"), p.get("files")
            if not isinstance(count, int) or isinstance(count, bool) or not isinstance(seen, list):
                raise HubError(f"gh pr list: pull request {p.get('number')} lists {len(seen) if isinstance(seen, list) else 0} of "
                               f"{count} changed files, so its files cannot all be read: a person checks")
        try:
            found = [{"number": _number(p), "branch": p.get("headRefName") or "", "files": [f["path"] for f in p["files"]]}
                     for p in listed]
        except (KeyError, TypeError) as exc:
            raise HubError(f"gh pr list: unreadable answer ({type(exc).__name__})") from None
        for entry, p in zip(found, listed):
            entry["files"] = self._all_files(entry["number"], p["changedFiles"], entry["files"])
        return found

    def own(self) -> List[dict]:
        """The pull request actions on record in the state folder (dispatch_acts); HubError when they cannot be read, since a
        lost record would read an action of the dispatcher's as a person's."""
        if self.acts is None:
            raise HubError("no dispatcher state folder is set, so its own pull request actions cannot be told from a person's")
        try:
            return dispatch_acts.read(self.acts)
        except FileNotFoundError:
            raise HubError(f"the dispatcher's action record {dispatch_acts.path(self.acts)} is missing, so its own pull request "
                           "actions cannot be told from a person's") from None
        except OSError as exc:
            raise HubError(f"the dispatcher's action record: {exc}") from None

    def _can_note(self, action: str) -> None:
        if self.acts is None:
            raise HubError(f"dispatch {action}: no dispatcher state folder is set to record it in, so it is not taken")

    def _note(self, number: int, action: str, head: Optional[str] = None, ref: Optional[str] = None,
              at: Optional[str] = None) -> str:
        self._can_note(action)
        try:
            return dispatch_acts.record(self.acts, number, head, action, ref=ref, at=at)
        except OSError as exc:
            raise HubError(f"dispatch {action} on #{number}: the dispatcher's action record could not be written: {exc}") from None

    def readied_by(self, number: int) -> List[Tuple[str, Optional[str]]]:
        """(login, time) for each mark of the pull request ready for review, oldest event first. HubError for a ready event
        with no actor login, since it would read as no one readying it."""
        what = f"gh api issues/{number}/events"
        found = []
        for event in self._pages(what, f"repos/{self.repo}/issues/{int(number)}/events"):
            if event.get("event") != "ready_for_review":
                continue
            login = _login(event.get("actor"))
            if not login:
                raise HubError(f"{what}: a ready_for_review event names no actor login: a person checks it")
            at = event.get("created_at")
            found.append((login, at if isinstance(at, str) else None))
        return found

    def person_reviews(self, number: int, login: str, head: str) -> List[dict]:
        """The login's reviews at the head that comment or ask for changes, each with its inline comments."""
        base = f"repos/{self.repo}/pulls/{int(number)}"
        reviews = self._pages(f"gh api pulls/{number}/reviews", f"{base}/reviews")
        if not person_review.at_head(reviews, [], login, head):
            return []
        return person_review.at_head(reviews, self._pages(f"gh api pulls/{number}/comments", f"{base}/comments"), login, head)

    def change_heads(self, number: int) -> List[str]:
        """The head each reviewer's standing request for changes was made at: a reviewer's newest approval, request or dismissal
        decides, a comment does not. HubError for a standing review with no reviewer login or a request with no head, since either
        would read as no request at the head."""
        what = f"gh api pulls/{number}/reviews"
        latest = {}
        for r in self._pages(what, f"repos/{self.repo}/pulls/{int(number)}/reviews"):
            if r.get("state") not in STANDING:
                continue
            who = (r.get("user") if isinstance(r.get("user"), dict) else {}).get("login")
            if not isinstance(who, str) or not who:
                raise HubError(f"{what}: a {r['state']} review names no reviewer login: a person checks it")
            latest[who] = r
        heads = [r.get("commit_id") for r in latest.values() if r["state"] == "CHANGES_REQUESTED"]
        if not all(isinstance(h, str) and h for h in heads):
            raise HubError(f"{what}: a request for changes names no head commit: a person checks it")
        return heads

    def commits(self, number: int) -> List[Tuple[str, str]]:
        """The pull request's commits as (sha, committed date), oldest first."""
        try:
            raw = json.loads(self._gh("pr", "view", str(number), "--repo", self.repo, "--json", "commits"))
            return [(c["oid"], c["committedDate"]) for c in raw["commits"]]
        except (ValueError, KeyError, TypeError) as exc:
            raise HubError(f"gh pr view {number}: unreadable answer ({type(exc).__name__})") from None

    def _auto(self, number: int) -> Tuple[bool, Optional[str]]:
        """Whether GitHub shows the pull request's auto-merge armed, and its arm time; HubError when it cannot be read or
        names an armed request with no readable time."""
        try:
            request = json.loads(self._gh("pr", "view", str(number), "--repo", self.repo, "--json", "autoMergeRequest"))[
                "autoMergeRequest"]
        except (ValueError, KeyError, TypeError) as exc:
            raise HubError(f"gh pr view {number}: unreadable auto-merge answer ({type(exc).__name__})") from None
        if not request:
            return False, None
        at = request.get("enabledAt") if isinstance(request, dict) else None
        if not isinstance(at, str) or dispatch_acts._at(at) is None:
            raise HubError(f"gh pr view {number}: auto-merge is armed with no readable arm time")
        return True, at

    def arm(self, number: int, method: str = "merge", head: Optional[str] = None) -> None:
        """Arms auto-merge, at the checked head when one is given (--match-head-commit, so a push after the check is not
        merged unread), recorded first, so an arm that lands while its record is lost cannot happen, then reads GitHub's
        arm time back onto a confirm line, which is what makes the arm the dispatcher's. When gh fails, the read-back
        decides: not armed is recorded void, armed is confirmed, and an unreadable state leaves the arm live and
        unconfirmed, which reads as unknown."""
        stop_writes.check("dispatch arm", repo=self.repo)
        with self._pr_lock(number, dispatch_acts.ARM):
            mark = self._note(number, dispatch_acts.ARM, head)
            try:
                self._gh("pr", "merge", str(number), "--repo", self.repo, "--auto", f"--{method}",
                         *(("--match-head-commit", head) if head else ()))
            except HubError:
                with contextlib.suppress(HubError):
                    armed, at = self._auto(number)
                    self._note(number, dispatch_acts.CONFIRM if armed else dispatch_acts.VOID, head, mark, at)
                raise
            with contextlib.suppress(HubError):
                armed, at = self._auto(number)
                if armed:
                    self._note(number, dispatch_acts.CONFIRM, head, mark, at)

    @contextlib.contextmanager
    def _pr_lock(self, number: int, action: str) -> Iterator[None]:
        """The pull request's lock across an arm or disarm and its read-back; HubError, and no action, when another
        dispatcher process holds it past dispatch_acts.ARM_LOCK_WAIT_S."""
        self._can_note(action)
        with contextlib.ExitStack() as stack:
            try:
                stack.enter_context(dispatch_acts.arm_lock(self.acts, number))
            except OSError as exc:
                raise HubError(f"dispatch {action} on #{number}: its pull request lock was not taken within "
                               f"{dispatch_acts.ARM_LOCK_WAIT_S:.0f} s, so it is not taken: {exc}") from None
            yield

    def _last_arm(self, number: int) -> Tuple[Optional[str], Optional[str]]:
        try:
            arms = dispatch_acts.live_arms(self.own(), number)
        except HubError:
            return None, None
        return (arms[-1].get("id"), arms[-1].get("head")) if arms else (None, None)

    def disarm(self, number: int) -> None:
        """Turns auto-merge off, recorded once gh says it did and naming the recorded arm it ends, so a failed disarm leaves the
        arm on record as the dispatcher's and a disarm line naming no arm ends none."""
        stop_writes.check("dispatch disarm", repo=self.repo)
        with self._pr_lock(number, dispatch_acts.DISARM):
            ref, head = self._last_arm(number)
            self._gh("pr", "merge", str(number), "--repo", self.repo, "--disable-auto")
            self._note(number, dispatch_acts.DISARM, head, ref)

    def draft(self, number: int) -> None:
        """Turns the pull request back to a draft, recorded as an edit once gh says it did."""
        stop_writes.check("dispatch draft", repo=self.repo)
        self._can_note(dispatch_acts.EDIT)
        self._gh("pr", "ready", str(number), "--repo", self.repo, "--undo")
        self._note(number, dispatch_acts.EDIT)

    def _with_body(self, text: str, *args: str) -> str:
        with tempfile.TemporaryDirectory() as folder:
            path = os.path.join(folder, "body.md")
            with open(path, "w", encoding="utf-8", newline="\n") as out:
                out.write(text)
            return self._gh(*args, "--body-file", path)

    def create(self, branch: str, title: str, body: str, base: str, labels: List[str]) -> int:
        """A draft pull request for the branch with the labels; its number. A title or body the rules hit raises TextHeld."""
        _pull_text(f"the pull request for {branch}", title, body)
        stop_writes.check("dispatch create", repo=self.repo)
        self._can_note(dispatch_acts.CREATE)
        extra = [a for label in labels for a in ("--label", label)]
        out = self._with_body(body, "pr", "create", "--repo", self.repo, "--head", branch, "--base", base,
                              "--title", title, "--draft", *extra)
        found = re.search(r"/pull/(\d+)", out)
        if not found:
            raise HubError(f"gh pr create: no pull request number in the answer: {out.strip()[:200]}")
        self._note(int(found.group(1)), dispatch_acts.CREATE)
        return int(found.group(1))

    def close(self, number: int, comment: str) -> None:
        """Closes the pull request with the comment; a comment the rules hit raises TextHeld and leaves it open."""
        _comment_text(f"the comment closing #{number}", comment)
        stop_writes.check("dispatch close", repo=self.repo)
        self._can_note(dispatch_acts.CLOSE)
        self._gh("pr", "close", str(number), "--repo", self.repo, "--comment", comment)
        self._note(number, dispatch_acts.CLOSE)

    def label(self, number: int, name: str) -> None:
        stop_writes.check("dispatch label", repo=self.repo)
        self._can_note(dispatch_acts.LABEL)
        self._gh("pr", "edit", str(number), "--repo", self.repo, "--add-label", name)
        self._note(number, dispatch_acts.LABEL)

    def edit_text(self, number: int, title: str, body: str) -> None:
        """Writes the pull request's title and body; text the rules hit raises TextHeld and the old text stays."""
        _pull_text(f"the text of #{number}", title, body)
        stop_writes.check("dispatch edit text", repo=self.repo)
        self._can_note(dispatch_acts.EDIT)
        self._with_body(body, "pr", "edit", str(number), "--repo", self.repo, "--title", title)
        self._note(number, dispatch_acts.EDIT)

    def set_base(self, number: int, base: str) -> None:
        """Retargets the pull request at `base`."""
        stop_writes.check("dispatch set base", repo=self.repo)
        self._can_note(dispatch_acts.EDIT)
        self._gh("pr", "edit", str(number), "--repo", self.repo, "--base", base)
        self._note(number, dispatch_acts.EDIT)

    def issue(self, number: int) -> dict:
        """The issue's state (lower case), label names, title and body. The text is an outsider's: a caller compares it and
        never prints, stores or passes it on (issue_intake)."""
        try:
            got = json.loads(self._gh("issue", "view", str(number), "--repo", self.repo, "--json", "state,labels,title,body"))
            return {"state": str(got["state"]).lower(), "labels": [str(lb["name"]) for lb in got["labels"]],
                    "title": str(got.get("title") or ""), "body": str(got.get("body") or "")}
        except (ValueError, KeyError, TypeError) as exc:
            raise HubError(f"gh issue view {number}: unreadable answer ({type(exc).__name__})") from None

    def comment_issue(self, number: int, text: str) -> None:
        """One comment on the issue; a comment the rules hit raises TextHeld and posts nothing."""
        _comment_text(f"the comment on issue #{number}", text)
        stop_writes.check("issue comment", repo=self.repo)
        self._with_body(text, "issue", "comment", str(number), "--repo", self.repo)

    def close_issue(self, number: int, text: str) -> None:
        """Closes the issue as done with the comment; a comment the rules hit raises TextHeld and leaves it open."""
        _comment_text(f"the comment closing issue #{number}", text)
        stop_writes.check("issue close", repo=self.repo)
        self._gh("issue", "close", str(number), "--repo", self.repo, "--reason", "completed", "--comment", text)

    def edit_body(self, number: int, body: str) -> None:
        """Writes the pull request's body; a body the rules hit raises TextHeld and the old body stays."""
        _pull_text(f"the body of #{number}", None, body)
        stop_writes.check("dispatch edit body", repo=self.repo)
        self._can_note(dispatch_acts.EDIT)
        self._with_body(body, "pr", "edit", str(number), "--repo", self.repo)
        self._note(number, dispatch_acts.EDIT)
