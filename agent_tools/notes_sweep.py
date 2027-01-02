"""Finished lines leave the coordinator's notes: a list line that ends with an (until ...) tag moves, with the lines nested under it, to a dated archive file once its tag is met, and in a notes file that is a markdown roadmap an item that ends with the done mark moves too (notes_roadmap); nothing is ever deleted."""

import json
import os
import re
import subprocess
import sys
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Callable, Dict, List, Optional, Tuple

from agent_tools import bounded, followups, lane_status
from tasks import github_host, projects
from tasks.projects import CoordinationRule, ProjectError
from tasks.projects_coordination import NotesFile

TAG = re.compile(r"\(until\s+([^()]*?)\s*\)")
TAG_END = re.compile(r"\(until\s+([^()]*?)\s*\)(?:\s*\(until\s+[^()]*?\s*\))*\s*$")
FORM = re.compile(r"#\d+|item:\S+|pid:\d+|\d{4}-\d{2}-\d{2}(?:[ T]\d{2}:\d{2})?")
LIST_LINE = re.compile(r"^([ \t]*)(?:[-*+]|\d+[.)])[ \t]+\S")
FENCE = re.compile(r"^[ \t]*(?:```|~~~)")
PULL = re.compile(r"#(\d+)")
ITEM = re.compile(r"item:(\S+)")
PID = re.compile(r"pid:(\d+)")
WHEN = re.compile(r"(\d{4})-(\d{2})-(\d{2})(?:[ T](\d{2}):(\d{2}))?")
MENTION_PULL = re.compile(r"(?<![\w&])#(\d+)\b")
MENTION_ITEM = re.compile(r"\bitem:([\w.\-]*\w)")
MENTION_PID = re.compile(r"\bpid[: ]\s*(\d+)\b", re.I)
LOOKUPS = 30
GH_SECS = 15
SHOWN = 60
FINISHED = ("MERGED", "CLOSED")
DONE_MARK = "[done as #{n}]"
SETTLE_ITEM = re.compile(r"^\s*(?:[-*+]|\d+[.)])\s")


class Pending(Exception):
    """A tag's fact cannot be read now: the line stays where it is."""


@dataclass
class Facts:
    """What a tag asks about the world: a pull request's state (MERGED, CLOSED, OPEN, or None when unread), a roadmap
    item's state (None when unread), whether a process runs and whether a version is tagged (None when unread). Each pull request is looked up once and at most
    `cap` times in a sweep; past the cap a pull request is unread."""
    pull_state: Callable[[int], Optional[str]] = lambda number: None
    item_state: Callable[[str], Optional[str]] = lambda key: None
    running: Callable[[int], bool] = lane_status.alive
    cap: int = LOOKUPS
    denied: Callable[[int], bool] = lane_status.denied
    tagged: Callable[[str], Optional[bool]] = lambda version: None
    _pulls: Dict[int, Optional[str]] = field(default_factory=dict)
    _asked: int = 0

    def pull(self, number: int) -> Optional[str]:
        if number not in self._pulls:
            if self._asked < self.cap:
                self._asked += 1
                self._pulls[number] = self.pull_state(number)
            else:
                return None
        return self._pulls[number]

    def item(self, key: str) -> Optional[str]:
        return self.item_state(key)

    def gone(self, pid: int) -> Optional[bool]:
        """Whether the process is gone; None when the system denies this caller the pid (some process holds it, so it is unread)."""
        if self.running(pid):
            return False
        return None if self.denied(pid) else True


@dataclass
class Result:
    lines: List[str] = field(default_factory=list)
    moved: int = 0
    findings: int = 0

    def say(self, text: str, finding: bool = False) -> None:
        self.lines.append(text)
        self.findings += finding


def met(tag: str, facts: Facts, now: datetime) -> Optional[bool]:
    """Whether the tag's end has come: True, False, or None when its fact is unread or the tag is not one of the four forms."""
    if found := re.fullmatch(PULL, tag):
        state = facts.pull(int(found.group(1)))
        return None if state is None else state in FINISHED
    if found := re.fullmatch(ITEM, tag):
        state = facts.item(found.group(1))
        return None if state is None else state == "done"
    if found := re.fullmatch(PID, tag):
        return facts.gone(int(found.group(1)))
    if found := re.fullmatch(WHEN, tag):
        year, month, day, hour, minute = (int(x or 0) for x in found.groups())
        try:
            return now.replace(tzinfo=None) >= datetime(year, month, day, hour, minute)
        except ValueError:
            return None
    return None


