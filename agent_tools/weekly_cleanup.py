"""A project's weekly no-model cleanup: the prose, stale-pin and doc-check findings of its trunk, the mechanical prose fixes on one branch, and the pull request body."""

import json
import re
import sys
from datetime import date
from pathlib import Path
from typing import Dict, List, NamedTuple, Optional, Set, Tuple

from agent_tools import (
    VERSION,
    dead_code,
    doc_check,
    doc_fix,
    drift_pr,
    lane_config,
    precheck,
    prose_check,
    py_scope,
    stale_pins,
    unslop,
)
from agent_tools.doc_claims import Ctx, Finding
from tasks import profile_pin, stop_writes
from tasks.projects import Project, ProjectError, _glob, load_project, projects_path

KEYS = {"trunk", "days", "branch", "exclude", "max_files", "compile_db", "compile_cmd"}
DEFAULT_MAX_FILES = 10
DEFAULT_DAYS = 7
DEFAULT_BRANCH = "cleanup/weekly"
BRANCH = re.compile(r"[A-Za-z0-9][A-Za-z0-9._/-]*")
LIST_CAP = 40
SHOWN_CHARS = 110
COMMIT_TIMEOUT_S = 600
CODE_SPAN = re.compile(r"(`[^`\n]*`)")
NON_KEYBOARD = "non-keyboard character"
MESSAGE = "chore(docs): replace characters a US keyboard cannot type"
PIN_MESSAGE = "chore(tests): follow a renamed message in the tests that pin the old text"
DEAD_MESSAGE = "chore(drift): remove unreferenced static functions and unused includes the unit compiles without"
DOCS_MESSAGE = "docs: follow a moved path, a renamed flag and a drifted count in the docs"
BOTH_MESSAGE = "chore(drift): replace non-keyboard characters and follow renamed messages in tests"
SAFE = str.maketrans({0x2026: "...", 0x201C: '"', 0x201D: '"', 0x2018: "'", 0x2019: "'", 0x00A0: " ", 0x202F: " ",
                      0x2009: " ", 0x2212: "-"})


class CleanupError(Exception):
    """A project or checkout the cleanup cannot run on; the message names the fix."""


class Config(NamedTuple):
    trunk: str
    days: int
    branch: str
    docs: bool
    exclude: Tuple[str, ...] = ()
    max_files: int = DEFAULT_MAX_FILES
    compile_db: str = ""
    compile_cmd: Tuple[str, ...] = ()


class Report(NamedTuple):
    base: str
    head: str
    prose: List[prose_check.Hit]
    pins: stale_pins.Stale
    docs: List[Finding]
    docs_run: bool
    dead: List[dead_code.Dead] = []


class Change(NamedTuple):
    path: str
    line: int
    kind: str
    old: str = ""
    new: str = ""


class Result(NamedTuple):
    cfg: Config
    name: str
    report: Report
    fixed: Dict[str, int]
    branch: str
    sha: str
    worktree: str
    dropped: Dict[str, str] = {}
    changes: Tuple[Change, ...] = ()
    kind: str = "prose"
    docfix: Tuple[int, int] = (0, 0)
    refused: Tuple[str, ...] = ()


