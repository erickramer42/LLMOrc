"""Repeated mistakes mined from what a project already records, grouped by cause, each with a proposed check (ADR-0147)."""

import json
import re
import subprocess
import sys
from collections import Counter, defaultdict
from datetime import date, datetime, timezone, tzinfo
from pathlib import Path
from typing import Dict, List, NamedTuple, Optional

from agent_tools import review
from tasks import profile_pin
from tasks.board import records_dir
from tasks.projects import ProjectError, load_project, projects_path

HAND_CHECKS, REFUTATIONS, CI, COMMITS, FOLLOWUPS = "hand_checks", "refutations", "ci", "commits", "followups"
SOURCES = (HAND_CHECKS, REFUTATIONS, CI, COMMITS, FOLLOWUPS)
DEFAULT_MIN = 3
DEFAULT_LIMIT = 20
DEFAULT_PATTERN = r"^(fix|revert)"
DEFAULT_IGNORE = ("ci-result",)
BLOCK_KEYS = {"min", "trunk", "sources", "commit_pattern", "ignore_jobs", "checks"}
PROPOSALS = {
    HAND_CHECKS: "a rule-check or test on {key} that states the rule where the reader reads it, so code refutes the claim and no hand check does",
    REFUTATIONS: "a rule-check or test on {key} that states the rule where the reader reads it, so code refutes the claim and no hand check does",
    CI: "a precheck step that reproduces CI's {key} before the push, failing with a message that names the fix",
    COMMITS: "a regression test or lint on {key} whose failure message names the repeated fix",
    FOLLOWUPS: "a lint or rule-check on {key} whose message names the fix, so the follow-up never reaches a review",
}
STOP = frozenset("""the and for with from that this when then than into onto not now only but are was were has have had its
    one two its out any all can will does did over under still also none each both more most such too via per use used uses
    using add adds added make makes made keep keeps kept say says said take takes took get gets got let lets
    fix fixes fixed fixing new old now just which what where who why how their there these those they them she him her""".split())
_WORD = re.compile(r"[a-z][a-z0-9_]{2,}")
_TICKS = re.compile(r"`([^`\n]{2,40})`")
_SUBJECT = re.compile(r"^(\w+)(?:\(([^)]*)\))?!?:\s*(.*?)(?:\s*\(#\d+\))?$")
_REVERT = re.compile(r'^revert\s+"(.*)"$', re.I)
_CI_LINE = re.compile(r"^(\S+) .*?CI (\d+)[\d,]* \S+@\w+: red[^:]*: (.*)$")
_LEG = re.compile(r"\s*\(.*?\)")


class MistakesError(Exception):
    """The project's block or a source cannot be read."""


class Item(NamedTuple):
    source: str
    anchor: str
    text: str
    ident: str
    day: date


class Group(NamedTuple):
    source: str
    key: str
    count: int
    first: date
    last: date
    ids: List[str]
    proposal: str


class Config(NamedTuple):
    minimum: int
    trunk: Optional[str]
    sources: List[str]
    pattern: str
    ignore: List[str]
    checks: List[dict]


def _texts(block: dict, key: str, default) -> List[str]:
    value = block.get(key, list(default))
    if not isinstance(value, list) or not all(isinstance(v, str) and v for v in value):
        raise MistakesError(f'"{key}" is a list of non-empty strings')
    return value


def check_block(block) -> Config:
    if not isinstance(block, dict) or set(block) - BLOCK_KEYS:
        raise MistakesError('the mistakes block is an object with only "min", "trunk", "sources", "commit_pattern", '
                            '"ignore_jobs" and "checks"')
    minimum = block.get("min", DEFAULT_MIN)
    if not isinstance(minimum, int) or isinstance(minimum, bool) or minimum < 2:
        raise MistakesError('"min" is an integer of 2 or more')
    sources = _texts(block, "sources", SOURCES)
    if not sources or set(sources) - set(SOURCES):
        raise MistakesError(f'"sources" names some of {", ".join(SOURCES)}')
    pattern = block.get("commit_pattern", DEFAULT_PATTERN)
    checks = block.get("checks", [])
    trunk = block.get("trunk")
    if not isinstance(pattern, str) or not isinstance(checks, list) or trunk is not None and not isinstance(trunk, str):
        raise MistakesError('"commit_pattern" and "trunk" are strings and "checks" is a list')
    for one in checks:
        if not isinstance(one, dict) or set(one) != {"match", "check"} or not all(isinstance(v, str) for v in one.values()):
            raise MistakesError('each "checks" entry is {"match": "<regex on the cause>", "check": "<the proposed fix>"}')
    try:
        re.compile(pattern)
        [re.compile(one["match"]) for one in checks]
    except re.error as exc:
        raise MistakesError(f"a pattern in the block is not a regex: {exc}") from None
    return Config(minimum, trunk, sources, pattern, _texts(block, "ignore_jobs", DEFAULT_IGNORE), checks)


