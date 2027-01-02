"""The checks a repository without a CI workflow runs in its place (lanes.json precheck.checks, unslop on the range), the prose check every repository gets, and the fix-cause checks (doc-links, amendment-cites, script-modes, false-docs) a project's precheck.checks_off turns off by name."""

import re
import sys
from pathlib import Path
from typing import Callable, Dict, List, Optional, Set

from agent_tools import doc_claims, false_docs, prose_check, prose_tells, ui_flows, unslop, where
from tasks import github_host

CHANGED = "{changed_py}"
OFF = ("doc-links", "amendment-cites", "script-modes", false_docs.NAME)
MEASUREMENTS = re.compile(r"^docs/decisions/measurements-[^/]*\.md$")
M_ENTRY = re.compile(r"^## (M-\d{2,}): ", re.MULTILINE)
AMEND_DATE = re.compile(r"\bamend(?:ed|ment)\b(?:\s+(?:of|on))?\s+(\d{4}-\d{2}-\d{2})|(\d{4}-\d{2}-\d{2})\s+amendment\b",
                        re.IGNORECASE)
AMENDED_LINE = re.compile(r"^Amended:", re.MULTILINE)
SCRIPT_DIRS = ("scripts",)
EXECUTABLE = "100755"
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


def prose_check_result(repo: str, base: str, head: str, run: Callable, make: Callable, trunk: str = "",
                       host: str = github_host.DEFAULT_HOST) -> Optional[object]:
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
    hits += prose_check.pull_hits(*pull, extra) if (pull := prose_check.pull_text(run, repo, host=host)) else []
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


def off_problem(section: dict) -> str:
    """Why the precheck section's checks_off cannot be used, or an empty string."""
    value = section.get("checks_off", [])
    if not isinstance(value, list) or any(v not in OFF for v in value):
        return f"checks_off is a list of check names from: {', '.join(OFF)}"
    return ""


def doc_link_lines(ctx: doc_claims.Ctx, added: Dict[str, Set[int]]) -> List[str]:
    """Each link or anchor on an added Markdown line that points at no file or heading, with its fix."""
    return [f"{f.file}:{f.line}: link `{f.claim}`: {f.now}: fix: {f.fix}" for f in doc_claims.added_link_findings(ctx, added)]


def entries(text: str) -> Dict[str, str]:
    """Each measurement entry's text by its id."""
    marks = list(M_ENTRY.finditer(text))
    return {m.group(1): text[m.start():marks[i + 1].start() if i + 1 < len(marks) else len(text)] for i, m in enumerate(marks)}


def amendment_lines(old: Dict[str, str], new: Dict[str, str], where: Dict[str, str]) -> List[str]:
    """Each entry whose new text names an amendment date the old text does not, with fewer new `Amended:` lines than
    new dates, and its fix; `where` names the file each entry is in."""
    out = []
    for ident, body in sorted(new.items()):
        before = old.get(ident, "")
        dates = sorted({a or b for a, b in AMEND_DATE.findall(body)} - {a or b for a, b in AMEND_DATE.findall(before)})
        cites = len(AMENDED_LINE.findall(body)) - len(AMENDED_LINE.findall(before))
        if len(dates) > max(cites, 0):
            out.append(f"{ident} in {where[ident]}: the range adds the amendment of {', '.join(dates)} with "
                       f"{max(cites, 0)} new `Amended:` lines: fix: add one `Amended: <full sha>` line per amendment "
                       "under the entry's Registered line, or `Amended: pending` until its commit lands")
    return out


def loose_scripts(modes: Dict[str, str], heads: Dict[str, str], dirs=SCRIPT_DIRS) -> List[str]:
    """Each file under `dirs` that starts with a shebang and is not executable (`modes` and `heads` hold its git mode
    and first bytes), with its fix."""
    return [f"{p}: starts with #! and its git mode is {m}, not {EXECUTABLE}: fix: git update-index --chmod=+x {p}"
            for p, m in sorted(modes.items())
            if p.split("/", 1)[0] in dirs and m != EXECUTABLE and heads.get(p, "").startswith("#!")]


def _git_text(run: Callable, repo: str, *args: str) -> Optional[str]:
    code, out = run(["git", "--no-optional-locks", "-C", repo, *args], repo, None)
    return out if code == 0 else None


def _modes(run: Callable, repo: str, head: str, files: List[str]) -> Dict[str, str]:
    paths = [f for f in files if f.split("/", 1)[0] in SCRIPT_DIRS]
    listed = _git_text(run, repo, "ls-tree", head, "--", *paths) if paths else ""
    return {ln.split("\t", 1)[1]: ln.split()[0] for ln in (listed or "").splitlines() if "\t" in ln}


def fix_cause_results(repo: str, base: str, head: str, run: Callable, make: Callable, off,
                      added: Dict[str, Set[int]], files: List[str], replay: Optional[dict] = None) -> List[object]:
    """A failure per check that finds something on the range (doc-links, amendment-cites, script-modes), the checks
    `off` names left out, and the false-docs result (a warning until `replay`, the project's precheck.false_docs
    numbers, passes); each reads the head commit through git, never the checkout, so uncommitted edits and a head
    other than the checked-out one leave the added line numbers matching the text they are read on."""
    found = {}
    if "doc-links" not in off and any(p.endswith(".md") for p in added):
        tracked = (_git_text(run, repo, "ls-tree", "-r", "-z", "--name-only", head) or "").split("\0")
        ctx = doc_claims.RevCtx(Path(repo), [t for t in tracked if t], {},
                                show=lambda rel: _git_text(run, repo, "show", f"{head}:{rel}"))
        found["doc-links"] = doc_link_lines(ctx, added)
    if "amendment-cites" not in off and any(MEASUREMENTS.match(p) for p in files):
        touched = [p for p in (_git_text(run, repo, "diff", "--name-only", "--no-renames", base, head) or "").split()
                   if MEASUREMENTS.match(p)]
        old = {k: v for p in touched for k, v in entries(_git_text(run, repo, "show", f"{base}:{p}") or "").items()}
        now = {p: entries(_git_text(run, repo, "show", f"{head}:{p}") or "") for p in touched}
        found["amendment-cites"] = amendment_lines(old, {k: v for e in now.values() for k, v in e.items()},
                                                   {k: p for p, e in now.items() for k in e})
    if "script-modes" not in off:
        modes = _modes(run, repo, head, files)
        heads = {p: (_git_text(run, repo, "show", f"{head}:{p}") or "")[:2] for p in modes}
        found["script-modes"] = loose_scripts(modes, heads)
    made = false_docs.result(repo, base, head, run, make, replay) if false_docs.NAME not in off else None
    return [make(name, "fail", lines[:12] + ([f"... {len(lines) - 12} more"] if len(lines) > 12 else []))
            for name, lines in found.items() if lines] + ([made] if made else [])