def config(proj: Project, days: int = 0) -> Config:
    """The project's weekly_cleanup block (trunk required, days and branch optional) and its worktrees folder."""
    try:
        entry = json.loads(profile_pin.read_path(projects_path()).read_text(encoding="utf-8"))["projects"][proj.name]
    except (OSError, ValueError, KeyError):
        raise CleanupError(f"cannot read {proj.name}'s entry in projects.json") from None
    block = entry.get("weekly_cleanup")
    trunk = block.get("trunk") if isinstance(block, dict) else None
    if not isinstance(trunk, str) or not trunk:
        raise CleanupError(f"{proj.name} has no weekly_cleanup.trunk: add \"weekly_cleanup\": {{\"trunk\": \"origin/main\"}} "
                           f"to its entry in projects.json")
    if set(block) - KEYS:
        raise CleanupError(f"{proj.name}'s weekly_cleanup block takes only {', '.join(sorted(KEYS))}")
    window = days or block.get("days", DEFAULT_DAYS)
    branch = block.get("branch", DEFAULT_BRANCH)
    if isinstance(window, bool) or not isinstance(window, int) or window < 1:
        raise CleanupError(f"{proj.name}'s weekly_cleanup.days is a whole number of days, 1 or more")
    if not isinstance(branch, str) or not BRANCH.fullmatch(branch):
        raise CleanupError(f"{proj.name}'s weekly_cleanup.branch is a branch-name prefix such as {DEFAULT_BRANCH}")
    if proj.worktrees is None:
        raise CleanupError(f"{proj.name} names no worktrees folder: add \"worktrees\": \"<folder>\" to its entry in projects.json")
    exclude = block.get("exclude", [])
    if not isinstance(exclude, list) or not all(isinstance(g, str) and g for g in exclude):
        raise CleanupError(f"{proj.name}'s weekly_cleanup.exclude is a list of path globs no fix may touch")
    cap = block.get("max_files", DEFAULT_MAX_FILES)
    if isinstance(cap, bool) or not isinstance(cap, int) or cap < 1:
        raise CleanupError(f"{proj.name}'s weekly_cleanup.max_files is a whole number of files, 1 or more")
    compile_db = block.get("compile_db") or _lane_compile_db(proj)
    compile_cmd = block.get("compile_cmd", [])
    if not isinstance(compile_db, str) or not isinstance(compile_cmd, list) or not all(isinstance(a, str) and a for a in compile_cmd):
        raise CleanupError(f"{proj.name}'s weekly_cleanup.compile_db is a path and compile_cmd a list of arguments with {{file}} for the source")
    safety = (entry.get("coordination") or {}).get("safety_globs", [])
    if not isinstance(safety, list):
        raise CleanupError(f"{proj.name}'s coordination.safety_globs is a list of path globs")
    return Config(trunk, window, branch, "doc_check" in entry, tuple(safety) + tuple(exclude), cap, compile_db, tuple(compile_cmd))


def _lane_compile_db(proj: Project) -> str:
    try:
        return str(lane_config.precheck(proj).get("compile_db", ""))
    except lane_config.LaneConfigError:
        return ""


def window(proj: Project, cfg: Config) -> Tuple[str, str]:
    """(base, head): the trunk's tip and its newest commit at least cfg.days old."""
    try:
        head = proj.git("rev-parse", "--verify", "--quiet", f"{cfg.trunk}^{{commit}}").strip()
    except ProjectError:
        raise CleanupError(f"{cfg.trunk} is not a ref of {proj.root}: run git fetch there, or fix weekly_cleanup.trunk") from None
    base = proj.git("rev-list", "-1", f"--before={cfg.days} days ago", head).strip()
    if not base:
        raise CleanupError(f"{cfg.trunk} has no commit older than {cfg.days} days: pass --days with a smaller number")
    return base, head


def _git(repo: str) -> stale_pins.Git:
    return lambda args: precheck.run_process(["git", "--no-optional-locks", "-C", repo, *args], repo, None)


def doc_findings(wt: Path, name: str, enabled: bool) -> List[Finding]:
    if not enabled:
        return []
    try:
        ctx = Ctx(wt, doc_check.tracked_files(wt), doc_check.config(name))
    except doc_check.DocCheckError as exc:
        raise CleanupError(str(exc)) from None
    return doc_check.check(ctx, [])


def gather(wt: Path, name: str, cfg: Config, base: str, head: str) -> Report:
    """The three finders over base..head (prose and pins) and the whole tree (doc check), in the worktree."""
    answer = unslop.find(str(wt), f"{base}..{head}", messages=False)
    pins = stale_pins.find(_git(str(wt)), answer.base, answer.head)
    return Report(answer.base, answer.head, answer.hits, pins, doc_findings(wt, name, cfg.docs), cfg.docs)


def mechanical(line: str) -> str:
    """The line with each character that has one keyboard form replaced, outside code spans."""
    return "".join(p if i % 2 else p.translate(SAFE) for i, p in enumerate(CODE_SPAN.split(line)))