def _indent(line: str) -> int:
    body = line.lstrip(" \t")
    return len(line[:len(line) - len(body)].replace("\t", "    "))


def _block_end(lines: List[str], start: int) -> int:
    """The index after the list line at `start` and the lines nested under it (deeper indent; blank lines only between them)."""
    base, end = _indent(lines[start]), start + 1
    for i in range(start + 1, len(lines)):
        if not lines[i].strip():
            continue
        if _indent(lines[i]) <= base:
            break
        end = i + 1
    return end


def _plain(line: str) -> str:
    return line.rstrip("\r\n")


def _short(line: str) -> str:
    text = " ".join(_plain(line).split())
    return text if len(text) <= SHOWN else text[:SHOWN - 3] + "..."


def scan(lines: List[str]) -> Tuple[List[Tuple[int, int, str]], List[int], List[int]]:
    """The list lines that end with a tag (or a run of tags; the first counts) as (start, end, tag text) in file order, the
    indexes of the other lines a hint may be about (list lines and table rows, none in a code fence) and the indexes of the
    list lines with a tag of one of the four forms in the middle (these move nothing)."""
    tagged, plain, middle, fenced, i = [], [], [], False, 0
    while i < len(lines):
        text = _plain(lines[i])
        if FENCE.match(text):
            fenced = not fenced
        elif not fenced:
            listed = LIST_LINE.match(text)
            found = TAG_END.search(text) if listed else None
            if found:
                tagged.append((i, _block_end(lines, i), found.group(1)))
            elif listed and any(FORM.fullmatch(x) for x in TAG.findall(text)):
                middle.append(i)
            elif listed or text.lstrip().startswith("|"):
                plain.append(i)
        i += 1
    return tagged, plain, middle


def _named(text: str) -> List[Tuple[str, str]]:
    return ([("pull", n) for n in MENTION_PULL.findall(text)] + [("item", k) for k in MENTION_ITEM.findall(text)]
            + [("pid", p) for p in MENTION_PID.findall(text)])


def hint(text: str, facts: Facts) -> Optional[str]:
    """What an untagged line names that has finished (every fact it names is read and finished), or None."""
    named = _named(text)
    if not named:
        return None
    said = []
    for kind, value in named:
        if kind == "pull":
            state = facts.pull(int(value))
            ok, what = state in FINISHED, f"{state.lower() if state else ''} #{value}"
        elif kind == "item":
            state = facts.item(value)
            ok, what = state == "done", f"done item {value}"
        else:
            ok, what = facts.gone(int(value)) is True, f"dead pid {value}"
        if not ok:
            return None
        said.append(what)
    return ", ".join(dict.fromkeys(said))


def sweep_file(root: Path, note: NotesFile, cap_bytes: int, facts: Facts, now: datetime, apply: bool, out: Result,
               before_write: Optional[Callable[[], None]] = None, mark: str = DONE_MARK, item: re.Pattern = SETTLE_ITEM) -> None:
    """One notes file: its finished tagged blocks (and, in a roadmap, its items, read with the settle_item `item`, that end
    with the done mark `mark`) moved (or, without apply, named), then its roadmap findings, hints and limit findings."""
    path = root / note.path
    try:
        raw, stat = path.read_bytes(), path.stat()
    except OSError:
        return
    lines = raw.decode("utf-8", errors="surrogateescape").splitlines(keepends=True)
    tagged, plain, middle = scan(lines)
    take, taken = [], set()
    for start, end, tag in tagged:
        if start in taken:
            continue
        got = met(tag, facts, now)
        if got is None:
            out.say(f"unread {note.path}:{start + 1}: (until {tag}) is not read (a fact is unknown or the tag is not one of the four forms), so the line stays: {_short(lines[start])}", True)
        elif got:
            take.append((start, end, f"(until {tag})"))
            taken.update(range(start, end))
    said: List[Tuple[int, str]] = []
    if note.roadmap is not None:
        from agent_tools import notes_roadmap
        done, said = notes_roadmap.scan(lines, note.roadmap, mark, facts.tagged, now, taken, item)
        take = sorted(take + done)
        taken.update(i for start, end, _ in done for i in range(start, end))
    for start, _, label in take:
        out.say(f"{'moved' if apply else 'would move'} {note.path}:{start + 1} to {note.archive}/ {label}: {_short(lines[start])}")
    for i in middle:
        if i not in taken:
            out.say(f"check {note.path}:{i + 1}: has an (until ...) tag that does not end the line, so the line does not move; "
                    f"end the line with the tag: {_short(lines[i])}", True)
    for i, why in said:
        out.say(f"check {note.path}:{i + 1}: {why}: {_short(lines[i])}", True)
    named = {i for i, _ in said}
    for i in plain:
        if i not in taken and i not in named and (found := hint(_plain(lines[i]), facts)):
            out.say(f"check {note.path}:{i + 1}: names {found} and has no (until) tag: {_short(lines[i])}", True)
    if note.max_line_chars:
        for i, line in enumerate(lines):
            if len(_plain(line)) > note.max_line_chars and i not in taken:
                out.say(f"long {note.path}:{i + 1}: {len(_plain(line))} characters, over {note.max_line_chars}: {_short(line)}", True)
    left = sum(len(line.encode("utf-8", errors="surrogateescape")) for i, line in enumerate(lines) if i not in taken)
    if left > cap_bytes:
        out.say(f"big {note.path}: {left} bytes{' after the moves' if taken else ''}, over {cap_bytes}", True)
    if take and apply:
        _move(root, note, path, raw, stat, lines, take, now, out, before_write)


