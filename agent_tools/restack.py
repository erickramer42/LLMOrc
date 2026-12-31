"""A stacked branch replayed onto its target without the commits a squash merge already put there; git objects only, no checkout, and a ref only when --apply pushes a fresh name (ADR-0061)."""

import os
import subprocess
from dataclasses import dataclass, field

from agent_tools import ci, conflicts, prose_tells
from agent_tools.logtext import shorten
from tasks import github_host, stop_writes

MAX_COMMITS = 100
MAX_TARGET = 500
MAX_PATHS = 200
SHOWN = 30
SUFFIX = "-restack"
PROTECTED = frozenset({"main", "master"})
KEEP, DROP, EMPTY = "keep", "drop", "empty"


class RestackError(Exception):
    """A branch, target or name that cannot be used; the message says why and what to pass."""


@dataclass
class Commit:
    sha: str
    subject: str
    state: str = KEEP
    why: str = ""
    new: str = ""


@dataclass
class Plan:
    branch: str
    onto: str
    head: str
    onto_sha: str
    base: str
    name: str
    commits: list = field(default_factory=list)
    merges: list = field(default_factory=list)
    squash: Commit | None = None
    old: dict | None = None
    stopped: Commit | None = None
    files: list = field(default_factory=list)
    tip: str = ""
    pushed: str = ""
    opened: str = ""
    opened_error: str = ""

    def kept(self) -> list:
        return [c for c in self.commits if c.state == KEEP]


def _git(repo: str, args: list, ok=(0,), data: bytes | None = None, env: dict | None = None) -> bytes:
    try:
        out = subprocess.run(["git", "--no-optional-locks", "-c", "core.quotepath=false", "-C", repo, *args],
                             input=data, capture_output=True, check=False, env=env)
    except OSError as exc:
        raise RestackError(f"git could not run: {exc}") from None
    if out.returncode not in ok:
        detail = out.stderr.decode("utf-8", "replace").strip()
        raise RestackError(f"git {args[0]} failed" + (f": {shorten(detail, 300)}" if detail else ""))
    return out.stdout


def _text(repo: str, args: list, ok=(0,)) -> str:
    return _git(repo, args, ok).decode("utf-8", "replace").strip()


def _remote_ref(repo: str, remote: str, ref: str) -> str:
    listed = _text(repo, ["ls-remote", remote, ref])
    return listed.split("\t", 1)[0].strip() if "\t" in listed else ""


def _has(repo: str, sha: str) -> bool:
    return subprocess.run(["git", "-C", repo, "cat-file", "-e", f"{sha}^{{commit}}"],
                          capture_output=True, check=False).returncode == 0


def sides(repo: str, branch: str, onto: str, remote: str) -> tuple:
    """(head, onto) commit ids: the remote's branch (else a local one) and the remote's onto
    branch, fetched without writing FETCH_HEAD or any ref when the clone lacks them."""
    onto_sha = _remote_ref(repo, remote, f"refs/heads/{onto}")
    if not onto_sha:
        raise RestackError(f"{remote} has no branch {onto}: pass --onto <a pushed branch>")
    head = _remote_ref(repo, remote, f"refs/heads/{branch}")
    if not head:
        head = _text(repo, ["rev-parse", "--verify", "--quiet", f"refs/heads/{branch}^{{commit}}"], ok=(0, 1))
    if not head:
        raise RestackError(f"{branch} is neither pushed to {remote} nor a local branch: pass the branch's name")
    need = [r for r, sha in ((f"refs/heads/{branch}", head), (f"refs/heads/{onto}", onto_sha))
            if not _has(repo, sha)]
    if need:
        _git(repo, ["fetch", "--quiet", "--no-tags", "--no-write-fetch-head", remote, *need], ok=(0, 1))
    if not _has(repo, head) or not _has(repo, onto_sha):
        raise RestackError(f"cannot read {branch} or {onto}; if {branch} is local only, push it first")
    return head, onto_sha


def check_name(repo: str, name: str, onto: str, branch: str, remote: str) -> None:
    if name in PROTECTED or name in (onto, branch):
        raise RestackError(f"--name {name} is the branch or the target itself: pass a fresh name")
    if subprocess.run(["git", "check-ref-format", "--branch", name], capture_output=True,
                      check=False).returncode != 0:
        raise RestackError(f"--name {name} is not a branch name: pass another")
    if _remote_ref(repo, remote, f"refs/heads/{name}"):
        raise RestackError(f"{remote} already has {name}: pass --name <a fresh name>")