def apply_fixes(wt: Path, hits: List[prose_check.Hit]) -> Dict[str, int]:
    """Rewrites the flagged lines of each file in place, line endings kept; the count of lines changed per file."""
    wanted: Dict[str, Set[int]] = {}
    for hit in hits:
        if hit.rule == NON_KEYBOARD:
            wanted.setdefault(hit.path, set()).add(hit.line)
    changed: Dict[str, int] = {}
    for path, numbers in sorted(wanted.items()):
        with open(wt / path, encoding="utf-8", newline="") as handle:
            lines = handle.read().splitlines(keepends=True)
        count = 0
        for number in numbers:
            fixed = mechanical(lines[number - 1])
            count += fixed != lines[number - 1]
            lines[number - 1] = fixed
        if count:
            with open(wt / path, "w", encoding="utf-8", newline="") as handle:
                handle.write("".join(lines))
            changed[path] = count
    return changed


def _refusal(hit: stale_pins.Hit, new: str, names: Optional[List[str]]) -> str:
    why = ("the file would no longer parse" if names is None
           else f"it would read {', '.join(names)}, which the scope it lands in does not bind")
    return f"`{hit.path}:{hit.line}` {_shown(hit.literal)!r} to {_shown(new)!r} left alone: {why}"


def apply_pins(wt: Path, stale: stale_pins.Stale, allowed: List[str], refused: Optional[List[str]] = None) -> Dict[str, int]:
    """Replaces an old string literal with its one new form on each listed test line of the allowed files; lines changed per file.
    In a Python file a replacement that makes the line read a name its scope does not bind, or that breaks the parse, is
    refused (py_scope.unbound) and named in refused."""
    changed: Dict[str, int] = {}
    for hit in stale.hits:
        new = stale.renames.get(hit.literal)
        if new is None or hit.path not in allowed:
            continue
        with open(wt / hit.path, encoding="utf-8", newline="") as handle:
            lines = handle.read().splitlines(keepends=True)
        quoted = '"' + hit.literal + '"'
        if len(lines) < hit.line or quoted not in lines[hit.line - 1]:
            continue
        before = "".join(lines)
        lines[hit.line - 1] = lines[hit.line - 1].replace(quoted, '"' + new + '"')
        names = py_scope.unbound(before, "".join(lines), hit.line) if hit.path.endswith(".py") else []
        if names != []:
            if refused is not None:
                refused.append(_refusal(hit, new, names))
            continue
        with open(wt / hit.path, "w", encoding="utf-8", newline="") as handle:
            handle.write("".join(lines))
        changed[hit.path] = changed.get(hit.path, 0) + 1
    return changed


HUNK = re.compile(r"@@ -\d+(?:,(\d+))? \+(\d+)(?:,(\d+))? @@")
KINDS = {"keyboard": "characters a US keyboard cannot type replaced with their keyboard form",
         "string": "a string a hunk renamed, followed in a test",
         "both": "both of those on one line"}


def _kind(old: str, new: str) -> Tuple[str, str, str]:
    """(kind, old string, new string) of one changed line: the keyboard fix, a followed string, or both."""
    typed = mechanical(old)
    if typed != old and typed == new:
        return "keyboard", "", ""
    for was, now, kind in ((old, new, "string"), (typed, new, "both")):
        a, b = stale_pins._pair(was, now)
        if a:
            return kind, a, b
    return "other", "", ""


def diff_changes(diff: str) -> Tuple[Change, ...]:
    """One Change per line a commit's zero-context diff changes, named by kind from the line pair itself."""
    out: List[Change] = []
    path, header, start = "", False, 0
    gone: List[str] = []
    came: List[str] = []

    def close() -> None:
        for n, new in enumerate(came):
            paired = len(gone) == len(came)
            out.append(Change(path, start + n, *(_kind(gone[n], new) if paired else ("other", "", ""))))
        gone.clear()
        came.clear()

    for line in diff.splitlines():
        if line.startswith("diff --git ") or line.startswith("@@"):
            close()
        if line.startswith("diff --git "):
            header = True
        elif header and line.startswith("+++ "):
            path = line[4:].removeprefix("b/")
        elif line.startswith("@@"):
            header = False
            match = HUNK.match(line)
            start = int(match.group(2)) if match else 0
        elif not header and line[:1] == "-":
            gone.append(line[1:])
        elif not header and line[:1] == "+":
            came.append(line[1:])
    close()
    return tuple(out)


