"""Causes a week's findings and fix notes repeat in 3+ pull requests, from the dispatcher's job records, no model (ADR-0240)."""

import json
import os
import re
import sys
from collections import Counter, defaultdict
from datetime import datetime, timedelta
from pathlib import Path
from typing import Callable, Dict, Iterable, List, NamedTuple, Optional, Sequence, Tuple

from agent_tools.mistakes import _LEG, _TICKS, _WORD, STOP
from tasks import profile_pin, replace_retry
from tasks.projects import projects_path

BLOCK = "check_candidates"
BLOCK_KEYS = {"weekly", "covered"}
DEFAULT_MIN, DEFAULT_DAYS, SEND_LINES = 3, 7, 5
KEPT_FILE = "check-candidates.json"
PRE_READ, HAND_READ, CI, NOTE = "pre-read", "hand-read", "ci", "note"
NEW, GROWING, LISTED = "new", "growing", "listed"
RESTATED = ("pre-read", "read list")
AGGREGATE = ("ci-ok", "ci-result")
QUOTE, SEND_QUOTE = 160, 90
COMMON_SHARE = 20
ANY_FILE = "any file"
_RULE = re.compile(
    r"(?i:\b(?:ruff|flake8|pylint|pyflakes|pycodestyle|shellcheck|mypy|msvc|noqa)\b)[\s:`(]*([A-Z]{1,3}\d{3,4})\b"
    r"|\b(report[A-Z][A-Za-z]+)\b"
    r"|\b((?:bugprone|readability|modernize|performance|cppcoreguidelines|misc|cert|google|clang-analyzer|portability|hicpp"
    r"|concurrency)-[a-z][\w.-]*[a-z0-9])\b")
_PATH = re.compile(r"(?<![\w/.-])((?:[\w.-]+/)+[\w.-]+\.[A-Za-z]\w*)")
_PARTS = re.compile(r"(?:^|\s)\(\d{1,2}\)\s|^\s*\d{1,2}[.)]\s", re.MULTILINE)
_DIGITS = re.compile(r"\d+")
_CODE_NAME = re.compile(r"(?=[\w.:()]*(?:_|\.|::|\(\)|[a-z][A-Z]))[A-Za-z_][\w.:]*(?:\(\))?")
_NOISE = re.compile(r"(?<![\w/.-])(?:[\w.-]+/)*[\w.-]+\.[A-Za-z]\w*(?::\d+(?:-\d+)?)?|#\d+|\b[0-9a-f]{7,40}\b|`[^`\n]*`")

Notify = Callable[[str, str], str]


class CandidatesError(Exception):
    """A block, a projects file or an argument cannot be used; the message names the fix."""


class Source(NamedTuple):
    project: str
    state_dir: Path
    covered: Tuple[Tuple[str, str], ...] = ()


class Block(NamedTuple):
    weekly: bool = False
    covered: Tuple[Tuple[str, str], ...] = ()


class Item(NamedTuple):
    project: str
    pr: Optional[int]
    source: str
    file: Optional[str]
    text: str
    at: datetime
    rule: Optional[str] = None

    @property
    def ident(self) -> Tuple[str, object]:
        return self.project, self.pr


class Group(NamedTuple):
    key: str
    count: int
    projects: List[str]
    prs: List[str]
    example: str
    sources: Dict[str, int]
    check: Optional[str] = None


def check_block(raw) -> Block:
    """A project's check_candidates block: {"weekly": true|false, "covered": [{"match": <regex on a cause>, "check": <the
    check that covers it>}]}; an absent block is weekly off with nothing covered."""
    if raw is None:
        return Block()
    if not isinstance(raw, dict) or set(raw) - BLOCK_KEYS:
        raise CandidatesError('the check_candidates block is an object with only "weekly" (true or false, default false) '
                              'and "covered" ([{"match": "<regex on a cause>", "check": "<the check that covers it>"}])')
    weekly, covered = raw.get("weekly", False), raw.get("covered", [])
    if not isinstance(weekly, bool) or not isinstance(covered, list):
        raise CandidatesError('check_candidates: "weekly" is true or false and "covered" is a list')
    for one in covered:
        if not (isinstance(one, dict) and set(one) == {"match", "check"} and all(isinstance(v, str) and v for v in one.values())):
            raise CandidatesError('check_candidates: each "covered" entry is {"match": "<regex on a cause>", "check": "<the check>"}')
        try:
            re.compile(one["match"])
        except re.error as exc:
            raise CandidatesError(f'check_candidates: "{one["match"]}" is not a regex: {exc}') from None
    return Block(weekly, tuple((one["match"], one["check"]) for one in covered))