def stack(repo: str, head: str, onto_sha: str) -> tuple:
    """(base, own commits oldest first, merge commits skipped) of the branch since it left the target."""
    base = _text(repo, ["merge-base", head, onto_sha], ok=(0, 1))
    if not base:
        raise RestackError("the branch and the target share no history")
    order = _text(repo, ["rev-list", "--reverse", "--topo-order", f"{base}..{head}"]).split()
    if len(order) > MAX_COMMITS:
        raise RestackError(f"{len(order)} commits on the branch since {base[:8]}, over {MAX_COMMITS}: restack by hand")
    merges = set(_text(repo, ["rev-list", "--merges", f"{base}..{head}"]).split())
    subjects = {}
    if order:
        for line in _text(repo, ["log", "--no-walk=unsorted", "--format=%H %s", *order]).splitlines():
            sha, _, subject = line.partition(" ")
            subjects[sha] = subject
    commits = [Commit(s, subjects.get(s, "")) for s in order if s not in merges]
    return base, commits, [Commit(s, subjects.get(s, ""), DROP, "merge commit, not replayed")
                           for s in order if s in merges]


def _patch_id(repo: str, diff: bytes) -> str:
    if not diff.strip():
        return ""
    out = _git(repo, ["patch-id", "--stable"], data=diff).decode().strip()
    return out.split()[0] if out else ""


def _target_commits(repo: str, base: str, onto_sha: str) -> list:
    """(sha, subject, changed paths) of the target's commits since the base, newest first."""
    raw = _git(repo, ["log", "--no-merges", "-n", str(MAX_TARGET), "--format=%x01%H %s", "--name-only",
                      f"{base}..{onto_sha}"]).decode("utf-8", "replace")
    out = []
    for chunk in raw.split("\x01")[1:]:
        head, _, rest = chunk.partition("\n")
        sha, _, subject = head.partition(" ")
        out.append((sha, subject, frozenset(p for p in rest.split("\n") if p)))
    return out


def _entries(repo: str, rev: str, paths: list) -> dict:
    raw = _git(repo, ["ls-tree", "-r", "-z", rev, "--", *paths]).decode("utf-8", "replace")
    return {item.split("\t", 1)[1]: item.split("\t", 1)[0].split()[0:3:2] for item in raw.split("\0") if "\t" in item}


def _target_patch_ids(repo: str, base: str, onto_sha: str) -> dict:
    log = _git(repo, ["log", "-p", "--no-merges", "--no-textconv", "-n", str(MAX_TARGET), f"{base}..{onto_sha}"])
    out = _git(repo, ["patch-id", "--stable"], data=log).decode()
    return {line.split()[0]: line.split()[1] for line in out.splitlines() if len(line.split()) == 2}


def find_squash(repo: str, base: str, onto_sha: str, commits: list) -> tuple:
    """(k, target commit): the longest prefix of the branch's commits whose cumulative change is
    one commit on the target, by the same blobs for the same paths, else by patch-id. A prefix
    counts only when each of its commits is an ancestor of its tip (a merged-in head can put
    unrelated new work inside it)."""
    target = _target_commits(repo, base, onto_sha)
    ids = None
    for k in range(len(commits), 0, -1):
        tip = commits[k - 1].sha
        held = set(_text(repo, ["rev-list", "--no-merges", f"{base}..{tip}"]).split())
        if not all(c.sha in held for c in commits[:k]):
            continue
        paths = frozenset(_text(repo, ["diff", "--name-only", base, tip]).splitlines())
        if not paths:
            continue
        same = [t for t in target if t[2] == paths]
        if same and len(paths) <= MAX_PATHS:
            mine = _entries(repo, tip, sorted(paths))
            for sha, subject, _ in same:
                if _entries(repo, sha, sorted(paths)) == mine:
                    return k, Commit(sha, subject)
        if ids is None:
            ids = _target_patch_ids(repo, base, onto_sha)
        found = ids.get(_patch_id(repo, _git(repo, ["diff", "--no-textconv", base, tip])))
        if found:
            return k, Commit(found, next((t[1] for t in target if t[0] == found), ""))
    return 0, None


def drop_present(repo: str, plan: Plan) -> None:
    """Marks the commits whose changes the target already holds: a squash-merged prefix, and
    each other commit whose patch the target has under another id."""
    k, hit = find_squash(repo, plan.base, plan.onto_sha, plan.commits)
    if hit:
        plan.squash = hit
        for c in plan.commits[:k]:
            c.state, c.why = DROP, f"already in {hit.sha[:8]} \"{shorten(hit.subject, 50)}\""
    rest = plan.commits[k:]
    if not rest:
        return
    ids = _target_patch_ids(repo, plan.base, plan.onto_sha)
    for c in rest:
        found = ids.get(_patch_id(repo, _git(repo, ["diff", "--no-textconv", f"{c.sha}^", c.sha])))
        if found:
            c.state, c.why = DROP, f"same patch as {found[:8]} on {plan.onto}"


