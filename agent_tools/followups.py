"""Roadmap follow-up lines checked against the trunk's history with no model: which probably landed already (ADR-0098)."""

import json
import os
import re
import subprocess
import zlib
from dataclasses import dataclass, field
from datetime import date, timedelta
from functools import cached_property
from pathlib import Path

from agent_tools import roadmap
from agent_tools.logtext import shorten
from tasks.projects import ProjectError, load_project, profile_dir

REPO_ROOT = Path(__file__).resolve().parent.parent
REQUIRED = ("roadmap", "section", "item", "trunk", "default_days", "max_days", "common", "ignore_files")
MARKDOWN_KEYS = ("roadmap", "section", "item")
PROJECT_KEY = "_project"
MARKDOWN, ROADMAP = "markdown", "roadmap"
LANDED, MAYBE, OPEN = "likely-landed", "maybe", "open"
TEXT_WIDTH = 80
SHOWN = 3
MAX_CHANGED = 2_000_000
EXTENSIONS = ("h", "hpp", "cpp", "cc", "c", "py", "md", "json", "qml", "txt", "sh", "yml", "yaml",
              "cmake", "toml", "ps1", "js", "ts", "rs", "go", "java", "kt", "swift")
FILE = re.compile(r"(?<![\w/.-])((?:[\w.-]+/)*[\w.-]+\.(?:" + "|".join(EXTENSIONS) + r"))(?::\d+)?(?!\w)")
PR = re.compile(r"#(\d{1,6})\b")
SHA = re.compile(r"(?<![\w#.])(?=[0-9a-f]*\d)(?=[0-9a-f]*[a-f])([0-9a-f]{7,40})(?!\w)")
TEST = re.compile(r"\b(?:[A-Z][A-Za-z0-9]*\.[A-Z][A-Za-z0-9_]*|test_[A-Za-z0-9_]+)\b")
IDENT = re.compile(r"\b(?:[A-Za-z_]\w*(?:::[A-Za-z_]\w*)+|[a-z][a-z0-9]*(?:_[a-z0-9]+)+)\b")
MIN_IDENT = 6
ISO_DAY = re.compile(r"(?<![\w.-])(20\d\d)-(\d\d)-(\d\d)(?![\w-])")
MONTH_DAY = re.compile(r"(?<![\w./-])(\d\d)-(\d\d)(?![\w-]|\.\d)")
CHAIN = re.compile(r"(?:#\d+|\band\b|[,/&(\s])+$")
AFTER = re.compile(r"\b(?:after|before|past|once|until|behind|skipped|waits? on|blocked by|depends on)\b", re.I)
CUES = r"\b(?:landed|done|merged|fixed|shipped|closed|resolved)\b"
CUE_BEFORE = re.compile(CUES + r"(?:\s+(?:in|as|by|via|with|from|on))?[\s(]*$", re.I)
CUE_AFTER = re.compile(r"^\)?\s*" + CUES, re.I)
SENTENCE_END = re.compile(r"[.;]\s")
MERGE_SUBJECT = re.compile(r"\(#(\d+)\)\s*$|^Merge pull request #(\d+)")
PR_SUFFIX = re.compile(r"\s*\(#\d+\)\s*$")
WORD = re.compile(r"\w+")
RECORD, FIELD = "\x1e", "\x1f"
START = re.compile(RECORD + "(?=[0-9a-f]{40}" + FIELD + ")")
CACHE_VERSION = 2


class FollowupsError(Exception):
    """A config, roadmap or repository that cannot be read; the message says why."""


@dataclass
class Cites:
    claimed: list = field(default_factory=list)
    cited: list = field(default_factory=list)
    refs: list = field(default_factory=list)
    files: list = field(default_factory=list)
    symbols: list = field(default_factory=list)
    shas: list = field(default_factory=list)
    day: date | None = None


@dataclass
class Commit:
    sha: str
    day: date
    subject: str
    body: str
    files: list
    changed: str
    pr: int | None = None

    @cached_property
    def text(self) -> str:
        return "\n".join((self.subject, self.body, self.changed))

    @cached_property
    def words(self) -> frozenset:
        return frozenset(WORD.findall(self.text))


