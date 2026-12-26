"""A merged pull request's posted review follow-ups as markdown Follow-ups bullets, under the roadmap lock, deduped by file:line (ADR-0143)."""

import json
import os
import re
import tempfile
import zlib
from pathlib import Path
from typing import Callable, List, Optional, Tuple

from agent_tools import followups, roadmap
from tasks import pr_review, pr_rules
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


def other_heads(board: Board, proj: Project, record: dict, number: int, merge: str) -> List[dict]:
    """The follow-ups posted at the pull request's other heads whose quote is still at the merge commit, less those
    the merged head's record already has or a blocker holding there names: a concern holds no review (ADR-0176), so
    one a later read was silent on is still a roadmap item."""
    seen = {(f["file"], f.get("quote") or "") for f in posted(record)}
    seen |= {(f["file"], f["quote"]) for f in record.get("standing") or [] if f.get("severity") == "blocker"}
    out = []
    for _, other in pr_rules.pr_records(board, proj.github, number):
        if other.get("head") == record.get("head"):
            continue
        for f in posted(other):
            key = (f["file"], f.get("quote") or "")
            if key in seen or not key[1] or not proj.tracked(merge, f["file"]):
                continue
            if pr_review.line_of(proj.show(merge, f["file"]), key[1]) is not None:
                seen.add(key)
                out.append(f)
    return out


def area(path: str) -> str:
    """The top folder of the path as a tag word; root for a file at the top."""
    top = path.split("/", 1)[0] if "/" in path else "root"
    return AREA.sub("-", top.lower()).strip("-_") or "root"


CLAIM_CAP, WHY_CAP = 300, 200
INERT = ((re.compile(r"\[ready:", re.I), "(ready:"), (re.compile(r"\bDone when:", re.I), "Done when -"),
         (re.compile(r"\bDesign intent:", re.I), "Design intent -"), (re.compile(r"\bneeds(?=\s+[a-z0-9])", re.I), "needs:"))
LINED = re.compile(r":\d+$")


def _flat(text: str, cap: int) -> str:
    """The model's text on one line, cut to cap characters, with each word the dispatcher reads from a queued line
    (the ready tag, `Done when:`, `Design intent:`, `needs <id>`) made inert: the text is a reviewer model's, and
    nobody reads it between the review and the job it becomes."""
    out = re.sub(r"\s+", " ", text or "").strip()
    for pattern, plain in INERT:
        out = pattern.sub(plain, out)
    return out if len(out) <= cap else out[:cap - 3].rstrip() + "..."


def bullet(f: dict, where: str, number: int, merge: str, mode: str) -> str:
    """One Follow-ups bullet: the place, the claim, where it came from and, tagged, the ready tag with a slug by
    pull request and place (and claim, for a file alone), so two follow-ups never share a dispatcher id."""
    why = f"; {_flat(f['why'], WHY_CAP)}" if f.get("why") else ""
    claim = _flat(f.get("claim"), CLAIM_CAP)
    line = f"- `{where}`: {claim} (review follow-up of #{number} at {merge[:8]}{why})"
    if mode != TAGGED:
        return line
    own = where if LINED.search(where) else f"{where}\0{claim}"
    slug = f"rf{number}-{zlib.crc32(own.encode('utf-8')):08x}"
    return f"{line} [ready: {MODEL} {EFFORT} area={area(f['file'])} slug={slug}]"


def _named(where: str) -> re.Pattern:
    """An item that opens with the place, as bullet writes it (backticks and a list marker optional)."""
    end = r"(?!\d)" if LINED.search(where) else r"(?![\w/-]|:\d|\.\w)"
    return re.compile(r"^(?:[-*+]|\d+[.)])?\s*`?" + re.escape(where) + end)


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


def insert(text: str, cfg: dict, new: List[Tuple[str, str, str]]) -> Tuple[str, List[str]]:
    """The roadmap text with each (place, bullet, claim) appended to the section unless an open bullet, or one added
    just now, opens with its place: at a file:line that is enough; at a file alone the bullet must also hold the
    claim, since any claim about the file shares the place. The bullets added. Raises Retry when the roadmap has no
    such section."""
    try:
        open_items = followups.items(text, cfg)
    except followups.FollowupsError as exc:
        raise Retry(str(exc)) from None
    added = []
    for where, line, claim in new:
        named = _named(where)
        if any(named.search(i) and (LINED.search(where) or claim in i) for i in open_items + added):
            continue
        added.append(line)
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
        quote = f.get("quote") or ""
        line = pr_review.line_of(proj.show(merge, f["file"]), quote) if quote else None
        if line is None and quote and proj.tracked(head, f["file"]):
            line = pr_review.line_of(proj.show(head, f["file"]), quote)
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
    if not found and not any(r.get("head") != pull["head"] for _, r in pr_rules.pr_records(board, proj.github, number)):
        return []
    merge = pull.get("merge_sha") or ""
    if not merge:
        raise Retry(f"#{number} has no merge commit yet")
    _merge_commit(proj, merge)
    found += other_heads(board, proj, record, number, merge)
    if not found:
        return []
    located, gone = places(proj, found, merge, pull["head"])
    try:
        cfg = (config or followups.load_config)(project)
    except followups.FollowupsError as exc:
        raise Retry(str(exc)) from None
    path = _path(cfg)
    new = [(at, bullet(f, at, number, merge, proj.review_followups), _flat(f.get("claim"), CLAIM_CAP))
           for f, at in located]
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
