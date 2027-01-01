"""A markdown roadmap settled with no model: a merged pull request marks the lines whose ready slug is one of its names (a line that only cites its number stays open), and a scan lists the lines and board rows a merge left behind (ADR-0143)."""

import re
import tempfile
from dataclasses import dataclass
from pathlib import Path
from typing import Callable, Dict, FrozenSet, Iterable, List, NamedTuple, Optional, Set, Tuple

from agent_tools import followups, roadmap

DEFAULT_ITEM = r"^\s*(?:[-*+]|\d+[.)])\s"
DEFAULT_MARK = "[done as #{n}]"
DEFAULT_DONE = r"\[done\b"
DEFAULT_PENDING = r"\b(?:pending|waits?|waiting|awaiting|queued|armed|unmerged|not merged|open)\b"
RESOLVED = re.compile(r"\b(?:merged|closed|landed|done|dropped|withdrawn)\b", re.I)
BOARD_ROW = re.compile(r"^\s*(?:\||[-*+]\s)")
CLAUSE = re.compile(r"[;|]")
TAG = re.compile(r"\[ready:([^\]]*)\]")
ORIGIN = re.compile(r"\b(?:since|from|caused by|introduced (?:by|in)|regress\w* (?:by|in|of)|follow-?ups? (?:of|to|from)|found (?:by|in)|"
                    r"reported (?:in|on)|review of|see)\s+(?:PRs?\s+)?#(\d{1,6})\b", re.I)
NUMBER_RUN = r"(?:(?:PRs?|pull requests?)\s+)?#\d{1,6}\b(?:(?:\s*,\s*(?:and\s+)?|\s+and\s+|\s+)#\d{1,6}\b)*"
INERT = re.compile(r"\(ready:[^)]*\)|\[done as #\d+[^\]]*\]")
SLUG = re.compile(r"(?<![\w-])slug=([a-z0-9][a-z0-9_-]*)")
PR = re.compile(r"#(\d{1,6})\b")
MERGED, CLOSED = "merged", "closed"
LOOKUPS = 80
SNIPPET = 90
KEYS = ("settle_item", "done_mark", "done_re", "pending_re")


@dataclass(frozen=True)
class Settings:
    """The project's followups.json keys that say what a line is, how a done line is marked and what a board row says
    when it waits; each left out has its default."""
    item: re.Pattern
    mark: str
    done: re.Pattern
    pending: re.Pattern


class Merge(NamedTuple):
    """A merged pull request and the job names (slugs) that made it: its branch name and the items of its job records."""
    number: int
    names: FrozenSet[str] = frozenset()


class Placed(NamedTuple):
    line: int
    number: int
    how: str
    text: str


class Result(NamedTuple):
    text: str
    marked: List[Placed]
    already: List[Placed]
    unplaced: List[int]
    cited: List[Placed]


class Stale(NamedTuple):
    where: str
    why: str
    text: str

    def __str__(self) -> str:
        return f"{self.where}: {self.why}: {self.text}"


def settings(cfg: dict) -> Settings:
    """The settle keys of a followups config, checked."""
    def regex(key: str, default: str) -> re.Pattern:
        try:
            return re.compile(cfg.get(key, default))
        except (re.error, TypeError) as exc:
            raise followups.FollowupsError(f"followups.json: {key} is not a regex: {exc}") from None
    mark = cfg.get("done_mark", DEFAULT_MARK)
    if not isinstance(mark, str) or mark.count("{n}") != 1:
        raise followups.FollowupsError('followups.json: done_mark is text with one {n}, such as "[done as #{n}]"')
    return Settings(regex("settle_item", DEFAULT_ITEM), mark, regex("done_re", DEFAULT_DONE), regex("pending_re", DEFAULT_PENDING))


def spans(lines: List[str], s: Settings) -> List[Tuple[int, int]]:
    """Each item as (first line, one past its last): an item line and the indented non-blank lines directly below it."""
    out: List[List[int]] = []
    for at, line in enumerate(lines):
        if s.item.match(line):
            out.append([at, at + 1])
        elif out and out[-1][1] == at and line.strip() and line[:1] in " \t":
            out[-1][1] = at + 1
    return [(a, b) for a, b in out]


def item_text(lines: List[str], span: Tuple[int, int]) -> str:
    return " ".join(x.strip() for x in lines[span[0]:span[1]])


