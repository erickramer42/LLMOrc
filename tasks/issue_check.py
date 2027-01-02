"""The issue-check workflow's rules on a new issue, read from the event file only; no word of the issue goes into a label, comment or command line."""

import json
import os
import re
import subprocess
import sys
from dataclasses import dataclass, field
from typing import Callable, Dict, List, Optional, Sequence, Tuple

from agent_tools.report_fields import shape_of
from tasks import github_host, stop_writes

REQUIRED = ("title", "command", "expected", "actual")
NO_RESPONSE = "_No response_"
KEY = re.compile(r"[0-9a-f]{12}")
ACCEPTED = "accepted"
NEEDS_INFO = "needs-info"
DELETE = "owner-delete"
CAP = 2
PER_PAGE = 100
MAX_PAGES = 10
GH_TIMEOUT_S = 120
SECTION = re.compile(r"^###[ \t]+(.+?)[ \t]*$", re.M)
RUN_EXPR = re.compile(r"\$\{\{[^}]*\bgithub\.event\b")


@dataclass
class Act:
    """What one rule asks for: labels to add, a comment line, a lock, a close; `final` stops the rules after it."""
    rule: str
    labels: Tuple[str, ...] = ()
    line: str = ""
    lock: bool = False
    close: bool = False
    final: bool = False


@dataclass
class Plan:
    rules: List[str] = field(default_factory=list)
    labels: List[str] = field(default_factory=list)
    lines: List[str] = field(default_factory=list)
    lock: bool = False
    close: bool = False


def sections(body: str) -> Dict[str, str]:
    """The issue form's sections as {heading, lower case: value}; a section GitHub left empty is absent."""
    heads = list(SECTION.finditer(body))
    out: Dict[str, str] = {}
    for at, head in enumerate(heads):
        end = heads[at + 1].start() if at + 1 < len(heads) else len(body)
        value = body[head.end():end].strip()
        if value and value != NO_RESPONSE:
            out[head.group(1).strip().lower()] = value
    return out


def fields(issue: dict) -> Dict[str, str]:
    """The report's fields: each form section, else the `name: value` line of the pasted export file; the title without the
    form's `bug:` start."""
    body = str(issue.get("body") or "")
    found = sections(body)
    pasted = {m.group(1): m.group(2).strip() for m in re.finditer(r"^(key|command|expected|actual):[ \t]*(.*)$", body, re.M)}
    out = {name: found.get(name) or pasted.get(name, "") for name in ("key", "command", "expected", "actual")}
    out["title"] = re.sub(r"(?i)^\s*bug:\s*", "", str(issue.get("title") or "")).strip()
    return {k: v for k, v in out.items() if v}


def key_of(issue: dict) -> str:
    """The report's dedupe key when it has the export's shape (12 lower-case hex digits), else ""; nothing else is compared."""
    value = fields(issue).get("key", "")
    return value if KEY.fullmatch(value) else ""


def _labels(issue: dict) -> List[str]:
    return [str(lb.get("name") if isinstance(lb, dict) else lb) for lb in issue.get("labels") or []]


def _login(issue: dict) -> str:
    user = issue.get("user")
    return str(user.get("login") or "") if isinstance(user, dict) else ""


def token_rule(issue: dict, others: Sequence[dict]) -> Optional[Act]:
    for where, text in (("title", issue.get("title")), ("body", issue.get("body"))):
        shape = shape_of(str(text or ""))
        if shape:
            return Act("token", (DELETE,), f"The {where} holds what looks like {shape}. Revoke it now if it was live: GitHub "
                                           "keeps every edit, so editing it out does not take it back. The issue is locked and "
                                           "the owner is asked to delete it.", lock=True, final=True)
    return None


def cap_rule(issue: dict, others: Sequence[dict]) -> Optional[Act]:
    login = _login(issue)
    held = [o for o in others if o.get("number") != issue.get("number") and _login(o) == login
            and ACCEPTED not in _labels(o)]
    if not login or len(held) < CAP:
        return None
    return Act("cap", line=f"Closed: the author has {len(held)} other open issues not yet triaged, and the cap is {CAP}. "
                           "File this again once one of them is triaged.", close=True, final=True)


def missing_rule(issue: dict, others: Sequence[dict]) -> Optional[Act]:
    have = fields(issue)
    gone = [name for name in REQUIRED if name not in have]
    if not gone:
        return None
    return Act("missing", (NEEDS_INFO,), f"Missing: {', '.join(gone)}. Edit the issue to fill them in, or paste the whole file "
                                         "`report-bug --export` wrote.")


def key_rule(issue: dict, others: Sequence[dict]) -> Optional[Act]:
    key = key_of(issue)
    same = sorted(int(o["number"]) for o in others if isinstance(o.get("number"), int) and o["number"] != issue.get("number")
                  and key and key_of(o) == key)
    if not same:
        return None
    return Act("same-key", line=f"Same key as #{same[0]}: add there what differs, if anything.")