@dataclass
class Evidence:
    sha: str
    subject: str
    why: str
    pr: int | None = None


@dataclass
class Row:
    text: str
    verdict: str
    since: date
    cites: Cites
    evidence: list = field(default_factory=list)


def config_path(project: str, given: str | None = None) -> Path:
    return Path(given) if given else profile_dir(project) / "followups.json"


def load_config(project: str, given: str | None = None) -> dict:
    """The project's followups.json, checked: the roadmap path, the section and item regexes and the windows; with source
    roadmap, the items come from the project's roadmap file and the path and regexes are not needed."""
    path = config_path(project, given)
    try:
        cfg = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise FollowupsError(f"no followups config for {project}: {exc}") from None
    if not isinstance(cfg, dict):
        raise FollowupsError(f"{path.name} is an object")
    if cfg.get("source", MARKDOWN) not in (MARKDOWN, ROADMAP):
        raise FollowupsError(f"{path.name}: source is {MARKDOWN} (a roadmap file's section) or {ROADMAP} (the project's "
                             f"agent_tools roadmap)")
    cfg[PROJECT_KEY] = project
    markdown = cfg.get("source", MARKDOWN) == MARKDOWN
    missing = [k for k in REQUIRED if k not in cfg and (markdown or k not in MARKDOWN_KEYS)]
    if missing:
        raise FollowupsError(f"{path.name} lacks {', '.join(missing)}")
    for key in ("section", "item") if markdown else ():
        try:
            re.compile(cfg[key])
        except re.error as exc:
            raise FollowupsError(f"{path.name}: {key} is not a regex: {exc}") from None
    for key in ("default_days", "max_days", "common"):
        if isinstance(cfg[key], bool) or not isinstance(cfg[key], int) or cfg[key] < 1:
            raise FollowupsError(f"{path.name}: {key} is a whole number, 1 or more")
    if not isinstance(cfg["ignore_files"], list):
        raise FollowupsError(f"{path.name}: ignore_files is a list of file names")
    return cfg


VARIABLE = re.compile(r"\$(?:(\w+)|\{(\w+)\})")


def roadmap_path(cfg: dict) -> str:
    """The config's roadmap path with its variables expanded: the project's own state_env variable (its name upper-cased
    plus _STATE_DIR, valued by coordination.state_dir) first, then the environment; a name neither knows stays, so the
    caller refuses. A project with no coordination block has only the environment."""
    text, project = cfg["roadmap"], cfg.get(PROJECT_KEY)
    own: dict = {}
    if project:
        try:
            coord = load_project(project).coordination
        except (ProjectError, OSError, ValueError):
            coord = None
        if coord:
            own[project.upper().replace("-", "_") + "_STATE_DIR"] = str(coord.state_dir)
    text = VARIABLE.sub(lambda m: own.get(m.group(1) or m.group(2), m.group(0)), text)
    return os.path.expandvars(text)


def roadmap_text(cfg: dict) -> str:
    path = roadmap_path(cfg)
    if "$" in path:
        raise FollowupsError(f"the roadmap path {cfg['roadmap']} names an unset variable")
    try:
        return Path(path).read_text(encoding="utf-8")
    except OSError as exc:
        raise FollowupsError(f"cannot read the roadmap: {exc}") from None


def roadmap_rows(project: str) -> list:
    """The items of the project's roadmap file (its projects.json roadmap block), refused while the file has a problem."""
    try:
        rows = roadmap.read(roadmap.config(load_project(project)).file)
    except (roadmap.RoadmapError, ProjectError) as exc:
        raise FollowupsError(f"cannot read the roadmap: {exc}") from None
    found = roadmap.shape_problems(rows)
    if found:
        raise FollowupsError(roadmap.refusal("the roadmap has problems, so nothing is read", found))
    return rows


def read_lines(project: str, cfg: dict) -> list:
    """The follow-up lines: the configured section's items, or each open roadmap item's text with source roadmap."""
    if cfg.get("source", MARKDOWN) == MARKDOWN:
        return items(roadmap_text(cfg), cfg)
    return [roadmap.text(r) for r in sorted(roadmap_rows(project), key=lambda r: r["rank"]) if r["state"] == "open"]