def screen(files: List[str], cfg: Config) -> Tuple[List[str], Dict[str, str]]:
    """(kept, dropped): the files a fix may change, at most cfg.max_files, and each other file with its reason."""
    patterns = [(g, _glob(g)) for g in cfg.exclude]
    kept: List[str] = []
    dropped: Dict[str, str] = {}
    for path in sorted(files):
        hit = next((g for g, p in patterns if p.fullmatch(path)), None)
        if hit:
            dropped[path] = f"matches {hit}"
        elif len(kept) >= cfg.max_files:
            dropped[path] = f"over the {cfg.max_files}-file cap"
        else:
            kept.append(path)
    return kept, dropped


def land(proj: Project, wt: Path, cfg: Config, today: str, files: List[str], message: str = MESSAGE, kind: str = "prose") -> Tuple[str, str]:
    """(branch, sha): one commit of the files on a new branch in the worktree."""
    stop_writes.check("weekly-cleanup branch", proj.name)
    branch = f"{cfg.branch}/{today}" if kind == "prose" else f"{cfg.branch}/{kind}-{today}"
    try:
        proj.git("checkout", "-q", "-b", branch, cwd=wt)
    except ProjectError:
        raise CleanupError(f"branch {branch} exists in {proj.root}: delete it or set weekly_cleanup.branch to another prefix") from None
    try:
        proj.git("add", "--", *files, cwd=wt)
        proj.git("commit", "-q", "-m", message, cwd=wt, timeout=COMMIT_TIMEOUT_S)
    except ProjectError as exc:
        proj.git("checkout", "-q", "--detach", cwd=wt)
        proj.git("branch", "-D", branch)
        raise CleanupError(f"the cleanup commit failed ({exc}): set git user.name and user.email in {proj.root}, "
                           f"or fix what its commit hooks report") from None
    return branch, proj.git("rev-parse", "HEAD", cwd=wt).strip()


def run(proj: Project, cfg: Config, apply: bool, today: str, kind: str = "prose") -> Result:
    base, head = window(proj, cfg)
    try:
        wt = proj.add_worktree(head, f"cleanup-{today}")
    except ProjectError as exc:
        raise CleanupError(f"{exc}: remove a leftover worktree of that name, then run again") from None
    keep = False
    try:
        report = gather(wt, proj.name, cfg, base, head)
        fixed: Dict[str, int] = {}
        dropped: Dict[str, str] = {}
        message = MESSAGE
        by_pins: Dict[str, int] = {}
        refused: List[str] = []
        docfix = (0, 0)
        dead: List[dead_code.Dead] = []
        if kind == "dead-code":
            by_dead, dropped, dead = dead_code.fix(wt, cfg.compile_db, cfg.compile_cmd, lambda files: screen(files, cfg), apply)
            fixed = by_dead if apply else {}
            message = DEAD_MESSAGE
        elif kind == "docs":
            out = doc_fix.fix(wt, proj.name, cfg.docs, report.docs, lambda files: screen(files, cfg))
            fixed, dropped, message = (out.changed if apply else {}), out.dropped, DOCS_MESSAGE
            docfix = (out.fixable, out.report_only)
        elif apply:
            chars = {h.path for h in report.prose if h.rule == NON_KEYBOARD}
            pins = {h.path for h in report.pins.hits if h.literal in report.pins.renames}
            kept, dropped = screen(sorted(chars | pins), cfg)
            by_chars = apply_fixes(wt, [h for h in report.prose if h.path in kept])
            by_pins = apply_pins(wt, report.pins, kept, refused)
            fixed = {path: by_chars.get(path, 0) + by_pins.get(path, 0) for path in sorted(by_chars.keys() | by_pins.keys())}
            message = BOTH_MESSAGE if by_chars and by_pins else PIN_MESSAGE if by_pins else MESSAGE
        branch = sha = ""
        changes: Tuple[Change, ...] = ()
        if fixed:
            branch, sha = land(proj, wt, cfg, today, sorted(fixed), message, kind)
            keep = True
            changes = diff_changes(proj.git("-c", "core.quotePath=false", "diff", "-U0", "--no-renames", "--no-color", "HEAD~", "HEAD", cwd=wt))
            report = gather(wt, proj.name, cfg, base, "HEAD")
        return Result(cfg, proj.name, report._replace(dead=dead), fixed, branch, sha, str(wt) if keep else "", dropped,
                      changes, kind, docfix, tuple(refused))
    finally:
        if not keep:
            proj.git("worktree", "remove", "--force", str(wt), ok=(0, 128))


