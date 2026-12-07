"""fix-pr's step plan from the facts fix_pr.gather reads: each step settled by a named rule or marked for a model, and its log line (ADR-0058)."""

import json
import re
from dataclasses import asdict, dataclass
from datetime import datetime, timezone
from pathlib import Path, PurePosixPath

from agent_tools import affected, changelog, ci, conflicts
from agent_tools.fix_pr import Facts, Hunk, whole_file
from agent_tools.logtext import shorten
from agent_tools.runlog import fit

MERGE, CI, REVIEW, GATE, PUSH = "merge", "ci", "review", "gate", "push"
RERUNS = ("infra-rerun", "flake-rerun", "rollup")
HOLDING = ("Blockers", "Concerns", "Concerns the board could not check, checked by hand at this head")
SECTION = re.compile(r"^(?P<title>\S[^`]*):$")
ITEM = re.compile(r"^- `(?P<file>[^`:]+)(?::(?P<line>\d+))?`: (?P<claim>.*)$")
FENCE = re.compile(r"^  (`{3,})$")
CONTEXT_LINES = 20
REVIEW_LINES = 30
BUDGET = 2048


@dataclass
class Step:
    action: str
    what: str
    rule: str | None
    would: str
    given: str = ""
    given_bytes: int = 0


@dataclass
class Item:
    file: str
    line: int | None
    claims: list
    quote: str
    section: str


def parse_body(body: str) -> list[Item]:
    """Each file:line item of the review's sections that hold it (blockers, concerns,
    concerns checked by hand), with the quote fenced under it; follow-ups and refuted
    items are not read."""
    items, section, lines, i = [], "", body.splitlines(), 0
    while i < len(lines):
        line, i = lines[i], i + 1
        if SECTION.match(line):
            section = SECTION.match(line)["title"]
            continue
        found = ITEM.match(line)
        if not found or section not in HOLDING:
            continue
        quote = []
        if i + 1 < len(lines) and not lines[i].strip() and FENCE.match(lines[i + 1]):
            fence, j = FENCE.match(lines[i + 1])[1], i + 2
            while j < len(lines) and lines[j] != f"  {fence}":
                quote.append(lines[j][2:])
                j += 1
            i = j + 1
        items.append(Item(found["file"], int(found["line"]) if found["line"] else None,
                          [found["claim"]], "\n".join(quote), section))
    return items


def same_line(items: list[Item]) -> list[Item]:
    """Items at one file:line go to one call: their claims and quotes together."""
    out: dict = {}
    for item in items:
        key = (item.file, item.line)
        if key in out:
            out[key].claims += item.claims
            out[key].quote = out[key].quote or item.quote
        else:
            out[key] = Item(item.file, item.line, list(item.claims), item.quote, item.section)
    return list(out.values())


def _squash(lines: list[str]) -> str:
    return re.sub(r"\s+", "", "".join(lines))


def _trimmed(lines: list[str]) -> list[str]:
    out = [x.rstrip() for x in lines]
    while out and not out[-1]:
        out.pop()
    return out


def hunk_rule(path: str, hunk: Hunk, cfg: dict) -> tuple[str | None, str]:
    """(rule, what it does) for one content hunk; (None, why) when a model resolves it."""
    if _trimmed(hunk.head) == _trimmed(hunk.onto):
        return "same-change", "both sides made the same change: take one"
    suffixes = cfg["format"].get("suffixes") or []
    if PurePosixPath(path).suffix in suffixes and _squash(hunk.head) == _squash(hunk.onto):
        command = cfg["format"]["command"].format(file=path)
        return "clang-format", f"the sides differ in whitespace only: take {cfg['trunk']}'s, run {command}"
    return None, "the sides differ"


def _subsequence(small: list[str], big: list[str]) -> bool:
    found = iter(big)
    return all(line in found for line in small)


def file_rule(path: str, item: conflicts.Conflict, texts: tuple | None,
              cfg: dict) -> tuple[str | None, str]:
    """(rule, what it does) for a changelog, an append-only list or a generated file;
    (None, why) when its rule does not apply."""
    base, head, onto = texts or (None, None, None)
    if path in cfg["generated"]:
        if head is None or onto is None:
            return None, "a generated file deleted on one side"
        return "regenerate", f"take {cfg['trunk']}'s, then run {cfg['generated'][path]}"
    if None in (base, head, onto):
        return None, f"a {'/'.join(item.kinds)} conflict, not content on both sides"
    if conflicts.is_changelog(path):
        try:
            merged = changelog.merge(base, head, onto)
        except changelog.ChangelogError as exc:
            return None, f"the union refuses: {exc}"
        if merged.near:
            return None, f"{len(merged.near)} near-repeat bullets to pick from"
        return "changelog-union", "write the Unreleased union of both sides"
    old = base.splitlines()
    if not (_subsequence(old, head.splitlines()) and _subsequence(old, onto.splitlines())):
        return None, "a side removed or changed a line of an append-only file"
    return "append-only-union", f"keep {cfg['trunk']}'s lines, then the head's added ones"