def items(text: str, cfg: dict) -> list:
    """Each item line of the configured section as one string, its wrapped lines (non-blank,
    directly below) joined with a space."""
    head, item = re.compile(cfg["section"]), re.compile(cfg["item"])
    out, level, current = [], None, None
    for line in text.splitlines():
        hashes = len(line) - len(line.lstrip("#"))
        is_heading = hashes and line[hashes:hashes + 1] == " "
        if level is None:
            if head.match(line):
                level = hashes
            continue
        if is_heading and hashes <= level:
            break
        if item.match(line):
            current = [line.strip()]
            out.append(current)
        elif line.strip() and current is not None:
            current.append(line.strip())
        else:
            current = None
    if level is None:
        raise FollowupsError(f"the roadmap has no section matching {cfg['section']}")
    return [" ".join(parts) for parts in out]


def line_day(text: str, today: date) -> date | None:
    """The latest date the line names: 2026-12-14, or 12-14 in the current year (the last one if
    that is more than a day ahead: a UTC line can read one day past the local date)."""
    days = []
    for y, m, d in ISO_DAY.findall(text):
        days.append(_make(int(y), int(m), int(d)))
    for m, d in MONTH_DAY.findall(text):
        found = _make(today.year, int(m), int(d))
        if found and found > today + timedelta(days=1):
            found = _make(today.year - 1, int(m), int(d))
        days.append(found)
    days = [d for d in days if d]
    return max(days) if days else None


def _make(y: int, m: int, d: int) -> date | None:
    try:
        return date(y, m, d)
    except ValueError:
        return None


def _sentence(text: str, pos: int) -> tuple:
    start = 0
    for found in SENTENCE_END.finditer(text, 0, pos):
        start = found.end()
    after = SENTENCE_END.search(text, pos)
    return start, after.start() if after else len(text)


def _pr_roles(text: str) -> tuple:
    """(claimed, cited, refs, masked): a pull request is claimed when a landing word sits beside it,
    a reference when the sentence waits on it (after #N) and cited otherwise; masked holds each
    claim's sentence, whose other pull requests, files and names the line's author already knew
    and so say nothing about the work left."""
    roles = []
    for found in PR.finditer(text):
        sentence = SENTENCE_END.split(text[:found.start()])[-1]
        before = CHAIN.sub("", text[:found.start()])
        if AFTER.search(sentence):
            role = "refs"
        elif CUE_BEFORE.search(before) or CUE_AFTER.match(text[found.end():found.end() + 16]):
            role = "claimed"
        else:
            role = "cited"
        roles.append((int(found.group(1)), role, found.start()))
    masked = [_sentence(text, pos) for _, role, pos in roles if role == "claimed"]
    out = {"claimed": [], "cited": [], "refs": []}
    for number, role, pos in roles:
        inside = any(a <= pos < b for a, b in masked)
        if (role == "claimed" or not inside) and number not in out[role]:
            out[role].append(number)
    return out["claimed"], out["cited"], out["refs"], masked


def cited_prs(text: str) -> list:
    """The pull requests a line cites as its work: not one beside a landing word, nor one its sentence waits on."""
    return _pr_roles(text)[1]


def extract(text: str, today: date) -> Cites:
    """The pull requests, files, symbols, short shas and the date a roadmap line names, outside the
    sentences that say a pull request landed."""
    claimed, cited, refs, masked = _pr_roles(text)
    kept = text
    for start, end in masked:
        kept = kept[:start] + " " * (end - start) + kept[end:]
    files = []
    for found in FILE.finditer(kept):
        if found.group(1) not in files:
            files.append(found.group(1))
    bare = FILE.sub(" ", kept)
    tests = TEST.findall(bare)
    names = [n for n in IDENT.findall(bare) if len(n) >= MIN_IDENT]
    symbols = list(dict.fromkeys(tests + names))
    shas = list(dict.fromkeys(SHA.findall(kept)))
    return Cites(claimed, cited, refs, files, symbols, shas, line_day(text, today))


