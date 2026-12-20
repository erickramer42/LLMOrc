"""No-model fixes for the doc-check findings with one right answer: a moved path, a renamed flag or subcommand, a drifted count."""

import os
import re
import subprocess
import sys
from pathlib import Path
from typing import Callable, Dict, List, NamedTuple, Optional, Set, Tuple

from agent_tools import doc_check
from agent_tools.doc_claims import Ctx, Finding, _norm

LINT_TIMEOUT_S = 300
GATES = (("scripts/docs_lint.py", "lint"), ("scripts/docs_map.py", "lint"))
NOW = re.compile(r"(?:has no (?:flag|subcommand) |^)(\S+)(?: does not exist)?")
WRITE = re.compile(r"write (\S+)")
USE = re.compile(r"use (\S+)")
COUNT = re.compile(r"(\d[\d,]*)(\s+.*)")
RENAME = re.compile(r"^R\d+\t([^\t\n]+)\t([^\t\n]+)$", re.MULTILINE)
Screen = Callable[[List[str]], Tuple[List[str], Dict[str, str]]]


class Edit(NamedTuple):
    finding: Finding
    old: str
    new: str


class Outcome(NamedTuple):
    changed: Dict[str, int]
    dropped: Dict[str, str]
    fixable: int
    report_only: int


def renames(wt: Path, tracked: Set[str]) -> Dict[str, str]:
    """old path -> its current path, from the renames in git history, kept when the current path is tracked."""
    done = subprocess.run(["git", "-C", str(wt), "log", "--diff-filter=R", "-M", "--name-status", "--format="],
                          capture_output=True, check=False)
    table: Dict[str, str] = {}
    for old, new in RENAME.findall(done.stdout.decode("utf-8", "replace")):
        table.setdefault(old, new)
    out: Dict[str, str] = {}
    for old in table:
        new, seen = table[old], {old}
        while new in table and new not in seen:
            seen.add(new)
            new = table[new]
        if new in tracked and old not in tracked:
            out[old] = new
    return out


def _link_dest(rel: str, target: str) -> str:
    part = target.partition("#")[0]
    return _norm(part) if part.startswith("/") else _norm((Path(rel).parent / part).as_posix())


def _relative(rel: str, dest: str) -> str:
    return Path(os.path.relpath(dest, Path(rel).parent.as_posix() or ".")).as_posix()


def _moved(table: Dict[str, str], f: Finding) -> Optional[Edit]:
    base = Path(f.file).parent
    if f.kind == "link":
        part, _, anchor = f.claim.partition("#")
        new = table.get(_link_dest(f.file, f.claim))
        if new is None:
            return None
        return Edit(f, f"]({f.claim}", f"]({part.startswith('/') and '/' + new or _relative(f.file, new)}{anchor and '#' + anchor})")
    if f.kind == "path":
        if f.claim in table:
            return Edit(f, f"`{f.claim}`", f"`{table[f.claim]}`")
        joined = _norm((base / f.claim).as_posix())
        return Edit(f, f"`{f.claim}`", f"`{_relative(f.file, table[joined])}`") if joined in table else None
    name = NOW.match(f.now)
    if f.kind == "command" and name and f.now.endswith("does not exist") and name.group(1) in table:
        return Edit(f, name.group(1), table[name.group(1)])
    return None


def _renamed_cli(f: Finding) -> Optional[Edit]:
    use = USE.fullmatch(f.fix)
    gone = re.search(r"has no (?:flag|subcommand) (\S+)$", f.now)
    if not (use and gone) or f.fix.startswith("use one of"):
        return None
    return Edit(f, gone.group(1), use.group(1))


def _drifted(f: Finding) -> Optional[Edit]:
    write, count = WRITE.fullmatch(f.fix), COUNT.fullmatch(f.claim)
    if not (write and count and write.group(1).isdigit()):
        return None
    number = int(write.group(1))
    text = f"{number:,}" if "," in count.group(1) else str(number)
    return Edit(f, f.claim, text + count.group(2))


def plan(ctx: Ctx, table: Dict[str, str], findings: List[Finding]) -> List[Edit]:
    out: List[Edit] = []
    for f in findings:
        if ctx.is_record(f.file):
            continue
        edit = _moved(table, f) if f.kind in ("link", "path", "command") else None
        if edit is None and f.kind in ("command", "flag"):
            edit = _renamed_cli(f)
        if edit is None and f.kind == "count":
            edit = _drifted(f)
        if edit and edit.new.isascii() and edit.old != edit.new:
            out.append(edit)
    return out


def _write_edits(wt: Path, rel: str, edits: List[Edit]) -> int:
    with open(wt / rel, encoding="utf-8", newline="") as handle:
        lines = handle.read().splitlines(keepends=True)
    done = 0
    for e in edits:
        at = e.finding.line - 1
        if at < len(lines) and e.old in lines[at]:
            lines[at] = lines[at].replace(e.old, e.new, 1)
            done += 1
    if done:
        with open(wt / rel, "w", encoding="utf-8", newline="") as handle:
            handle.write("".join(lines))
    return done


def _key(f: Finding) -> Tuple[str, int, str]:
    return f.file, f.line, f.kind


def _gates(wt: Path) -> List[str]:
    failed = []
    for script, verb in GATES:
        if not (wt / script).is_file():
            continue
        try:
            done = subprocess.run([sys.executable, "-P", script, verb], cwd=wt, capture_output=True, check=False, timeout=LINT_TIMEOUT_S)
        except subprocess.TimeoutExpired:
            failed.append(script)
            continue
        if done.returncode:
            failed.append(script)
    return failed


def _restore(wt: Path, files: List[str]) -> None:
    if files:
        subprocess.run(["git", "-C", str(wt), "checkout", "-q", "--", *files], capture_output=True, check=False)


def fix(wt: Path, name: str, enabled: bool, findings: List[Finding], screen: Screen) -> Outcome:
    """Applies the planned edits in the worktree; a file whose edits leave a finding in place, add one, or break a docs gate is restored."""
    if not enabled:
        return Outcome({}, {}, 0, len(findings))
    ctx = Ctx(wt, doc_check.tracked_files(wt), doc_check.config(name))
    edits = plan(ctx, renames(wt, ctx.tracked_set), findings)
    by_file: Dict[str, List[Edit]] = {}
    for e in edits:
        by_file.setdefault(e.finding.file, []).append(e)
    kept, dropped = screen(sorted(by_file))
    baseline = set(_gates(wt))
    changed = {rel: _write_edits(wt, rel, by_file[rel]) for rel in kept}
    changed = {rel: n for rel, n in changed.items() if n}
    after = doc_check.check(Ctx(wt, doc_check.tracked_files(wt), doc_check.config(name)), [])
    before_keys = {_key(f) for f in findings}
    bad: Dict[str, str] = {}
    for rel in changed:
        fixed = {_key(e.finding) for e in by_file[rel]}
        mine = [f for f in after if f.file == rel]
        if any(_key(f) in fixed for f in mine):
            bad[rel] = "a finding stays after its fix"
        elif any(_key(f) not in before_keys for f in mine):
            bad[rel] = "its fix adds a finding"
    _restore(wt, sorted(bad))
    for rel in bad:
        changed.pop(rel)
    if changed and set(_gates(wt)) - baseline:
        _restore(wt, sorted(changed))
        bad.update({rel: "a docs gate fails with its fix" for rel in changed})
        changed = {}
    fixable = sum(1 for e in edits if e.finding.file in changed)
    return Outcome(changed, {**dropped, **bad}, fixable, len(findings) - fixable)