def _escape_part(part: str) -> str:
    """One path part with `%` and each `-` that touches another `-` or the part's edge written as %25 and %2D, so a joining `--` can only be a separator."""
    part = part.replace("%", "%25")
    return "".join("%2D" if c == "-" and (i in (0, len(part) - 1) or "-" in (part[i - 1], part[i + 1])) else c for i, c in enumerate(part))


def archive_name(note_path: str, now: datetime) -> str:
    """The day's archive file for a notes file: the date and the file's path without its extension, folders joined by `--` (a `-` beside another `-` or at a part's edge is escaped), so two different notes paths never share one."""
    parts = Path(note_path.replace("\\", "/")).with_suffix("").parts
    return f"{now.date().isoformat()}-{'--'.join(_escape_part(p) for p in parts)}.md"


def _move(root: Path, note: NotesFile, path: Path, raw: bytes, stat: os.stat_result, lines: List[str],
          take: List[Tuple[int, int, str]], now: datetime, out: Result, before_write: Optional[Callable[[], None]]) -> None:
    """Archive the blocks first, then replace the notes file only if it is still the bytes that were read; else undo the archive write and drop."""
    gone = {i for start, end, _ in take for i in range(start, end)}
    kept = "".join(line for i, line in enumerate(lines) if i not in gone).encode("utf-8", errors="surrogateescape")
    moved = "".join(line if line.endswith("\n") else line + "\n" for start, end, _ in take for line in lines[start:end])
    archive = root / note.archive / archive_name(note.path, now)
    before = archive.read_bytes() if archive.is_file() else None
    head = "" if before is not None else f"# Archived from {note.path}, {now.date().isoformat()}\n\n"
    archive.parent.mkdir(parents=True, exist_ok=True)
    archive.write_bytes((before or b"") + (head + moved).encode("utf-8", errors="surrogateescape"))
    if before_write:
        before_write()
    tmp = path.with_name(path.name + ".sweep")
    try:
        if path.stat().st_mtime_ns != stat.st_mtime_ns or path.read_bytes() != raw:
            raise OSError("changed")
        tmp.write_bytes(kept)
        if path.stat().st_mtime_ns != stat.st_mtime_ns:
            raise OSError("changed")
        os.replace(tmp, path)
    except OSError:
        if tmp.exists():
            tmp.unlink()
        if before is None:
            archive.unlink(missing_ok=True)
        else:
            archive.write_bytes(before)
        out.say(f"dropped {note.path}: it changed while the sweep ran, so nothing moved; the next sweep runs again", True)
        out.lines[:] = [x for x in out.lines if not x.startswith(f"moved {note.path}:")]
        return
    out.moved += len(take)