def load(name: Optional[str]):
    """(the project, its checked mistakes block)."""
    try:
        proj = load_project(name) if name else review.project(None)
        entry = json.loads(profile_pin.read_path(projects_path()).read_text(encoding="utf-8"))["projects"][proj.name]
    except (OSError, ValueError, KeyError, review.ReviewError, ProjectError) as exc:
        raise MistakesError(f"cannot read the project's entry in projects.json: {exc}") from None
    if "mistakes" not in entry:
        raise MistakesError(f'{proj.name} needs a mistakes block in projects.json: {{"min": {DEFAULT_MIN}, '
                            f'"sources": ["ci", "commits"], "trunk": "origin/main"}}')
    return proj, check_block(entry["mistakes"])


def _utc_day(stamp: str, zone: Optional[tzinfo] = None) -> date:
    """The local date of a UTC stamp, in zone (default: this machine's)."""
    return datetime.strptime(stamp, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc).astimezone(zone).date()


def _lines(where: Path) -> List[dict]:
    try:
        return [json.loads(x) for x in where.read_text(encoding="utf-8").splitlines() if x.strip()]
    except (OSError, ValueError) as exc:
        raise MistakesError(f"{where.name} cannot be read: {exc}") from None


def _slug(repo: Optional[str]) -> str:
    if not repo:
        raise MistakesError("the project has no github repository, so its pull request records are not named")
    return repo.replace("/", "__")


def hand_checks(repo: Optional[str]) -> List[Item]:
    """Each blocker a hand check refuted: the reader's claim and the check's reason."""
    folder, out = records_dir() / "pr_reviews", []
    if not folder.is_dir():
        raise MistakesError(f"{folder} is not a folder")
    for where in sorted(folder.glob(f"{_slug(repo)}_pr*.hand_check.json")):
        try:
            check = json.loads(where.read_text(encoding="utf-8"))
        except (OSError, ValueError) as exc:
            raise MistakesError(f"{where.name} cannot be read: {exc}") from None
        held = {b["finding"]: b for b in check.get("held") or []}
        out += [Item(HAND_CHECKS, held[r["finding"]]["file"], f'{held[r["finding"]]["claim"]} {r["reason"]}',
                     f'pr{check["pr"]}#{r["finding"]}', _utc_day(r["recorded_utc"]))
                for r in check.get("findings") or []
                if r.get("verdict") == "refuted" and r["finding"] in held and r.get("reason")]
    return out


def refutations(repo: Optional[str]) -> List[Item]:
    """Each concern a posted review withdrew as refuted by code."""
    return [Item(REFUTATIONS, r["concern"]["file"], f'{r["concern"]["claim"]} {r["refutation"]["reason"]}',
                 f'pr{r["pr"]}#{r["concern"]["finding"]}', _utc_day(r["posted_utc"]))
            for r in _lines(records_dir() / "pr_reviews" / f"{_slug(repo)}.refutations.jsonl")]


def followups(repo: Optional[str]) -> List[Item]:
    """Each follow-up a review posted instead of holding the change."""
    return [Item(FOLLOWUPS, r["file"], r["claim"], f'pr{r["pr"]}#{r["finding"]}', _utc_day(r["posted_utc"]))
            for r in _lines(records_dir() / "pr_reviews" / f"{_slug(repo)}.followups.jsonl")]


def ci_log(name: str, ignore: List[str]) -> List[Item]:
    """Each failed job or step of a red CI line, one item per run."""
    where = records_dir() / "pr_watch" / f"{name}.ci.log"
    try:
        lines = where.read_text(encoding="utf-8").splitlines()
    except OSError as exc:
        raise MistakesError(f"{where.name} cannot be read: {exc}") from None
    out, seen = [], set()
    for line in lines:
        m = _CI_LINE.match(line)
        if not m or m.group(2) in seen:
            continue
        seen.add(m.group(2))
        causes, job = [], ""
        for part in m.group(3).split(", "):
            if part.startswith("step ") and job:
                causes[-1] = f"{job} {part}"
            elif _LEG.sub("", part) not in ignore:
                job = _LEG.sub("", part)
                causes.append(job)
        out += [Item(CI, c, c, m.group(2), date.fromisoformat(m.group(1)[:10])) for c in dict.fromkeys(causes)]
    return out


def commits(root: Path, trunk: Optional[str], pattern: str) -> List[Item]:
    """Each fix or revert subject on the trunk."""
    cmd = ["git", "--no-optional-locks", "-C", str(root), "log", trunk or "HEAD", "--no-merges", "--format=%h%x1f%cs%x1f%s"]
    try:
        done = subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8", timeout=120)
    except (OSError, subprocess.SubprocessError) as exc:
        raise MistakesError(f"git log cannot run: {exc}") from None
    if done.returncode:
        raise MistakesError(f"git log {trunk or 'HEAD'} failed: {done.stderr.strip()}")
    wanted, out = re.compile(pattern, re.I), []
    for line in done.stdout.splitlines():
        sha, day, subject = line.split("\x1f", 2)
        if not wanted.match(subject):
            continue
        reverted = _REVERT.match(subject)
        parsed = _SUBJECT.match(reverted.group(1) if reverted else subject)
        scope, text = (parsed.group(2) or parsed.group(1), parsed.group(3)) if parsed else ("other", subject)
        out.append(Item(COMMITS, scope, text, sha, date.fromisoformat(day)))
    return out