def slugs(text: str) -> List[str]:
    return [w for tag in TAG.findall(text) for w in SLUG.findall(tag)]


def other_projects(names: Iterable[str], prefixes: Iterable[str] = ()) -> Optional[re.Pattern]:
    """A run of numbers named with another project: one of its names (a project's or its github repository's) or a lane
    prefix and digits, then #N and the numbers after it, the run ending at a word that is not a number, a comma or "and";
    None when there is no other project."""
    alts = [re.escape(n) for n in sorted({n for n in names if n}, key=len, reverse=True)]
    alts += [re.escape(p) + r"\d+" for p in sorted({p for p in prefixes if p})]
    if not alts:
        return None
    return re.compile(r"(?<![\w-])(?:" + "|".join(alts) + r")(?:'s)?\s+" + NUMBER_RUN, re.I)


def cites(text: str, other: Optional[re.Pattern] = None) -> List[int]:
    """The pull requests a line cites as its own work: not one beside a landing word, one the sentence waits on, or one the
    line says is where the problem came from or was found (since #N, follow-up of #N), or one named with another project
    (`other`, from other_projects), whose number is not this repo's."""
    origin = {int(n) for n in ORIGIN.findall(text)}
    return [n for n in followups.cited_prs(without_other_project(text, other)) if n not in origin]


def without_other_project(text: str, other: Optional[re.Pattern]) -> str:
    """The text with each run of numbers named with another project blanked out, so only those occurrences are dropped."""
    return other.sub(lambda m: " " * len(m.group(0)), text) if other is not None else text


def how(text: str, merge: Merge) -> Optional[str]:
    """How a line names a merge: the slug of its ready tag is one of the merge's names. A number the line cites names
    nothing: an open line is never closed on a number it mentions."""
    for slug in slugs(text):
        if slug in merge.names:
            return f"slug={slug}"
    return None


def marked_as(text: str, s: Settings, number: int) -> bool:
    before = s.mark.split("{n}")[0]
    return re.search(re.escape(before) + str(number) + r"(?!\d)", text) is not None


def short(text: str) -> str:
    """A line for a message: its ready tag (live or made inert) and done mark left out, so a line reads the same before and after."""
    text = " ".join(INERT.sub("", TAG.sub("", text)).split()).lstrip("-*+ ").strip()
    return text if len(text) <= SNIPPET else text[:SNIPPET - 3].rstrip() + "..."


def _marked(lines: List[str], span: Tuple[int, int], mark: str) -> None:
    """The mark at the end of the item's last line, its ready tags made inert so the dispatcher never queues the line again."""
    for at in range(*span):
        lines[at] = TAG.sub(lambda m: f"(ready:{m.group(1)})", lines[at])
    last = lines[span[1] - 1]
    body = last.rstrip("\r\n")
    lines[span[1] - 1] = f"{body.rstrip()} {mark}{last[len(body):]}"


def settle(text: str, merges: Iterable[Merge], s: Settings, other: Optional[re.Pattern] = None) -> Result:
    """The roadmap text with each open line a merge names by its ready slug marked done in place; the lines marked now, the
    ones an earlier pass marked for a merge here, the open lines that only cite a merge's number (left untouched, tag and
    all) and the merges no line marked. A line takes the first merge that names it; a number named with another project
    (`other`) is not a cite."""
    merges = list(merges)
    lines = text.splitlines(keepends=True)
    marked: List[Placed] = []
    already: List[Placed] = []
    cited: List[Placed] = []
    placed: Set[int] = set()
    for span in spans(lines, s):
        joined = item_text(lines, span)
        if s.done.search(joined):
            for m in merges:
                if marked_as(joined, s, m.number):
                    already.append(Placed(span[0] + 1, m.number, "marked", short(joined)))
                    placed.add(m.number)
            continue
        for m in merges:
            found = how(joined, m)
            if found:
                _marked(lines, span, s.mark.format(n=m.number))
                marked.append(Placed(span[0] + 1, m.number, found, short(joined)))
                placed.add(m.number)
                break
        else:
            numbers = cites(joined, other)
            cited += [Placed(span[0] + 1, m.number, "cited", short(joined)) for m in merges if m.number in numbers]
    return Result("".join(lines), marked, already, [m.number for m in merges if m.number not in placed], cited)