def _git(repo: str, args: list, ok=(0,), stdin: bytes | None = None) -> bytes:
    try:
        out = subprocess.run(["git", "--no-optional-locks", "-c", "core.quotepath=false", "-C", repo, *args],
                             input=stdin, capture_output=True, check=False)
    except OSError as exc:
        raise FollowupsError(f"git could not run: {exc}") from None
    if out.returncode not in ok:
        detail = out.stderr.decode("utf-8", "replace").strip()
        raise FollowupsError(f"git {args[0]} failed" + (f": {shorten(detail, 300)}" if detail else ""))
    return out.stdout


def _has(repo: str, sha: str) -> bool:
    return subprocess.run(["git", "-C", repo, "cat-file", "-e", f"{sha}^{{commit}}"],
                          capture_output=True, check=False).returncode == 0


def trunk_tip(repo: str, trunk: str, remote: str, fetch: bool) -> tuple:
    """(commit, how): the remote's trunk, its objects fetched when the clone lacks them and no ref
    or FETCH_HEAD written; else the clone's own remote-tracking or local trunk, with the reason."""
    why = "not fetched" if not fetch else ""
    if fetch:
        try:
            listed = _git(repo, ["ls-remote", remote, f"refs/heads/{trunk}"]).decode().split("\t", 1)
            tip = listed[0].strip() if len(listed) == 2 else ""
            if tip and not _has(repo, tip):
                _git(repo, ["fetch", "--quiet", "--no-tags", "--no-write-fetch-head", remote, tip])
            if tip and _has(repo, tip):
                return tip, "fetched"
            why = f"{remote} has no {trunk}"
        except FollowupsError as exc:
            why = f"fetch failed: {exc}"
    for ref in (f"refs/remotes/{remote}/{trunk}", f"refs/heads/{trunk}"):
        tip = _git(repo, ["rev-parse", "--verify", "--quiet", f"{ref}^{{commit}}"], ok=(0, 1)).decode().strip()
        if tip:
            return tip, f"local ({why})"
    raise FollowupsError(f"the clone has no {trunk} branch: fetch it or fix the config's trunk")


def cache_path(project: str) -> Path:
    """Where a project's parsed commits are kept: the records folder, which no commit holds."""
    root = os.environ.get("LLMORCH_RECORDS_DIR") or REPO_ROOT / "mcp_records"
    return Path(root) / "followups" / f"{project}.history.z"


def _cached(where: Path | None) -> dict:
    try:
        got = json.loads(zlib.decompress(where.read_bytes()).decode("utf-8")) if where else {}
    except (OSError, ValueError, zlib.error):
        return {}
    return got if isinstance(got, dict) and got.get("version") == CACHE_VERSION else {}


def _parse(record: str) -> tuple:
    full, short, day, subject, body, diff = record.split(FIELD, 5)
    files, changed = [], []
    for line in diff.splitlines():
        if line.startswith("diff --git "):
            paths = re.match(r"diff --git a/(.+) b/\1$", line)
            if paths:
                files.append(paths.group(1))
        elif line[:1] in "+-" and not line.startswith(("+++", "---")):
            changed.append(line[1:])
    return full, [short, day, subject, body, files, "\n".join(changed)[:MAX_CHANGED]]


def _fetch(repo: str, shas: list) -> dict:
    """The parsed commits among shas (a commit's text and changed lines never change): one git log
    -p over the ones asked for, in no walk; a record starts at the separator before a full sha, so
    a changed line that holds the separator stays in its commit."""

    if not shas:
        return {}
    raw = _git(repo, ["log", "--no-walk=unsorted", "--stdin", "-p", "-U0", "--no-color", "--no-renames",
                      "--no-ext-diff", "--date=format-local:%Y-%m-%d",
                      f"--format={RECORD}%H{FIELD}%h{FIELD}%cd{FIELD}%s{FIELD}%b{FIELD}"],
               stdin="".join(f"{s}\n" for s in shas).encode())
    return dict(_parse(r) for r in START.split(raw.decode("utf-8", "replace"))[1:])