def _shown(text: str) -> str:
    return re.sub(r"[^\x20-\x7e]", lambda m: f"U+{ord(m.group()):04X}", text.strip())[:SHOWN_CHARS]


def rows(report: Report) -> Tuple[List[str], List[str], List[str]]:
    prose = [f"`{h.path}:{h.line}` {h.rule}: {h.fix}" + (f" ({_shown(h.text.split(': ', 1)[0])})" if h.rule == NON_KEYBOARD else "")
             for h in report.prose]
    pins = [_shown(line) for line in stale_pins.describe(report.pins)]
    docs = [_shown(doc_check.line_of(f)) for f in report.docs]
    return prose, pins, docs


def _section(title: str, items: List[str], note: str = "") -> List[str]:
    out = [f"### {title} ({len(items)})", ""]
    out += [f"- {i}" for i in items[:LIST_CAP]] or [note or "None."]
    if len(items) > LIST_CAP:
        out.append(f"- ... {len(items) - LIST_CAP} more: run the command with --json for each")
    return out + [""]


def _changed(changes: Tuple[Change, ...]) -> List[str]:
    """The Fixed lines of a prose branch, built from the commit's diff: a count per kind, then each changed line."""
    kinds = {k: sum(c.kind == k for c in changes) for k in (*KINDS, "other")}
    parts = [f"{n} {KINDS.get(k, 'changed another way')}" for k, n in kinds.items() if n]
    out = [f"{len(changes)} lines in {len({c.path for c in changes})} files: " + "; ".join(parts) + "."]
    for c in changes[:LIST_CAP]:
        what = f" {_shown(c.old)!r} to {_shown(c.new)!r}" if c.kind in ("string", "both") else ""
        out.append(f"- `{c.path}:{c.line}` {c.kind}{what}")
    if len(changes) > LIST_CAP:
        out.append(f"- ... {len(changes) - LIST_CAP} more: git diff the branch for each")
    return out


def body(result: Result, apply: bool) -> str:
    """The pull request body: what the branch fixes, then what is left for a hand fix."""
    rep, cfg = result.report, result.cfg
    count = sum(result.fixed.values())
    head = [f"Weekly cleanup of {result.name}: the deterministic findings on {cfg.trunk} at {rep.head[:12]}, "
            f"window {rep.base[:12]}..{rep.head[:12]} ({cfg.days} days). No model ran.", "", "## Fixed on this branch", ""]
    if result.fixed and result.kind == "dead-code":
        head.append(f"{count} removals in {len(result.fixed)} files, each kept only because its translation unit still compiles: "
                    f"static functions nothing references and includes whose names the file never uses.")
        head += [f"- `{d.path}:{d.line}` {d.kind} {d.name}" for d in rep.dead if d.fixed][:LIST_CAP]
    elif result.fixed and result.kind == "docs":
        head.append(f"{count} doc lines in {len(result.fixed)} files: a path a rename moved, a flag or subcommand the CLI renamed, "
                    f"a count the check computed. Each fix cleared its finding, and the doc check, docs_lint and docs_map pass after it.")
    elif result.fixed:
        head += _changed(result.changes)
    else:
        head.append("Nothing: no finding had a mechanical fix." if apply else "Nothing yet: this was a dry run, and --apply makes the branch.")
    if result.dropped:
        head += ["", f"Left alone, a fix would touch {len(result.dropped)} files a drift pull request may not change:"]
        head += [f"- `{p}`: {why}" for p, why in list(result.dropped.items())[:LIST_CAP]]
    prose, pins, docs = rows(rep)
    skipped = "" if rep.docs_run else "Did not run: add a doc_check block to the project's entry in projects.json."
    out = head + ["", "## Left for a hand fix", ""]
    unread = stale_pins.NOT_READ[:1].upper() + stale_pins.NOT_READ[1:] + "." if rep.pins.unread else ""
    out += (_section("Prose rules", prose) + _section("Stale pins", [] if unread else pins, unread)
            + _section("Doc check", docs, skipped))
    if result.refused:
        out += _section("Refused replacements", list(result.refused))
    if result.kind == "dead-code":
        out += _section("Dead code", [f"`{d.path}:{d.line}` {d.kind} {d.name}: {d.why}" for d in rep.dead if not d.fixed])
    return "\n".join(out).rstrip("\n") + "\n"