def _at(text: object) -> Optional[datetime]:
    try:
        got = datetime.fromisoformat(str(text).replace("Z", "+00:00"))
    except ValueError:
        return None
    return got if got.tzinfo else got.astimezone()


def _load(path: Path) -> Tuple[Optional[dict], str]:
    """(the record, "") or (None, why it cannot be read)."""
    try:
        got = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        return None, " ".join(str(exc).split())[:160]
    return (got, "") if isinstance(got, dict) else (None, "not a JSON object")


def _pr(value) -> Optional[int]:
    return value if isinstance(value, int) and not isinstance(value, bool) else None


def rule_of(text: str) -> Optional[str]:
    """The lint code (after the linter's name), pyright rule or clang-tidy check a text names first."""
    m = _RULE.search(text)
    return next((g for g in m.groups() if g), None) if m else None


def file_of(text: str) -> Optional[str]:
    m = _PATH.search(text)
    return m.group(1) if m else None


def parts(note: str) -> List[str]:
    """A note's numbered items, each one claim; the whole note when it has fewer than two."""
    pieces = [" ".join(p.split()) for p in _PARTS.split(note)]
    pieces = [p for p in pieces if len(p.split()) >= 4]
    return pieces if len(pieces) >= 2 else [" ".join(note.split())]


def _finding(project: str, pr, source: str, f, at: datetime) -> Optional[Item]:
    if not isinstance(f, dict):
        return None
    text = next((f[k] for k in ("problem", "claim") if isinstance(f.get(k), str) and f[k].strip()), None)
    if text is None:
        return None
    name = f.get("file") if isinstance(f.get("file"), str) and f["file"].strip() else file_of(text)
    return Item(project, _pr(f.get("pr", pr)), source, name, " ".join(text.split()), at, rule_of(text))


def job_items(src: Source, since: datetime, until: datetime) -> Tuple[List[Item], List[str]]:
    """The pre-read findings, the red CI rounds' failed jobs and the fix notes a person or the coordinator wrote, of each
    job record in the window; one line per record that cannot be read."""
    out, notes = [], []
    for path in sorted((src.state_dir / "jobs").glob("*.json")):
        rec, why = _load(path)
        if rec is None:
            notes.append(f"unreadable {src.project} jobs/{path.name}: {why}")
            continue
        pre = rec.get("pre_read") if isinstance(rec.get("pre_read"), dict) else {}
        at = _at(pre.get("at"))
        if at and since <= at <= until and isinstance(pre.get("findings"), list):
            out += [it for it in (_finding(src.project, pre.get("pr", rec.get("pr")), PRE_READ, f, at) for f in pre["findings"]) if it]
        started = _at(rec.get("started"))
        if not (started and since <= started <= until and rec.get("kind") == "fix"):
            continue
        for failed in rec.get("start_failed") or []:
            job = _LEG.sub("", str((failed or {}).get("job") or "")).strip() if isinstance(failed, dict) else ""
            if job and job not in AGGREGATE:
                step = str(failed.get("step") or "").strip()
                cause = f"{job}: {step}" if step else job
                out.append(Item(src.project, _pr(rec.get("pr")), CI, None, f"CI {cause}", started, f"ci {cause}"))
        note = rec.get("owner_note")
        if isinstance(note, str) and note.strip() and rec.get("start_cause") not in RESTATED:
            out += [Item(src.project, _pr(rec.get("pr")), NOTE, file_of(p), p, started, rule_of(p)) for p in parts(note)]
    return out, notes