def history(repo: str, tip: str, since: date, cache: Path | None = None) -> list:
    """The trunk's commits since a day, newest first, each with its files and changed lines; the
    ones a cache file holds are not read from git again, and it keeps those since the day."""
    listed = _git(repo, ["log", tip, f"--since={since.isoformat()}T00:00:00", "--format=%H"]).decode().split()
    saved = _cached(cache).get("commits", {})
    kept = {k: v for k, v in saved.items() if v[1] >= since.isoformat()}
    kept.update(_fetch(repo, [s for s in listed if s not in kept]))
    if cache is not None and kept.keys() != saved.keys():
        try:
            cache.parent.mkdir(parents=True, exist_ok=True)
            part = cache.with_name(cache.name + ".part")
            part.write_bytes(zlib.compress(json.dumps({"version": CACHE_VERSION, "commits": kept}).encode("utf-8"), 3))
            os.replace(part, cache)
        except OSError:
            pass
    out = []
    for sha in listed:
        if sha in kept:
            short, day, subject, body, files, changed = kept[sha]
            found = MERGE_SUBJECT.search(subject)
            out.append(Commit(short, date.fromisoformat(day), subject, body, files, changed,
                              int(found.group(1) or found.group(2)) if found else None))
    return out


def _named(symbol: str, commit: Commit) -> bool:
    parts = WORD.findall(symbol)
    return all(p in commit.words for p in parts) and (len(parts) == 1 or symbol in commit.text)


def _touches(name: str, path: str) -> bool:
    return path == name or path.endswith("/" + name) or (
        "/" not in name and path.rsplit("/", 1)[-1] == name)


def _same_subject(repo: str, sha: str, commits: list, tip: str) -> Commit | None:
    """The trunk commit whose subject (less its (#N)) is the subject of a cited branch commit that
    trunk does not hold."""
    if not _has(repo, sha):
        return None
    held = subprocess.run(["git", "-C", repo, "merge-base", "--is-ancestor", sha, tip],
                          capture_output=True, check=False).returncode == 0
    if held:
        return None
    subject = _git(repo, ["log", "-1", "--format=%s", sha]).decode("utf-8", "replace").strip()
    plain = PR_SUFFIX.sub("", subject)
    return next((c for c in commits if PR_SUFFIX.sub("", c.subject) == plain), None)


def _hits(cites: Cites, commits: list, ignore: list, common: int) -> list:
    """(commit, file, symbol) for each commit that touches a cited file or names a cited symbol; a
    symbol more than `common` commits name, or a file more than `common` touch, is too ordinary to
    count alone (a file counts beside a symbol)."""
    files = [f for f in cites.files if f.rsplit("/", 1)[-1] not in ignore]
    rows = [(c, next((f for f in files if any(_touches(f, p) for p in c.files)), None),
             [s for s in cites.symbols if _named(s, c)]) for c in commits]
    named = {s: sum(1 for _, _, ss in rows if s in ss) for s in cites.symbols}
    touched = {f: sum(1 for c in commits if any(_touches(f, p) for p in c.files)) for f in files}
    out = []
    for c, f, ss in rows:
        symbol = next((s for s in ss if named[s] <= common), None)
        if f and touched[f] > common and not symbol:
            f = None
        if f or symbol:
            out.append((c, f, symbol))
    return out


def _merged(found: list) -> list:
    """The evidence with one entry per commit, its reasons joined."""
    by_sha: dict = {}
    for e in found:
        if e.sha in by_sha:
            by_sha[e.sha].why += "; " + e.why
        else:
            by_sha[e.sha] = e
    return list(by_sha.values())


def _own(c: Commit, ids: tuple, files: list) -> bool:
    """Whether a commit is the line's own work: it names the line's slug or item id, or touches most of the files the line names
    (a sibling pull request of the same audit touches one file and one symbol of a line that names several)."""
    if any(i and re.search(r"(?<![\w-])" + re.escape(i) + r"(?![\w-])", c.text) for i in ids):
        return True
    return bool(files) and 2 * sum(1 for f in files if any(_touches(f, p) for p in c.files)) > len(files)