def report(result: Result) -> str:
    """One message: each line marked (or marked by an earlier pass), each open line that only cites a merge's number and
    was left open, each merge no line marked."""
    out = [f"line {p.line} marked [done as #{p.number}]: {p.text}" for p in sorted(result.marked + result.already, key=lambda p: p.line)]
    out += [f"line {p.line} cites #{p.number}, not marked: {p.text}" for p in sorted(result.cited, key=lambda p: (p.line, p.number))]
    out += [f"#{n} placed on no line" for n in result.unplaced]
    return "roadmap: " + "; ".join(out) if out else ""


def write_text(path: Path, text: str) -> None:
    """The text moved into place whole, through a temp file beside it."""
    with tempfile.NamedTemporaryFile("w", encoding="utf-8", newline="", dir=path.parent, delete=False, prefix=f".{path.name}.") as handle:
        handle.write(text)
    roadmap.replace(handle.name, path)


def settle_file(path: Path, merges: Iterable[Merge], s: Settings, other: Optional[re.Pattern] = None) -> Result:
    """settle on a file read and written under the roadmap lock, atomically; the file is untouched when no line is marked."""
    with roadmap.locked(path):
        try:
            text = path.read_bytes().decode("utf-8")
        except (OSError, UnicodeDecodeError) as exc:
            raise roadmap.RoadmapError(f"cannot read the roadmap: {exc}") from None
        result = settle(text, merges, s, other)
        if result.marked:
            write_text(path, result.text)
    return result


def config_path(cfg: dict) -> Path:
    path = followups.roadmap_path(cfg)
    if "$" in path:
        raise followups.FollowupsError(f"the roadmap path {cfg['roadmap']} names an unset variable")
    return Path(path)


State = Callable[[int], Optional[str]]


def states_of(numbers: Iterable[int], state_of: State, notes: List[str]) -> Dict[int, Optional[str]]:
    out: Dict[int, Optional[str]] = {}
    for n in sorted(set(numbers)):
        if len(out) >= LOOKUPS:
            notes.append(f"stale scan read {LOOKUPS} pull requests and stopped: the rest are unchecked")
            break
        try:
            out[n] = state_of(n)
        except OSError as exc:
            notes.append(f"#{n} unread ({exc}): its lines are unchecked")
            out[n] = None
    return out


def stale_roadmap(text: str, s: Settings, state_of: State, merged_names: Iterable[str], notes: List[str],
                  other: Optional[re.Pattern] = None) -> List[Stale]:
    """The open lines that cite a merged pull request, or whose ready slug has a merged job; a number named with another
    project (`other`) is not read."""
    lines = text.splitlines()
    open_items = [(span[0], t) for span in spans(lines, s) if not s.done.search(t := item_text(lines, span))]
    states = states_of((n for _, t in open_items for n in cites(t, other)), state_of, notes)
    names = set(merged_names)
    out = []
    for at, joined in open_items:
        why = [f"slug={w} has a merged job" for w in slugs(joined) if w in names]
        why += [f"cites merged #{n}" for n in cites(joined, other) if states.get(n) == MERGED]
        if why:
            out.append(Stale(f"roadmap line {at + 1}", "; ".join(why), short(joined)))
    return out


def stale_board(text: str, s: Settings, state_of: State, notes: List[str], other: Optional[re.Pattern] = None) -> List[Stale]:
    """The board rows with a clause that names a merged or closed pull request and says it waits, with no landing word
    beside it; a number named with another project (`other`) is not read."""
    rows = [(at, line) for at, line in enumerate(text.splitlines()) if BOARD_ROW.match(line)]
    states = states_of((int(n) for _, line in rows for n in PR.findall(without_other_project(line, other))), state_of, notes)
    out = []
    for at, line in rows:
        found = []
        clauses = CLAUSE.split(without_other_project(line, other))
        said_ended = {int(n) for c in clauses if RESOLVED.search(c) for n in PR.findall(c)}
        for clause in clauses:
            if s.pending.search(clause) and not RESOLVED.search(clause):
                found += [f"names {states[n]} #{n} as pending" for n in map(int, PR.findall(clause))
                          if states.get(n) in (MERGED, CLOSED) and n not in said_ended]
        if found:
            out.append(Stale(f"board row {at + 1}", "; ".join(dict.fromkeys(found)), short(line.strip("| "))))
    return out