def hand_items(src: Source, since: datetime, until: datetime) -> Tuple[List[Item], List[str]]:
    """The findings of each hand-read record (the headless read's and the coordinator's) in the window."""
    out, notes = [], []
    for path in sorted((src.state_dir / "hand_reads").glob("pr-*/*.json")):
        rec, why = _load(path)
        if rec is None:
            notes.append(f"unreadable {src.project} hand_reads/{path.parent.name}/{path.name}: {why}")
            continue
        at = _at(rec.get("at"))
        if at and since <= at <= until and isinstance(rec.get("findings"), list):
            out += [it for it in (_finding(src.project, rec.get("pr"), HAND_READ, f, at) for f in rec["findings"]) if it]
    return out, notes


def pattern(name: str) -> str:
    """A file as its pattern: each run of digits a star, so measurements-70-71.md and measurements-80-81.md are one."""
    return _DIGITS.sub("*", name.replace("\\", "/").lstrip("/"))


def phrases(text: str, pairs: bool = True) -> List[str]:
    """The code names a claim backticks (one with `_`, `.`, `::`, `()` or an inner capital, not a plain word), then each
    pair of adjacent content words once its paths, line cites, pull request numbers and hashes are cut."""
    names = [t for t in _TICKS.findall(text) if _CODE_NAME.fullmatch(t)]
    plain = _NOISE.sub(" ", text)
    words = [w[:-1] if len(w) > 4 and w.endswith("s") and not w.endswith(("ss", "us", "is")) else w
             for w in _WORD.findall(plain.lower())]
    words = [None if w in STOP else w for w in words]
    two = [f"{a} {b}" for a, b in zip(words, words[1:]) if a and b and a != b] if pairs else []
    return list(dict.fromkeys([*names, *two]))


def _split(members: List[Item], minimum: int, pairs: bool, common: frozenset) -> Tuple[Dict[str, List[Item]], List[Item]]:
    """Members keyed by the rarest phrase that still repeats in `minimum` pull requests, a code name before a pair; a
    phrase in `common` keys nothing. The members with no such phrase come back apart."""
    seen: Dict[str, set] = defaultdict(set)
    for it in members:
        for t in phrases(it.text, pairs):
            seen[t].add(it.ident)
    keyed, rest = defaultdict(list), []
    for it in members:
        best = min(((" " in t, len(seen[t]), t) for t in phrases(it.text, pairs)
                    if len(seen[t]) >= minimum and t not in common), default=None)
        if best:
            keyed[best[2]].append(it)
        else:
            rest.append(it)
    return keyed, rest


def boilerplate(items: Sequence[Item]) -> frozenset:
    """The phrases in more than one in COMMON_SHARE of all the pull requests read (and in more than COMMON_SHARE of
    them): the words every note uses ("pull request"), which name no cause."""
    seen: Dict[str, set] = defaultdict(set)
    for it in items:
        for t in phrases(it.text):
            seen[t].add(it.ident)
    total = len({it.ident for it in items})
    return frozenset(t for t, who in seen.items() if len(who) > COMMON_SHARE and len(who) * COMMON_SHARE > total)


def group(items: Sequence[Item], minimum: int) -> List[Tuple[str, List[Item]]]:
    """Items that share a cause: the rule name, lint code or CI job first; then a file pattern with the phrase its items
    share; then, for the rest, a code name shared across files. A cause is kept at `minimum` pull requests."""
    keyed: Dict[str, List[Item]] = defaultdict(list)
    by_file: Dict[str, List[Item]] = defaultdict(list)
    pool: List[Item] = []
    common = boilerplate(items)
    for it in items:
        if it.rule:
            keyed[it.rule if it.rule.startswith("ci ") else f"rule {it.rule}"].append(it)
        elif it.file:
            by_file[pattern(it.file)].append(it)
        else:
            pool.append(it)
    for name, members in by_file.items():
        found, rest = _split(members, minimum, True, common)
        for phrase, got in found.items():
            keyed[f"{name}: {phrase}"] += got
        pool += rest
    found, _ = _split(pool, minimum, False, common)
    for phrase, got in found.items():
        keyed[f"{ANY_FILE}: {phrase}"] += got
    out = [(key, got) for key, got in keyed.items() if len({it.ident for it in got}) >= minimum]
    return sorted(out, key=lambda kg: (-len({it.ident for it in kg[1]}), kg[0]))


def _label(it: Item, many: bool) -> str:
    number = f"#{it.pr}" if it.pr is not None else "no PR"
    return f"{it.project}{number}" if many else number


