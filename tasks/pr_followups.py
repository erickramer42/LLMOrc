"""A merged pull request's posted review follow-ups as markdown Follow-ups bullets, under the roadmap lock, deduped by file:line (ADR-0143)."""

import json
import os
import re
import tempfile
import zlib
from pathlib import Path
from typing import Callable, List, Optional, Tuple

from agent_tools import followups, roadmap
from tasks import pr_review
from tasks.board import Board, TaskError
from tasks.projects import Project, ProjectError

OFF, TAGGED, UNTAGGED = "off", "tagged", "untagged"
MODES = (OFF, TAGGED, UNTAGGED)
MODEL, EFFORT = "sonnet", "medium"
AREA = re.compile(r"[^a-z0-9_-]+")


class Retry(Exception):
    """The bullets cannot be written now (the roadmap is locked, the merge commit is not in the clone, the
    roadmap cannot be read); the pass keeps the pull request to try again."""


def posted(record: dict) -> List[dict]:
    """The follow-ups of each review posted from the record (its earlier ones too), once per file and quote, less
    any a blocker that holds at the head names: a holding blocker is a fix, never a roadmap item."""
    holding = {(f["file"], f["quote"]) for f in record.get("standing") or [] if f.get("severity") == "blocker"}
    seen, out = set(holding), []
    for review in list(record.get("earlier") or []) + [record.get("review")]:
        if not review or review.get("id") is None:
            continue
        for f in review.get("followups") or []:
            if f.get("file") and (f["file"], f.get("quote") or "") not in seen:
                seen.add((f["file"], f.get("quote") or ""))
                out.append(f)
    return out


def area(path: str) -> str:
    """The top folder of the path as a tag word; root for a file at the top."""
    top = path.split("/", 1)[0] if "/" in path else "root"
    return AREA.sub("-", top.lower()).strip("-_") or "root"


def _flat(text: str) -> str:
    return re.sub(r"\s+", " ", (text or "").replace("[ready:", "(ready:")).strip()


def bullet(f: dict, where: str, number: int, merge: str, mode: str) -> str:
    """One Follow-ups bullet: the place, the claim, where it came from and, tagged, the ready tag with a slug by
    pull request and place, so two follow-ups never share a dispatcher id."""
    why = f"; {_flat(f['why'])}" if f.get("why") else ""
    line = f"- `{where}`: {_flat(f.get('claim'))} (review follow-up of #{number} at {merge[:8]}{why})"
    if mode != TAGGED:
        return line
    slug = f"rf{number}-{zlib.crc32(where.encode('utf-8')):08x}"
    return f"{line} [ready: {MODEL} {EFFORT} area={area(f['file'])} slug={slug}]"


def _named(where: str) -> re.Pattern:
    end = r"(?!\d)" if re.search(r":\d+$", where) else r"(?![\w/-]|:\d|\.\w)"
    return re.compile(r"(?<![\w/.-])" + re.escape(where) + end)


def _section(lines: List[str], head: re.Pattern) -> Tuple[int, int]:
    """The index of the section's heading and of the first line past it."""
    for at, line in enumerate(lines):
        if head.match(line):
            level = len(line) - len(line.lstrip("#"))
            for end in range(at + 1, len(lines)):
                hashes = len(lines[end]) - len(lines[end].lstrip("#"))
                if hashes and lines[end][hashes:hashes + 1] == " " and hashes <= level:
                    return at, end
            return at, len(lines)
    raise Retry(f"the roadmap has no section matching {head.pattern}")


def insert(text: str, cfg: dict, new: List[Tuple[str, str]]) -> Tuple[str, List[str]]:
    """The roadmap text with each (place, bullet) whose place no open bullet names appended to the section, and the
    bullets added."""
    open_items = followups.items(text, cfg)
    added, places = [], []
    for where, line in new:
        named = _named(where)
        if any(named.search(i) for i in open_items + places):
            continue
        added.append(line)
        places.append(where)
    if not added:
        return text, []
    eol = "\r\n" if "\r\n" in text else "\n"
    lines = text.splitlines(keepends=True)
    start, end = _section(lines, re.compile(cfg["section"]))
    last = max(i for i in range(start, end) if lines[i].strip())
    if not lines[last].endswith(("\n", "\r")):
        lines[last] += eol
    lines[last + 1:last + 1] = [a + eol for a in added]
    return "".join(lines), added