RULES: Tuple[Tuple[str, Callable], ...] = (("token", token_rule), ("cap", cap_rule), ("missing", missing_rule),
                                           ("same-key", key_rule))


def decide(issue: dict, others: Sequence[dict], rules=None) -> Plan:
    """What the workflow does to the new issue, given the repository's other open issues (pull requests left out)."""
    plan = Plan()
    for _, rule in RULES if rules is None else rules:
        act = rule(issue, others)
        if act is None:
            continue
        plan.rules.append(act.rule)
        plan.labels += [lb for lb in act.labels if lb not in plan.labels]
        plan.lines += [act.line] if act.line else []
        plan.lock, plan.close = plan.lock or act.lock, plan.close or act.close
        if act.final:
            break
    return plan


def run_step_problems(workflow: str) -> List[str]:
    """Each line of a workflow that puts a `${{ github.event... }}` expression in a run step, where the runner pastes the
    text into the shell script: an issue title of `$(...)` would run. Reading $GITHUB_EVENT_PATH in the script is the way."""
    out, block = [], None
    for number, text in enumerate(workflow.splitlines(), 1):
        indent = len(text) - len(text.lstrip())
        if block is not None and text.strip() and indent <= block:
            block = None
        run = re.match(r"^(\s*)(?:-\s+)?run:\s*(.*)$", text)
        if run:
            block = indent
            if RUN_EXPR.search(run.group(2)):
                out.append(f"line {number}: a run step expands an event text")
        elif block is not None and RUN_EXPR.search(text):
            out.append(f"line {number}: a run step expands an event text")
    return out


Run = Callable[[List[str]], subprocess.CompletedProcess]


def _gh(args: List[str]) -> subprocess.CompletedProcess:
    """gh against the server the workflow runs on, with that run's own token; an argument list, never a shell."""
    return subprocess.run(["gh", *args], capture_output=True, text=True, encoding="utf-8", timeout=GH_TIMEOUT_S,
                          **github_host.server_gh_kwargs())


def _call(run: Run, args: List[str]) -> str:
    out = run(args)
    if out.returncode != 0:
        raise RuntimeError(f"gh {' '.join(args[:3])} failed: {(out.stderr or '').strip()[:300]}")
    return out.stdout or ""


def open_issues(run: Run, repo: str) -> List[dict]:
    """Every open issue of the repository, pull requests left out, page by page; RuntimeError past MAX_PAGES."""
    found: List[dict] = []
    for page in range(1, MAX_PAGES + 1):
        listed = json.loads(_call(run, ["api", "-X", "GET", f"repos/{repo}/issues?state=open&per_page={PER_PAGE}&page={page}"]) or "[]")
        if not isinstance(listed, list):
            raise RuntimeError("the open issues are not a list")
        found += [i for i in listed if isinstance(i, dict) and "pull_request" not in i]
        if len(listed) < PER_PAGE:
            return found
    raise RuntimeError(f"more than {MAX_PAGES * PER_PAGE} open issues: a person checks this one")


def apply(run: Run, repo: str, number: int, plan: Plan) -> None:
    """The plan's writes, each a gh api call with the issue's number and the plan's own text as arguments."""
    if not (plan.labels or plan.lines or plan.lock or plan.close):
        return
    stop_writes.check("issue-check", repo=repo)
    where = f"repos/{repo}/issues/{number}"
    if plan.labels:
        _call(run, ["api", "-X", "POST", f"{where}/labels", *[a for lb in plan.labels for a in ("-f", f"labels[]={lb}")]])
    if plan.lines:
        _call(run, ["api", "-X", "POST", f"{where}/comments", "-f", "body=" + "\n\n".join(plan.lines)])
    if plan.lock:
        _call(run, ["api", "-X", "PUT", f"{where}/lock"])
    if plan.close:
        _call(run, ["api", "-X", "PATCH", where, "-f", "state=closed", "-f", "state_reason=not_planned"])


def main(argv: Optional[List[str]] = None, env: Optional[dict] = None, run: Run = _gh) -> int:
    """Reads the event file (the first argument, else $GITHUB_EVENT_PATH) and the repository ($GITHUB_REPOSITORY), checks the
    issue and writes the plan; prints the rules that fired, by name. A read that fails leaves the issue as it is, said once."""
    env = os.environ if env is None else env
    path = (argv or sys.argv[1:] or [env.get("GITHUB_EVENT_PATH", "")])[0]
    with open(path, encoding="utf-8") as handle:
        issue = json.load(handle)["issue"]
    repo, number = env["GITHUB_REPOSITORY"], int(issue["number"])
    try:
        plan = decide(issue, open_issues(run, repo))
        apply(run, repo, number, plan)
    except (OSError, RuntimeError, ValueError, subprocess.SubprocessError) as exc:
        print(f"::warning::issue {number} not checked: {exc}")
        return 0
    print(f"issue {number}: {', '.join(plan.rules) or 'no rule fired'}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