def _hunk_given(f: Facts, path: str, number: int, hunk: Hunk) -> tuple[str, int]:
    size = sum(len(x) + 1 for x in hunk.head + hunk.base + hunk.onto)
    sides = f"{len(hunk.head)}/{len(hunk.base)}/{len(hunk.onto)}"
    return (f"hunk {number}'s head/base/{f.merge.onto.label} lines ({sides}), {CONTEXT_LINES} "
            f"lines either side, each side's last commit subject on the file; answers the hunk's "
            f"merged lines", size + CONTEXT_LINES * 2 * 80)


def _conflict_steps(f: Facts, cfg: dict, item: conflicts.Conflict) -> list[Step]:
    path, trunk = item.path, f.merge.onto.label
    if whole_file(path, cfg):
        rule, why = file_rule(path, item, f.texts.get(path), cfg)
        if rule:
            return [Step(MERGE, path, rule, why)]
        return [Step(MERGE, path, None, f"resolve the file: {why}",
                     f"the file's three sides; answers the merged file",
                     sum(len(t or "") for t in f.texts.get(path) or ()))]
    hunks = f.hunks.get(path)
    if hunks is None:
        deleted = f" on {trunk}" if 3 not in item.stages else ""
        return [Step(MERGE, path, None, f"a {'/'.join(item.kinds)} conflict{deleted}",
                     f"the head's diff of the file since the merge base, {trunk}'s commit "
                     f"\"{shorten(item.onto.subject if item.onto else '', 60)}\"; answers drop "
                     f"the change or the file that now holds it",
                     f.deleted_diffs.get(path, 0) + 200)]
    steps = []
    for number, hunk in enumerate(hunks, 1):
        what = f"{path} hunk {number}/{len(hunks)}"
        rule, why = hunk_rule(path, hunk, cfg)
        if rule:
            steps.append(Step(MERGE, what, rule, why))
        else:
            steps.append(Step(MERGE, what, None, f"resolve the hunk: {why}",
                              *_hunk_given(f, path, number, hunk)))
    return steps


def merge_steps(f: Facts, cfg: dict) -> list[Step]:
    """Behind the trunk: a clean merge is one rule step; a conflicting one, a step per
    whole-file conflict and per hunk of any other."""
    answer = f.merge
    if answer.base == answer.onto.commit:
        return []
    if not answer.conflicts:
        return [Step(MERGE, f"{answer.onto.label} {answer.onto.commit[:8]}", "clean-merge",
                     f"merge {answer.onto.label} into {f.branch}: no conflict")]
    return [s for item in answer.conflicts for s in _conflict_steps(f, cfg, item)]


def fixes_for(job: ci.Job, cfg: dict) -> list[str]:
    commands = {e["test"]: e["command"] for e in cfg["autofix"]}
    return list(dict.fromkeys(commands[t] for t in job.tests)) if job.tests and all(
        t in commands for t in job.tests) else []


def job_step(job: ci.Job, cfg: dict, waived: dict, today: str) -> Step:
    """One red job's step: infra reruns, a rollup follows the rest, failed tests all
    under an unexpired waiver rerun, all with an autofix run it; else a model reads the excerpt."""
    if job.kind == ci.INFRA:
        return Step(CI, job.name, "infra-rerun", f"rerun the failed jobs: {job.conclusion}, not the code")
    if job.kind == ci.ROLLUP:
        return Step(CI, job.name, "rollup", "nothing of its own: it judges the jobs above")
    if job.tests and all(t in waived and waived[t][0] >= today for t in job.tests):
        ids = ", ".join(sorted({waived[t][1] for t in job.tests}))
        return Step(CI, job.name, "flake-rerun", f"rerun: each failed test is a known flake ({ids})")
    fixes = fixes_for(job, cfg)
    if fixes:
        return Step(CI, job.name, "autofix", "run " + "; ".join(fixes))
    excerpt = len(job.line) + sum(len(x) + 1 for x in job.context)
    return Step(CI, job.name, None, f"fix the {job.kind} failure: {shorten(job.line, 80)}",
                f"the job's failing step, first error and context lines (ci --errors), the "
                f"pull request's changed files; answers a patch", excerpt + 400)


def ci_steps(f: Facts, cfg: dict, today: str) -> list[Step]:
    return [job_step(job, cfg, f.waivers, today)
            for flow in f.ci.flows if flow.red_now for job in flow.jobs]


