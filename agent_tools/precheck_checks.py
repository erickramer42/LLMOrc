"""The checks a repository without a CI workflow runs in its place (lanes.json precheck.checks, unslop on the range) and the prose check every repository gets."""

import sys
from typing import Callable, List, Optional

from agent_tools import prose_check, prose_tells, ui_flows, unslop, where

CHANGED = "{changed_py}"
NO_TESTS = 5
NO_TESTS_FIX = "pytest collected no tests (exit 5), which is a failure, not a pass: add a pytest test, or list each test script as its own check, python <file>"


def problem(checks) -> str:
    """Why precheck.checks cannot be used, or an empty string."""
    if not isinstance(checks, list) or not checks:
        return "checks is a list of {name, argv} objects"
    names = []
    for item in checks:
        ok = (isinstance(item, dict) and set(item) == {"name", "argv"} and isinstance(item["name"], str)
              and item["name"].strip() and isinstance(item["argv"], list) and bool(item["argv"])
              and all(isinstance(a, str) and a for a in item["argv"]))
        if not ok:
            return "each check is {name, argv}: a non-empty name and a non-empty list of non-empty strings"
        names.append(item["name"])
    return "" if len(set(names)) == len(names) else "check names are unique"


def run_checks(repo: str, checks: List[dict], run: Callable, make: Callable, changed: List[str]) -> list:
    """One result per check: its argv exits 0 (python is this interpreter) or fails with its first lines; the word
    {changed_py} stands for the range's changed Python files, and a check with none changed is skipped."""
    out = []
    python = sorted(p for p in changed if p.endswith(".py"))
    for item in checks:
        if CHANGED in item["argv"] and not python:
            out.append(make(item["name"], "skipped", ["no changed Python files"]))
            continue
        argv = [sys.executable if word in ("python", "python3") else word
                for word in sum(([*python] if word == CHANGED else [word] for word in item["argv"]), [])]
        code, text = run(argv, repo, None)
        lines = [] if code == 0 else _lines(text, argv, code)
        if code == NO_TESTS and "pytest" in item["argv"]:
            lines = [NO_TESTS_FIX] + lines
        out.append(make(item["name"], "pass" if code == 0 else "fail", lines))
    return out


def _lines(text: str, argv: List[str], code: int) -> List[str]:
    lines = [ln.rstrip()[:160] for ln in text.splitlines() if ln.strip()]
    head = lines[:6] + ([f"... {len(lines) - 6} more lines"] if len(lines) > 6 else [])
    return head or [f"{argv[0]} exited {code} with no output"]


def _warn(name: str, heads: List[str], body: List[str], make: Callable) -> object:
    return make(name, "warn", heads + body[:12] + ([f"... {len(body) - 12} more lines"] if len(body) > 12 else []))


def unslop_check(repo: str, base: str, head: str, make: Callable) -> Optional[object]:
    """A warning listing the generated-text tells the range adds to documents; None when it adds none or the range cannot be read."""
    try:
        answer = unslop.find(repo, f"{base}..{head}", messages=False)
    except unslop.UnslopError as exc:
        return make("unslop", "note", [f"not read: {exc}"])
    if not answer.hits:
        return None
    return _warn("unslop", *unslop.describe(answer), make)


def ui_copy_check(repo: str, base: str, head: str, sources: Optional[List[dict]], make: Callable,
                  flows: Optional[List[dict]] = None) -> List[object]:
    """A warning listing the prose-rule findings in the user-facing strings the range adds to the project's ui_sources
    files, and the budget and legalese results of the ui_flows the range touches."""
    if not sources:
        return []
    try:
        added = unslop.added_lines(repo, base, head)
        hits = unslop.ui_hits(repo, head, added, sources, unslop.extra_rules(repo))
        budgets = ui_flows.check(repo, base, head, added, sources, ui_flows.flows_of(flows), make) if flows else []
    except (unslop.UnslopError, where.WhereError) as exc:
        return [make("ui-copy", "note", [f"not read: {exc}"])]
    found = [_warn("ui-copy", *unslop.describe(unslop.Answer(base, head, len(added), hits)), make)] if hits else []
    return found + budgets


def _own(run: Callable, repo: str, base: str, head: str, trunk: str) -> Optional[tuple]:
    """(the 12-character shas of the range's commits the trunk ref `trunk` does not hold, where the branch left it);
    None when there is no trunk or git cannot say, which leaves every finding the branch's own."""
    if not trunk:
        return None
    git = ["git", "--no-optional-locks", "-C", repo]
    code, out = run([*git, "rev-list", "--no-merges", f"{base}..{head}", "--not", trunk], repo, None)
    fork_code, fork = run([*git, "merge-base", trunk, head], repo, None)
    if code != 0 or fork_code != 0 or not fork.strip():
        return None
    return {sha[:12] for sha in out.split()}, fork.strip()


def _doc_hits(repo: str, base: str, head: str, extra: prose_tells.Extra, own: Optional[tuple]) -> tuple:
    """(refused, warned) findings on the Markdown lines the range adds: with `own`, the lines added since the branch left
    the trunk are refused and the rest of the range's (what the trunk already holds) are warned."""
    try:
        every = unslop.refused_doc_hits(repo, base, head, extra)
        mine = unslop.refused_doc_hits(repo, own[1], head, extra) if own else every
    except unslop.UnslopError:
        return [], []
    return mine, [h for h in every if h not in mine]


def prose_check_result(repo: str, base: str, head: str, run: Callable, make: Callable, trunk: str = "") -> Optional[object]:
    """The prose-rule findings in the range's commit messages, in the current branch's pull request title and body and,
    for the rules its `refuse_docs` names, on the Markdown lines the range adds: a failure when a rule the project's
    prose_refuse.json names has a finding the branch itself brings (those first, each with its fix), else a warning; with
    `trunk` (a ref), a finding in a commit or on a line the trunk already holds is a warning too, since the lane cannot
    reword it; None when there are none or an input cannot be read."""
    try:
        extra = prose_tells.load_extra(repo)
    except prose_tells.ProseError as exc:
        return make("prose", "note", [f"not read: {exc}"])
    code, out = run(["git", "--no-optional-locks", "-C", repo, *prose_check.log_args(base, head)], repo, None)
    own = _own(run, repo, base, head, trunk)
    hits = prose_check.commit_hits(out, extra) if code == 0 else []
    landed = [h for h in hits if own and h.path.split()[-1] not in own[0]]
    hits += prose_check.pull_hits(*pull, extra) if (pull := prose_check.pull_text(run, repo)) else []
    refused = [h for h in hits if h.rule in extra.refuse and h not in landed]
    soft = [h for h in hits if h not in refused]
    mine, landed_docs = _doc_hits(repo, base, head, extra, own)
    refused += mine
    soft += landed_docs
    if not refused and not soft:
        return None
    what = f"{base[:12]}..{head[:12]}"
    if not refused:
        return _warn("prose", *prose_check.describe(soft, what), make)
    heads, body = prose_check.describe(refused + soft, what, f"{len(refused)} refused, {len(soft)} warned")
    return make("prose", "fail", heads + body[:2 * len(refused)] + body[2 * len(refused):][:12]
                + ["fix: edit each refused line above (a commit message through a new commit or a rebase, the pull request through its text), then rerun"])