def _author_env(repo: str, sha: str) -> dict:
    name, email, date = _text(repo, ["log", "-1", "--format=%an%x00%ae%x00%aI", sha]).split("\0")
    return dict(os.environ, GIT_AUTHOR_NAME=name, GIT_AUTHOR_EMAIL=email, GIT_AUTHOR_DATE=date)


def replay(repo: str, plan: Plan) -> None:
    """Cherry-picks the kept commits onto the target as objects (merge-tree, commit-tree): the
    first conflict stops it with its files named; no worktree, index or ref is touched."""
    cur = plan.onto_sha
    for c in plan.kept():
        raw = _git(repo, ["merge-tree", "--write-tree", "--name-only", "-z", f"--merge-base={c.sha}^", cur, c.sha],
                   ok=(0, 1))
        tree, names, _ = conflicts._fields(raw)
        if names:
            plan.stopped, plan.files = c, sorted(set(names))
            return
        if tree == _text(repo, ["rev-parse", f"{cur}^{{tree}}"]):
            c.state, c.why = EMPTY, f"nothing left once the others are on {plan.onto}"
            continue
        message = _git(repo, ["log", "-1", "--format=%B", c.sha])
        c.new = _text_in(repo, ["commit-tree", tree, "-p", cur, "-F", "-"], message, _author_env(repo, c.sha))
        cur = c.new
    plan.tip = cur if cur != plan.onto_sha else ""


def _text_in(repo: str, args: list, data: bytes, env: dict) -> str:
    return _git(repo, args, data=data, env=env).decode().strip()


def old_pull(gh: ci.Gh, github: str, branch: str) -> dict | None:
    """The newest pull request from the branch (open first), read through gh."""
    owner = github.split("/", 1)[0]
    found = gh.json(f"pulls?head={owner}:{branch}&state=all&per_page=10") or []
    found = [p for p in found if ((p.get("head") or {}).get("repo") or {}).get("full_name", "").lower()
             == github.lower()]
    found.sort(key=lambda p: (p.get("state") != "open", -int(p.get("number", 0))))
    if not found:
        return None
    p = found[0]
    return {"number": p["number"], "title": p.get("title") or "", "body": p.get("body") or "",
            "state": "merged" if p.get("merged_at") else p.get("state"), "base": (p.get("base") or {}).get("ref")}


def build(repo: str, gh: ci.Gh, github: str, branch: str, onto: str, name: str | None, remote: str) -> Plan:
    name = name or f"{branch}{SUFFIX}"
    head, onto_sha = sides(repo, branch, onto, remote)
    check_name(repo, name, onto, branch, remote)
    base, commits, merges = stack(repo, head, onto_sha)
    plan = Plan(branch, onto, head, onto_sha, base, name, commits, merges)
    drop_present(repo, plan)
    plan.old = old_pull(gh, github, branch)
    replay(repo, plan)
    return plan


def pr_text(plan: Plan) -> tuple:
    old = plan.old or {}
    note = f"Replaces #{old['number']}, rebuilt onto {plan.onto} without the commits already there."
    return old.get("title", ""), (old.get("body", "").rstrip() + "\n\n" + note).lstrip()


def text_check(plan: Plan) -> None:
    """RestackError when the message rules hit the text the new pull request takes from the old one."""
    title, body = pr_text(plan)
    found = [("title", f) for f in prose_tells.check_message(title, subject=False, git_comments=False)]
    found += [("body", f) for f in prose_tells.check_message(body, subject=False, git_comments=False)]
    if found:
        shown = "; ".join(f"{where} line {f.line} {f.rule}: {f.text.strip()[:80]}" for where, f in found[:3])
        raise RestackError(f"the pull request text is refused, nothing pushed or opened: {shown}; fix the text of "
                           f"#{(plan.old or {}).get('number')} and run again")


def push(repo: str, plan: Plan, remote: str, github: str | None = None) -> str:
    """Pushes the replayed tip to the fresh name, no force; the sha read back from the remote. With an old pull request
    to replace, its text is checked first (text_check), so a refused text pushes nothing."""
    if plan.old:
        text_check(plan)
    stop_writes.check("restack push", repo=github)
    if _remote_ref(repo, remote, f"refs/heads/{plan.name}"):
        raise RestackError(f"{remote} gained {plan.name} meanwhile: pass --name <a fresh name>")
    _git(repo, ["push", "-q", remote, f"{plan.tip}:refs/heads/{plan.name}"])
    if _remote_ref(repo, remote, f"refs/heads/{plan.name}") != plan.tip:
        raise RestackError(f"the push of {plan.tip[:12]} did not land on {plan.name}")
    return plan.tip