def sweep(rule: CoordinationRule, facts: Facts, now: Optional[datetime] = None, apply: bool = False,
          before_write: Optional[Callable[[], None]] = None, mark: str = DONE_MARK, item: re.Pattern = SETTLE_ITEM) -> Result:
    """Every notes file of the rule swept: the moves (made only with apply), the roadmap findings, the hints and the limit findings."""
    now, out = now or datetime.now(), Result()
    for note in rule.notes_files():
        sweep_file(rule.state_dir, note, rule.byte_cap(note.path), facts, now, apply, out, before_write, mark, item)
    return out


def roadmap_settings(name: str):
    """The project's md_roadmap settings (its done mark and settle_item among them), read from followups.json; the defaults
    with no followups.json."""
    from agent_tools import md_roadmap
    try:
        cfg = followups.load_config(name)
    except followups.FollowupsError:
        cfg = {}
    try:
        return md_roadmap.settings(cfg)
    except followups.FollowupsError as exc:
        raise ProjectError(str(exc)) from None


def _tags(root: Optional[Path]) -> Optional[set]:
    """The repository's tag names (git tag -l); None when they cannot be read."""
    if root is None:
        return None
    try:
        done = bounded.run(["git", "--no-optional-locks", "-C", str(root), "tag", "-l"], capture_output=True, check=False,
                           timeout=GH_SECS)
    except (OSError, subprocess.TimeoutExpired):
        return None
    return set(done.stdout.decode("utf-8", errors="replace").split()) if done.returncode == 0 else None


def tag_check(read: Callable[[], Optional[set]]) -> Callable[[str], Optional[bool]]:
    """Whether a version is tagged, as itself or with a leading v added or taken off; the tags are read once, on the first ask."""
    got: List[Optional[set]] = []

    def tagged(version: str) -> Optional[bool]:
        if not got:
            got.append(read())
        if got[0] is None:
            return None
        bare = version[1:] if version[:1] in "vV" else version
        return bool({version, bare, "v" + bare} & got[0])

    return tagged


def live_facts(name: str, github: Optional[str], host: str = github_host.DEFAULT_HOST, root: Optional[Path] = None) -> Facts:
    """The facts read from GitHub (gh), the project's roadmap file, the process table and the repository's tags."""
    states: Dict[str, Optional[str]] = {}

    def pull(number: int) -> Optional[str]:
        if not github:
            return None
        try:
            done = bounded.run(["gh", "pr", "view", str(number), "--repo", github, "--json", "state"], capture_output=True,
                               check=False, timeout=GH_SECS, **github_host.gh_kwargs(host))
            return str(json.loads(done.stdout).get("state") or "") or None if done.returncode == 0 else None
        except (OSError, ValueError, subprocess.TimeoutExpired):
            return None

    def item(key: str) -> Optional[str]:
        if not states:
            try:
                states.update({str(r.get("id")): r.get("state") for r in followups.roadmap_rows(name)})
            except (followups.FollowupsError, ProjectError, OSError, ValueError):
                states[""] = None
        return states.get(key)

    return Facts(pull, item, tagged=tag_check(lambda: _tags(root)))


def for_project(name: str, projects_file: Optional[Path] = None, apply: bool = False, now: Optional[datetime] = None,
                facts: Optional[Facts] = None) -> Optional[Result]:
    """The sweep of the project's notes; None when the project has no coordination block (nothing runs). Raises ProjectError on
    a bad config; the done mark is read only when a notes file is a roadmap."""
    proj = projects.load_project(name, projects_file) if projects_file else projects.load_project(name)
    if proj.coordination is None:
        return None
    mark, item = DONE_MARK, SETTLE_ITEM
    if any(n.roadmap for n in proj.coordination.notes_files()):
        settings = roadmap_settings(name)
        mark, item = settings.mark, settings.item
    return sweep(proj.coordination, facts or live_facts(name, proj.github, proj.github_host, proj.root), now, apply, mark=mark,
                 item=item)


def main(args) -> int:
    from agent_tools import review
    try:
        proj = review.project(args.project, github=False)
        found = for_project(proj.name, apply=args.apply)
    except (ProjectError, review.ReviewError) as exc:
        print(f"notes-sweep: {exc}", file=sys.stderr)
        return 2
    if found is None:
        return 0
    if args.json:
        print(json.dumps({"apply": args.apply, "moved": found.moved, "findings": found.findings, "lines": found.lines}, indent=1))
    else:
        print("\n".join(found.lines))
    return 1 if found.findings else 0