def _phrases(text: str, anchor: str) -> List[str]:
    """The backticked names, then each pair of adjacent content words, then each content word, of a text."""
    words = [w[:-1] if len(w) > 4 and w.endswith("s") and not w.endswith("ss") else w for w in _WORD.findall(text.lower())]
    words = [None if w in STOP or w in anchor.lower() else w for w in words]
    pairs = [f"{a} {b}" for a, b in zip(words, words[1:]) if a and b]
    return list(dict.fromkeys([*(t.lower() for t in _TICKS.findall(text)), *pairs, *(w for w in words if w)]))


def _proposal(source: str, key: str, checks: List[dict]) -> str:
    named = next((one["check"] for one in checks if re.search(one["match"], key)), None)
    return named or PROPOSALS[source].format(key=f'"{key}"')


def group(items: List[Item], cfg: Config) -> List[Group]:
    """Items that share a cause: the CI job or step itself, else the file or scope with the key phrase most of
    its items share, the rarest phrase that still repeats min times, a pair of words before a single word; a file
    with no shared phrase is one group by itself, a commit scope is not."""
    buckets: Dict[tuple, List[Item]] = defaultdict(list)
    for it in items:
        buckets[(it.source, it.anchor)].append(it)
    keyed: Dict[tuple, List[Item]] = defaultdict(list)
    for (source, anchor), members in buckets.items():
        if source == CI:
            keyed[(source, anchor)] = members
            continue
        freq = Counter(t for it in members for t in _phrases(it.text, anchor))
        for it in members:
            best = min(((" " not in t, freq[t], t) for t in _phrases(it.text, anchor) if freq[t] >= cfg.minimum),
                       default=None)
            if best or source != COMMITS:
                keyed[(source, f"{anchor} {best[2]}" if best else anchor)].append(it)
    out = []
    for (source, key), members in keyed.items():
        if len(members) >= cfg.minimum:
            days = sorted(m.day for m in members)
            out.append(Group(source, key, len(members), days[0], days[-1], list(dict.fromkeys(m.ident for m in members))[:2],
                             _proposal(source, key, cfg.checks)))
    return sorted(out, key=lambda g: (-g.count, -g.last.toordinal(), g.source, g.key))


def mine(proj, cfg: Config, since: Optional[date], minimum: int):
    """(the groups at minimum or above, one note per source that could not be read)."""
    readers = {HAND_CHECKS: lambda: hand_checks(proj.github), REFUTATIONS: lambda: refutations(proj.github),
               CI: lambda: ci_log(proj.name, cfg.ignore), FOLLOWUPS: lambda: followups(proj.github),
               COMMITS: lambda: commits(proj.root, cfg.trunk, cfg.pattern)}
    items, notes = [], []
    for name in cfg.sources:
        try:
            items += [it for it in readers[name]() if since is None or it.day >= since]
        except MistakesError as exc:
            notes.append(f"unread {name}: {exc}")
    return group(items, cfg._replace(minimum=minimum)), notes


def describe(groups: List[Group], notes: List[str], limit: int = DEFAULT_LIMIT) -> List[str]:
    out = [f"{g.count}x {g.source} {g.key} ({g.first}..{g.last}, e.g. {', '.join(g.ids)}): propose {g.proposal}"
           for g in groups[:limit]]
    if len(groups) > limit:
        out.append(f"{len(groups) - limit} more groups (--limit or --json)")
    return [*(out or ["no repeated mistake at that count"]), *notes]


def as_json(groups: List[Group], notes: List[str]) -> dict:
    return {"groups": [{"source": g.source, "cause": g.key, "count": g.count, "first": str(g.first),
                        "last": str(g.last), "examples": g.ids, "proposed_check": g.proposal} for g in groups],
            "unread": notes}


def main(args) -> int:
    try:
        proj, cfg = load(args.project)
        since = date.fromisoformat(args.since) if args.since else None
        minimum = args.min if args.min is not None else cfg.minimum
        if minimum < 2 or args.limit < 1:
            raise MistakesError("--min is 2 or more and --limit 1 or more")
    except (MistakesError, ValueError) as exc:
        print(f"cannot mine the mistakes: {exc}", file=sys.stderr)
        return 2
    groups, notes = mine(proj, cfg, since, minimum)
    if args.json:
        print(json.dumps(as_json(groups, notes), indent=1))
    else:
        print("\n".join(describe(groups, notes, args.limit)))
    return 1 if notes else 0