def as_group(key: str, members: List[Item], check: Optional[str] = None) -> Group:
    projects = sorted({it.project for it in members})
    newest = sorted(members, key=lambda it: (it.at, it.pr if it.pr is not None else -1))
    prs = list(dict.fromkeys(_label(it, len(projects) > 1) for it in newest))
    quote = newest[-1].text
    quote = quote if len(quote) <= QUOTE else quote[:QUOTE - 3].rstrip() + "..."
    return Group(key, len({it.ident for it in members}), projects, prs, quote, dict(Counter(it.source for it in members)), check)


def covering(key: str, covered: Iterable[Tuple[str, str]]) -> Optional[str]:
    return next((check for match, check in covered if re.search(match, key)), None)


def mine(srcs: Sequence[Source], since: datetime, until: datetime, minimum: int = DEFAULT_MIN
         ) -> Tuple[List[Group], List[Group], List[str]]:
    """(the groups no check covers, the groups a check covers, one line per record or project that cannot be read)."""
    items, notes = [], []
    for src in srcs:
        for reader in (job_items, hand_items):
            got, told = reader(src, since, until)
            items += got
            notes += told
    covered = [c for src in srcs for c in src.covered]
    groups = [as_group(key, got, covering(key, covered)) for key, got in group(items, minimum)]
    return [g for g in groups if not g.check], [g for g in groups if g.check], notes


def kept_path(state_dir: Path) -> Path:
    return state_dir / KEPT_FILE


def read_kept(state_dir: Path) -> dict:
    """{"week": the ISO week of the last weekly run, "listed": {cause: its count when last named}}; empty when the file is
    absent or unreadable, so its causes are named again."""
    try:
        got = json.loads(kept_path(state_dir).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {"week": None, "listed": {}}
    listed = got.get("listed") if isinstance(got, dict) else None
    return {"week": got.get("week") if isinstance(got, dict) else None,
            "listed": {k: v for k, v in listed.items() if isinstance(v, int)} if isinstance(listed, dict) else {}}


def write_kept(state_dir: Path, kept: dict) -> None:
    path = kept_path(state_dir)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f"{path.name}.{os.getpid()}.tmp")
    tmp.write_text(json.dumps(kept, indent=1, sort_keys=True), encoding="utf-8")
    replace_retry.replace(tmp, path)


def status(g: Group, listed: Dict[str, int]) -> str:
    if g.key not in listed:
        return NEW
    return GROWING if g.count > listed[g.key] else LISTED


def week_of(now: datetime) -> str:
    year, week, _ = now.isocalendar()
    return f"{year}-W{week:02d}"


def line(g: Group, state: str) -> str:
    made = ", ".join(f"{k} {v}" for k, v in sorted(g.sources.items()))
    return (f'{g.count}x {g.key} [{state}] | {", ".join(g.projects)} | {" ".join(g.prs)} | {made} | e.g. "{g.example}"')


def describe(groups: List[Group], left: List[Group], notes: List[str], listed: Dict[str, int], minimum: int, days: int) -> List[str]:
    named = [(g, status(g, listed)) for g in groups]
    fresh = [(g, s) for g, s in named if s != LISTED]
    old = len(named) - len(fresh)
    head = (f"check candidates, last {days} days: {len(fresh)} new or growing cause(s) in {minimum} or more pull requests"
            + (f", {old} listed before and not grown" if old else ""))
    return [head, *(line(g, s) for g, s in fresh),
            *(f"left out, {g.check} covers it: {g.key} ({g.count}x)" for g in left), *notes]


def send_lines(project: str, week: str, fresh: List[Group], unread: int, days: int) -> List[str]:
    """At most SEND_LINES lines: the head, then each group, the last line naming the command when more groups are left."""
    head = (f"check candidates {project}, {week}, last {days} days: {len(fresh)} new or growing cause(s) in {DEFAULT_MIN} or "
            f"more pull requests" + (f"; {unread} record(s) unreadable" if unread else ""))
    shown = fresh if len(fresh) < SEND_LINES else fresh[:SEND_LINES - 2]
    rows = [f'{g.count}x {g.key} ({" ".join(g.prs[:4])}): "{g.example[:SEND_QUOTE]}"' for g in shown]
    more = ([f"and {len(fresh) - len(shown)} more: python -m agent_tools check-candidates --project {project}"]
            if len(shown) < len(fresh) else [])
    return [head, *rows, *more]