def digest(result: Result, apply: bool) -> List[str]:
    rep = result.report
    pins = len(rep.pins.hits) + len(rep.pins.more) + len(rep.pins.common)
    line = (f"weekly-cleanup {result.name} {rep.base[:12]}..{rep.head[:12]} ({result.cfg.days} days): {len(rep.prose)} prose, "
            + ("stale pins not read" if rep.pins.unread else f"{pins} stale pins") + f", {len(rep.docs)} doc-check"
            + ("" if rep.docs_run else " (doc check not configured)"))
    if result.kind == "dead-code":
        line += f"; dead code: {len(rep.dead)} findings, {sum(d.fixed for d in rep.dead)} {'removed' if result.branch else 'removable'}"
    if result.kind == "docs":
        line += f"; docs: {result.docfix[0]} fixable, {result.docfix[1]} report-only"
    if result.dropped:
        line += f"; {len(result.dropped)} files left alone ({', '.join(sorted(set(result.dropped.values())))})"
    if result.branch:
        return [line, f"fixed {sum(result.fixed.values())} lines in {len(result.fixed)} files on {result.branch} at {result.sha[:12]}",
                f"worktree: {result.worktree}", f"push: git -C {result.worktree} push -u origin {result.branch}"]
    return [line, "no branch: no finding had a mechanical fix" if apply else "dry run: --apply makes the branch"]


def main(args) -> int:
    """Exit 0 when the cleanup ran, whatever it found; 2 when the project or checkout cannot be used."""
    if getattr(args, "install", False):
        from tasks import job_install
        return job_install.command("weekly-cleanup", args.project, args.apply, getattr(args, "os", None))
    try:
        proj = load_project(args.project)
        cfg = config(proj, args.days)
        apply = args.apply or args.pr
        if args.pr and not proj.github:
            raise CleanupError(f"{proj.name} has no github repository: add " + chr(34) + "github" + chr(34) + ": " + chr(34) + "owner/name" + chr(34) + " to its entry in projects.json")
        if args.pr:
            open_now = drift_pr.open_prs(proj, cfg.branch)
            if open_now:
                print(drift_pr.skip_line(open_now))
                return 0
        result = run(proj, cfg, apply, date.today().isoformat(), args.kind)
    except (CleanupError, ProjectError, unslop.UnslopError, OSError, ValueError) as exc:
        print(f"cannot run the weekly cleanup: {exc}", file=sys.stderr)
        return 2
    text = body(result, apply)
    if args.body_file:
        Path(args.body_file).write_text(text, encoding="utf-8", newline="\n")
    lines = digest(result, apply)
    if args.pr and result.branch:
        rep = result.report
        try:
            number, sent = drift_pr.publish(proj, result.branch, result.worktree, cfg.trunk.split("/", 1)[-1], text,
                                            (len(rep.prose), len(rep.pins.hits) + len(rep.pins.more), len(rep.docs)))
        except (ProjectError, OSError) as exc:
            print("\n".join(lines), file=sys.stderr)
            print(f"cannot publish the drift branch: {exc}", file=sys.stderr)
            return 2
        lines = lines[:2] + sent
    if args.json:
        payload = {"version": VERSION, "project": result.name, "branch": result.branch, "sha": result.sha,
                   "worktree": result.worktree, "fixed": result.fixed, "dropped": result.dropped, "digest": lines, "body": text,
                   "prose": rows(result.report)[0], "pins": rows(result.report)[1], "pins_unread": result.report.pins.unread,
                   "docs": rows(result.report)[2], "kind": result.kind, "refused": list(result.refused),
                   "dead": [d._asdict() for d in result.report.dead]}
        print(json.dumps(payload, indent=1))
        return 0
    print("\n".join(lines if args.body_file else lines + ["", text.rstrip("\n")]))
    return 0