def _path(cfg: dict) -> Path:
    if cfg.get("source", followups.MARKDOWN) != followups.MARKDOWN:
        raise TaskError("review_followups writes a markdown Follow-ups section; this project's followups source is "
                        "the roadmap file")
    path = os.path.expandvars(cfg["roadmap"])
    if "$" in path:
        raise Retry(f"the roadmap path {cfg['roadmap']} names an unset variable")
    return Path(path)


def _write(path: Path, text: str) -> None:
    with tempfile.NamedTemporaryFile("w", encoding="utf-8", newline="", dir=path.parent, delete=False,
                                     prefix=f".{path.name}.") as handle:
        handle.write(text)
    roadmap.replace(handle.name, path)


def _merge_commit(proj: Project, sha: str) -> None:
    """The merge commit in the clone, fetched by id when it lacks it."""
    try:
        proj.resolve(sha)
        return
    except ProjectError:
        pass
    try:
        proj.git("fetch", "--quiet", "--no-tags", f"https://github.com/{proj.github}.git", sha)
        proj.resolve(sha)
    except ProjectError as exc:
        raise Retry(f"merge commit {sha[:12]} is not in the clone: {exc}") from None


def places(proj: Project, found: List[dict], merge: str, head: str) -> Tuple[List[Tuple[dict, str]], List[str]]:
    """Each follow-up with its file:line at the merge commit (the quote's line there, else at the head, else the
    file alone), and the files gone at the merge commit, whose follow-ups are skipped."""
    out, gone = [], []
    for f in found:
        if not proj.tracked(merge, f["file"]):
            gone.append(f["file"])
            continue
        line = pr_review.line_of(proj.show(merge, f["file"]), f.get("quote") or "")
        if line is None and proj.tracked(head, f["file"]):
            line = pr_review.line_of(proj.show(head, f["file"]), f.get("quote") or "")
        out.append((f, f"{f['file']}:{line}" if line else f["file"]))
    return out, gone


def step(board: Board, project: str, pull: dict, number: int,
         config: Optional[Callable[[str], dict]] = None) -> List[str]:
    """Adds the merged pull request's review follow-ups to the Follow-ups section when the project's
    review_followups is tagged or untagged; one line saying what was added or skipped. Raises Retry when the pass
    should try again."""
    proj = pr_review.github_project(board, project)
    if proj.review_followups == OFF:
        return []
    where = pr_review.record_path(board, proj.github, number, pull["head"])
    if not where.is_file():
        return []
    try:
        record = json.loads(where.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise Retry(f"cannot read the record of #{number} at {pull['head'][:12]}: {exc}") from None
    found = posted(record)
    if not found:
        return []
    merge = pull.get("merge_sha") or ""
    if not merge:
        raise Retry(f"#{number} has no merge commit yet")
    _merge_commit(proj, merge)
    located, gone = places(proj, found, merge, pull["head"])
    try:
        cfg = (config or followups.load_config)(project)
    except followups.FollowupsError as exc:
        raise Retry(str(exc)) from None
    path = _path(cfg)
    new = [(at, bullet(f, at, number, merge, proj.review_followups)) for f, at in located]
    try:
        with roadmap.locked(path):
            try:
                text = path.read_bytes().decode("utf-8")
            except (OSError, UnicodeDecodeError) as exc:
                raise Retry(f"cannot read the roadmap: {exc}") from None
            changed, added = insert(text, cfg, new)
            if added:
                _write(path, changed)
    except roadmap.RoadmapError as exc:
        raise Retry(str(exc)) from None
    said = f"follow-ups: #{number} added {len(added)} of {len(found)} to {path.name}"
    if len(located) > len(added):
        said += f", {len(located) - len(added)} already open"
    if gone:
        said += f", {len(gone)} skipped (gone at {merge[:8]}: {', '.join(sorted(set(gone)))})"
    return [said]