def _entries(path: Optional[Path]) -> dict:
    where = Path(path or projects_path())
    try:
        got = json.loads(profile_pin.read_path(where).read_text(encoding="utf-8"))["projects"]
    except (OSError, ValueError, KeyError, TypeError) as exc:
        raise CandidatesError(f"the projects file {where} cannot be read: {exc}") from None
    if not isinstance(got, dict):
        raise CandidatesError(f'the projects file {where} has no "projects" object')
    return got


def sources(names: Optional[Sequence[str]], path: Optional[Path] = None) -> Tuple[List[Source], List[str]]:
    """The named projects (default every one with a dispatch block) with their state folders and covered checks; a project
    whose dispatch or check_candidates block does not load is one line, never an empty source."""
    from tasks import dispatch_config

    entries = _entries(path)
    wanted = list(names) if names else [n for n, e in entries.items() if isinstance(e, dict) and e.get("dispatch") is not None]
    out, notes = [], []
    for name in wanted:
        try:
            block = check_block((entries.get(name) or {}).get(BLOCK) if isinstance(entries.get(name), dict) else None)
            out.append(Source(name, dispatch_config.load(name, path).state_dir, block.covered))
        except (CandidatesError, dispatch_config.DispatchError) as exc:
            notes.append(f"unread project {name}: {exc}")
    return out, notes


def weekly(cfg, notify: Optional[Notify], now: datetime, say: Callable[[str], None],
           entries: Optional[dict] = None, srcs: Optional[List[Source]] = None) -> None:
    """The weekly run from `dispatch nightly`: with the project's check_candidates.weekly on and no run yet in this ISO
    week, the new or growing causes that count the project, over every dispatch project's records of the last DEFAULT_DAYS
    days, said and, with a notifier, sent to report_to in at most SEND_LINES lines; a week with nothing new and nothing
    unreadable sends nothing. A week is kept once its lines are sent or it had none to send."""
    notes: List[str] = []
    kept, week = read_kept(cfg.state_dir), week_of(now)
    try:
        entry = (_entries(cfg.projects_file) if entries is None else entries).get(cfg.project)
        if not check_block(entry.get(BLOCK) if isinstance(entry, dict) else None).weekly or kept["week"] == week:
            return
        if srcs is None:
            srcs, notes = sources(None, cfg.projects_file)
    except CandidatesError as exc:
        say(f"check candidates: {exc}")
        return
    groups, _, told = mine(srcs, now - timedelta(days=DEFAULT_DAYS), now)
    notes += told
    fresh = [g for g in groups if cfg.project in g.projects and status(g, kept["listed"]) != LISTED]
    lines = send_lines(cfg.project, week, fresh, len(notes), DEFAULT_DAYS)
    for row in lines:
        say(row)
    if notify is None:
        return
    if fresh or notes:
        got = notify(f"check-candidates-{cfg.project}-{week}", "\n".join(lines))
        if got.startswith("notify:"):
            say(got)
            return
    write_kept(cfg.state_dir, {"week": week, "listed": {**kept["listed"], **{g.key: g.count for g in fresh}}})


def main(args) -> int:
    try:
        if args.min < 2 or args.days < 1:
            raise CandidatesError("--min is 2 or more and --days 1 or more")
        srcs, notes = sources(args.project or None)
    except CandidatesError as exc:
        print(f"cannot list the check candidates: {exc}", file=sys.stderr)
        return 2
    now = datetime.now().astimezone()
    groups, left, told = mine(srcs, now - timedelta(days=args.days), now, args.min)
    notes += told
    listed: Dict[str, int] = {}
    for src in srcs:
        for key, count in read_kept(src.state_dir)["listed"].items():
            listed[key] = max(count, listed.get(key, 0))
    if args.json:
        print(json.dumps({"groups": [{**g._asdict(), "status": status(g, listed)} for g in groups],
                          "covered": [g._asdict() for g in left], "unreadable": notes}, indent=1))
    else:
        print("\n".join(describe(groups, left, notes, listed, args.min, args.days)))
    return 1 if notes else 0