def open_pull(github: str, plan: Plan, run=None, host: str = github_host.DEFAULT_HOST) -> str:
    text_check(plan)
    title, body = pr_text(plan)
    stop_writes.check("restack open-pull", repo=github)
    out = (run or subprocess.run)(["gh", "pr", "create", "--repo", github, "--head", plan.name, "--base", plan.onto,
               "--title", title, "--body-file", "-"], input=body.encode("utf-8"), capture_output=True, check=False,
               **github_host.gh_kwargs(host))
    if out.returncode != 0:
        raise RestackError((out.stderr or b"").decode("utf-8", "replace").strip()[:300] or f"gh exited {out.returncode}")
    return (out.stdout or b"").decode("utf-8", "replace").strip().splitlines()[-1] if out.stdout.strip() else ""


def describe(plan: Plan, applied: bool) -> list:
    kept = plan.kept()
    gone = [c for c in plan.commits if c.state != KEEP]
    out = [f"restack {plan.branch} ({plan.head[:8]}) onto {plan.onto} ({plan.onto_sha[:8]}), "
           f"base {plan.base[:8]}: {len(kept)} kept, {len(gone)} dropped, "
           f"{len(plan.merges)} merge commits skipped"]
    shown = [("drop", c) for c in plan.merges] + [(c.state, c) for c in plan.commits]
    for state, c in shown[:SHOWN]:
        out.append(f"  {state:5} {c.sha[:8]} {shorten(c.subject, 60)}" + (f"  ({c.why})" if c.why else ""))
    if len(shown) > SHOWN:
        out.append(f"  ... {len(shown) - SHOWN} more (--json lists each)")
    if plan.stopped:
        out.append(f"stopped at {plan.stopped.sha[:8]} \"{shorten(plan.stopped.subject, 50)}\": conflicts in "
                   f"{', '.join(plan.files[:10])}" + (f" and {len(plan.files) - 10} more" if len(plan.files) > 10 else "")
                   + "; nothing pushed, nothing left half done")
        return out
    if not plan.tip:
        out.append(f"nothing to replay: {plan.onto} holds every change on the branch")
    else:
        out.append(f"replay clean: {sum(bool(c.new) for c in plan.commits)} commits as {plan.name}")
    out += _old_lines(plan)
    out += _applied_lines(plan, applied)
    return out


def _old_lines(plan: Plan) -> list:
    old = plan.old
    if not old:
        return [f"no pull request from {plan.branch}: open one from {plan.name} by hand"]
    line = f"old pull request #{old['number']} \"{shorten(old['title'], 60)}\" ({old['state']}, base {old['base']})"
    return [line + ": close it by hand once the new one is up (restack never closes it)"]


def _applied_lines(plan: Plan, applied: bool) -> list:
    if not plan.tip:
        return []
    if not applied:
        return [f"dry run: nothing pushed; --apply pushes {plan.name} (no force) and opens "
                + ("a pull request with that title and body" if plan.old else "nothing, there is no old pull request")]
    out = [f"pushed {plan.pushed[:12]} to {plan.name}"]
    if plan.opened:
        out.append(f"opened {plan.opened}")
    elif plan.opened_error:
        out.append(f"pushed, but opening the pull request failed: {plan.opened_error}; open it from {plan.name} "
                   f"onto {plan.onto} with the old title and body")
    return out


def as_json(plan: Plan) -> dict:
    def item(c: Commit) -> dict:
        return {"sha": c.sha, "subject": c.subject, "state": c.state, "why": c.why, "new": c.new}
    return {"branch": plan.branch, "onto": plan.onto, "head": plan.head, "onto_sha": plan.onto_sha,
            "base": plan.base, "name": plan.name, "commits": [item(c) for c in plan.commits],
            "merges": [item(c) for c in plan.merges], "squash": plan.squash.sha if plan.squash else None,
            "old": {k: v for k, v in (plan.old or {}).items() if k != "body"} or None,
            "stopped": plan.stopped.sha if plan.stopped else None, "files": plan.files,
            "tip": plan.tip, "pushed": plan.pushed, "opened": plan.opened, "opened_error": plan.opened_error}


def status(plan: Plan) -> int:
    return 1 if plan.stopped or plan.opened_error else 0