def judge(repo: str, text: str, cites: Cites, since: date, commits: list, tip: str, common: int,
          ignore: list, ids: tuple | None = None) -> Row:
    """The row for one line: likely-landed on a commit after its date that touches a cited file and
    names a cited rare symbol or test; maybe on a cited pull request merged since or anything
    weaker. What the line says landed is not evidence. With ids (the line's slug and item id), a commit
    that touches a file and names a symbol counts as landed only when it also names an id or touches most
    of the line's files; else it is weaker evidence."""
    window = [c for c in commits if c.day >= since]
    both, cited, single = [], [], []
    files = [f for f in cites.files if f.rsplit("/", 1)[-1] not in ignore]
    for c in window:
        if c.pr is not None and c.pr in cites.cited:
            cited.append(Evidence(c.sha, c.subject, f"merges #{c.pr}, which the line cites", c.pr))
    for c, touched, named in _hits(cites, window, ignore, common):
        if touched and named and (ids is None or _own(c, ids, files)):
            both.append(Evidence(c.sha, c.subject, f"touches {touched} and names {named}", c.pr))
        else:
            single.append(Evidence(c.sha, c.subject,
                                   f"touches {touched}" if touched else f"names {named}", c.pr))
    for sha in cites.shas:
        same = _same_subject(repo, sha, window, tip)
        if same:
            single.append(Evidence(same.sha, same.subject,
                                   f"has the subject of {sha}, which trunk does not hold", same.pr))
    verdict = LANDED if both else MAYBE if cited or single else OPEN
    return Row(text, verdict, since, cites, _merged(both + cited + single))


def build(repo: str, text: str, cfg: dict, today: date, remote: str = "origin", fetch: bool = True,
          cache: Path | None = None) -> dict:
    """Every follow-up line's row and the trunk read."""
    return build_lines(repo, items(text, cfg), cfg, today, remote, fetch, cache)


def build_lines(repo: str, lines: list, cfg: dict, today: date, remote: str = "origin", fetch: bool = True,
                cache: Path | None = None) -> dict:
    """Each given follow-up line's row and the trunk read."""
    cites = [extract(line, today) for line in lines]
    floor = today - timedelta(days=cfg["max_days"])
    starts = [max(c.day, floor) if c.day else today - timedelta(days=cfg["default_days"]) for c in cites]
    tip, how = trunk_tip(repo, cfg["trunk"], remote, fetch)
    commits = history(repo, tip, min(starts), cache) if starts else []
    rows = [judge(repo, line, c, s, commits, tip, cfg["common"], cfg["ignore_files"])
            for line, c, s in zip(lines, cites, starts)]
    return {"trunk": cfg["trunk"], "tip": tip[:8], "how": how, "rows": rows}


def counts(rows: list) -> dict:
    return {v: sum(1 for r in rows if r.verdict == v) for v in (LANDED, MAYBE, OPEN)}


def _evidence_line(e: Evidence) -> str:
    return f"    {e.sha} {shorten(e.subject, 70)} ({e.why})"


def describe(answer: dict) -> list:
    rows, tally = answer["rows"], counts(answer["rows"])
    out = [f"followups: {len(rows)} lines, {tally[LANDED]} {LANDED}, {tally[MAYBE]} {MAYBE}, {tally[OPEN]} {OPEN}; "
           f"{answer['trunk']} at {answer['tip']} ({answer['how']})"]
    for row in rows:
        out.append(f"{row.verdict:<13} {shorten(row.text, TEXT_WIDTH)}")
        out += [_evidence_line(e) for e in row.evidence[:SHOWN]]
        if len(row.evidence) > SHOWN:
            out.append(f"    and {len(row.evidence) - SHOWN} more")
        if row.cites.claimed:
            out.append("    the line says " + ", ".join(f"#{n}" for n in row.cites.claimed) + " landed (not evidence)")
        if row.cites.refs:
            out.append("    waits on " + ", ".join(f"#{n}" for n in row.cites.refs) + " (not a landing)")
    return out


def as_json(answer: dict) -> dict:
    return {"trunk": answer["trunk"], "tip": answer["tip"], "how": answer["how"],
            "counts": counts(answer["rows"]),
            "rows": [{"verdict": r.verdict, "text": r.text, "since": r.since.isoformat(),
                      "says_landed": r.cites.claimed, "waits_on": r.cites.refs,
                      "evidence": [{"sha": e.sha, "subject": e.subject, "pr": e.pr, "why": e.why}
                                   for e in r.evidence]} for r in answer["rows"]]}
