"""A report-only check of a range's commit messages and a pull request's title and body against the shared prose rules."""

import json
from typing import Callable, List, NamedTuple, Optional, Tuple

from agent_tools import prose_tells
from tasks import github_host

Runner = Callable[[List[str], str, Optional[dict]], Tuple[int, str]]
LOG_FORMAT = "--format=%H%x1f%B%x1e"


class Hit(NamedTuple):
    path: str
    line: int
    rule: str
    text: str
    fix: str


def log_args(base: str, head: str) -> List[str]:
    return ["log", "--reverse", "--no-merges", LOG_FORMAT, f"{base}..{head}"]


def commit_hits(raw: str, extra: prose_tells.Extra) -> List[Hit]:
    """The message rules over each commit of a `git log` in log_args' format, oldest first."""
    out: List[Hit] = []
    for record in raw.split("\x1e"):
        sha, _, body = record.strip("\n").partition("\x1f")
        out += [Hit(f"commit {sha[:12]}", f.line, f.rule, f.text, f.fix) for f in prose_tells.check_message(body, extra=extra)]
    return out


def pull_hits(title: str, body: str, extra: prose_tells.Extra) -> List[Hit]:
    """The message rules over a pull request's title (a Conventional Commits subject) and its body."""
    out = [Hit("pull request title", f.line, f.rule, f.text, f.fix)
           for f in prose_tells.check_message(title, git_comments=False, extra=extra, wip=False)]
    return out + [Hit("pull request body", f.line, f.rule, f.text, f.fix)
                  for f in prose_tells.check_message(body, subject=False, git_comments=False, extra=extra)]


def pull_text(run: Runner, repo: str, number: Optional[int] = None,
              host: str = github_host.DEFAULT_HOST) -> Optional[Tuple[str, str]]:
    """(title, body) of a pull request through gh on the host: the number's, or the current branch's; None when gh has none."""
    code, out = run(["gh", "pr", "view", *([str(number)] if number else []), "--json", "title,body"], repo,
                    github_host.gh_overlay(host) or None)
    if code:
        return None
    try:
        data = json.loads(out)
        title, body = data["title"], data["body"]
    except (ValueError, KeyError, TypeError):
        return None
    return (title, body) if isinstance(title, str) and isinstance(body, str) else None


def event_text(path: str) -> Optional[Tuple[str, str]]:
    """(title, body) of the pull_request in a GitHub event payload file; a null body is empty; None when the file has none."""
    try:
        with open(path, encoding="utf-8") as handle:
            pull = json.load(handle)["pull_request"]
        title, body = pull["title"], pull.get("body") or ""
    except (OSError, ValueError, KeyError, TypeError):
        return None
    return (title, body) if isinstance(title, str) and isinstance(body, str) else None


def refusal(title: str, body: str, extra: prose_tells.Extra) -> List[str]:
    """The lines refusing a pull request text the rules hit, each with its place, rule and fix; empty when it is clean."""
    hits = pull_hits(title, body, extra)
    if not hits:
        return []
    found = describe(hits, "")[1]
    return [f"pull request text refused: {len(hits)} findings"] + found + ["fix: edit the title or body so each line above passes, then rerun"]


def describe(hits: List[Hit], what: str, mode: str = "report only") -> Tuple[List[str], List[str]]:
    """(head line, one block per finding: its place, rule and fix, then its text)."""
    body: List[str] = []
    for hit in hits:
        body += [f"{hit.path}:{hit.line}: {hit.rule}: {hit.fix}", f"    {hit.text.strip()[:160]}"]
    return [f"prose-check {what}: {len(hits)} findings ({mode})"], body


def as_json(hits: List[Hit]) -> dict:
    return {"count": len(hits), "hits": [{"place": h.path, "line": h.line, "rule": h.rule, "text": h.text, "fix": h.fix}
                                         for h in hits]}