def review_steps(f: Facts) -> tuple[list[Step], str]:
    """One model step per file:line of the review at the head that asks for changes, and why
    there are none otherwise."""
    record = f.record
    if not record:
        return [], "no posted review in the records"
    event = record["review"]["event"]
    if record["head"] != f.head:
        return [], f"the last review ({event}) is at {record['head'][:8]}, not the head: a read comes first"
    if event == "APPROVE":
        return [], "approved at the head: its concerns do not hold it"
    items = same_line(parse_body(record["review"].get("body") or ""))
    steps = []
    for item in items:
        where = f"{item.file}:{item.line}" if item.line else item.file
        text = f.files_at_head.get(item.file)
        excerpt = (sum(len(x) + 1 for x in text.splitlines()[
            max(0, (item.line or 1) - REVIEW_LINES):(item.line or 1) + REVIEW_LINES])
            if text else 0)
        claims = f"{len(item.claims)} claims" if len(item.claims) > 1 else "the claim"
        steps.append(Step(REVIEW, where, None,
                          f"answer the {event} item: {shorten(item.claims[0], 80)}",
                          f"{claims}, the quote, {REVIEW_LINES} lines either side of {where} at "
                          f"the head, the pull request's diff of the file; answers a patch to that file",
                          sum(len(c) for c in item.claims) + len(item.quote) + excerpt))
    return steps, f"{event} at the head: {len(items)} items" if items else f"{event} names no file item"


def gate_command(f: Facts, cfg: dict) -> tuple[str, str]:
    """(the gate's command, why): the tests the changed files name, else build only."""
    regex = affected.ctest_regex(f.tests.ctest)
    none = len(affected.unmapped(f.tests))
    if regex:
        return (cfg["gate"]["tests"].format(regex=regex),
                f"the tests the changed files name{f'; {none} files name none' if none else ''}")
    return cfg["gate"]["build_only"], "the changed files name no test: build only"


def gate_step(f: Facts, cfg: dict) -> Step:
    command, why = gate_command(f, cfg)
    return Step(GATE, "build and test", "gate", f"{command} ({why}); a failure stops before the push")


def plan(f: Facts, cfg: dict, today: str) -> tuple[list[Step], str]:
    """The steps in order (merge, CI, review, gate, push) and the review's note. A push
    reruns CI, so a rerun step folds into it; nothing changing means no gate and no push."""
    merging = merge_steps(f, cfg)
    reviewing, note = review_steps(f)
    checks = ci_steps(f, cfg, today)
    changes = merging or reviewing or any(s.rule not in RERUNS for s in checks)
    if not changes:
        return checks, note
    for step in checks:
        if step.rule in RERUNS:
            step.rule, step.would = "folded-into-push", f"none: the push runs CI again ({step.would})"
    push = (f"commit (Conventional Commit, no attribution) and push {f.branch}; never merge"
            + ("; the push moves the head off its approval, so it is read again"
               if f.record and f.record["head"] == f.head and f.record["review"]["event"] == "APPROVE"
               else ""))
    return merging + checks + reviewing + [gate_step(f, cfg), Step(PUSH, f.branch, "push", push)], note


def counts(steps: list[Step]) -> tuple[int, int]:
    rules = sum(s.rule is not None for s in steps)
    return rules, len(steps) - rules


def _step_line(n: int, step: Step) -> list[str]:
    how = f"rule {step.rule}" if step.rule else "model"
    out = [f"{n}. {step.action} {step.what} [{how}]: {step.would}"]
    if step.rule is None:
        out.append(f"   given (~{step.given_bytes / 1024:.1f} KB): {step.given}")
    return out


def describe(f: Facts, steps: list[Step], note: str) -> list[str]:
    rules, models = counts(steps)
    action = f.action or {}
    head = [f"fix-pr #{f.pr} {f.branch} at {f.head[:12]} (dry run): {len(steps)} steps, "
            f"{rules} by rule, {models} for a model",
            "pr-actions: " + (f"{action['move']}: {action['need']}" if action
                              else "no item: pr-watch-service has not listed it")
            + (f" (its head {action['head'][:8]} is not the head)"
               if action and action.get("head") != f.head else ""),
            f"GitHub {f.mergeable}; onto {f.merge.onto.label} {f.merge.onto.commit[:8]}; review: {note}"]
    body = [x for n, step in enumerate(steps, 1) for x in _step_line(n, step)]
    out, cut = fit(head, body, BUDGET)
    if cut:
        out.append(f"... {cut} more lines: --json lists each step")
    return out


def as_json(f: Facts, steps: list[Step], note: str) -> dict:
    rules, models = counts(steps)
    return {"pr": f.pr, "head": f.head, "branch": f.branch, "mergeable": f.mergeable,
            "action": f.action, "review": note, "onto": f.merge.onto.commit,
            "rules": rules, "models": models, "steps": [asdict(s) for s in steps]}


def log(folder: Path, project: str, f: Facts, steps: list[Step], now: datetime) -> Path:
    """Appends the run's line: each step's action, what and rule (null for a model step)."""
    rules, models = counts(steps)
    line = {"utc": now.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"), "pr": f.pr,
            "head": f.head, "rules": rules, "models": models,
            "steps": [{"action": s.action, "what": s.what, "rule": s.rule} for s in steps]}
    folder.mkdir(parents=True, exist_ok=True)
    path = folder / f"{project}.jsonl"
    with path.open("a", encoding="utf-8") as out:
        out.write(json.dumps(line) + "\n")
    return path


def exit_status(steps: list[Step]) -> int:
    return 1 if steps else 0
