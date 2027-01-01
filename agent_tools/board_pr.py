"""A pull request's board line set, added or dropped by number inside the lanes.json limits, with its roadmap line on a merge."""

import json
import re
import subprocess
from dataclasses import dataclass, field
from pathlib import Path

from agent_tools import board_check, board_edit, bounded, followups, md_roadmap, roadmap, roadmap_stale
from tasks import github_host

BULLET = re.compile(r"^(\s*(?:[-*+]\s+)?)")
HEADING = re.compile(r"#+\s")
MERGED = "MERGED"


class BoardPrError(ValueError):
    """The edit cannot be made; the message names the fix."""


@dataclass
class Done:
    status: int
    lines: list = field(default_factory=list)
    written: bool = False


def _leads(number: int) -> re.Pattern:
    return re.compile(r"^\s*(?:[-*+]\s+)?(?:PR\s+)?#" + str(int(number)) + r"(?!\d)")


def owned(lines: list[str], number: int) -> list[int]:
    """The 0-based indexes of the pull request's lines: lines that are neither a heading nor a table row and that start,
    after an optional bullet, with #N."""
    lead = _leads(number)
    return [i for i, x in enumerate(lines) if not x.lstrip().startswith("|") and not HEADING.match(x.lstrip())
            and lead.match(x)]


def line_for(number: int, text: str, old: str | None = None) -> str:
    """The text as the pull request's line, after a bullet: #N put after the bullet when the text lacks it; a text
    with no bullet gets the bullet and indent of the line it replaces (`old`), else "- "; one naming another number
    first is refused."""
    if "\n" in text or "\r" in text or not text.strip():
        raise BoardPrError("the line is one non-empty line: join it")
    lead = BULLET.match(text).group(1)
    rest = text[len(lead):]
    if not lead.strip():
        lead = BULLET.match(old).group(1) if old is not None else lead
    if not lead.strip():
        lead += "- "
    if _leads(number).match(rest):
        return lead + rest
    if re.match(r"(?:PR\s+)?#\d", rest):
        raise BoardPrError(f"the line starts with another number, not #{number}: start it with #{number}")
    return f"{lead}#{number} {rest}"


def set_line(text: str, number: int, new: str, section: str | None) -> str:
    """The board with the pull request's line replaced, or added under `section` when it has none."""
    lines = text.split("\n")
    found = owned(lines, number)
    if len(found) > 1:
        raise BoardPrError(f"#{number} leads lines {', '.join(str(i + 1) for i in found)}: drop it and set it again")
    if found:
        lines[found[0]] = line_for(number, new, lines[found[0]])
        return "\n".join(lines)
    line = line_for(number, new)
    if not section:
        raise BoardPrError(f"the board has no line for #{number}: name --section to add one")
    try:
        return board_edit.add_line(text, section, line)
    except board_edit.BoardEditError as exc:
        raise BoardPrError(str(exc)) from None


def drop_line(text: str, number: int) -> str:
    """The board with every line of the pull request taken out."""
    lines = text.split("\n")
    gone = set(owned(lines, number))
    return "\n".join(x for i, x in enumerate(lines) if i not in gone)


def over(text: str, r: board_check.Rules) -> list[str]:
    """Each limit the text breaks: its line count, its bytes and each line past the character cap."""
    return board_check.size_problems(text, r)


def merge_commit(repo: str, number: int, run, host: str = github_host.DEFAULT_HOST) -> str:
    """The merge commit of a merged pull request; a refusal when gh cannot tell or it is not merged."""
    args = ["gh", "pr", "view", str(int(number)), "--repo", repo, "--json", "state,mergeCommit"]
    try:
        done = (run or bounded.run)(args, capture_output=True, check=False, timeout=bounded.GH_SECS,
                                    **github_host.gh_kwargs(host))
    except subprocess.TimeoutExpired:
        raise BoardPrError(f"gh pr view {number} gave no answer: nothing changed") from None
    if done.returncode != 0:
        raise BoardPrError(f"gh pr view {number} failed, so the merge is not known: nothing changed")
    data = json.loads(done.stdout)
    if data.get("state") != MERGED:
        raise BoardPrError(f"#{number} is {str(data.get('state')).lower()} on GitHub, not merged: drop its line "
                           f"with --drop instead")
    return str((data.get("mergeCommit") or {}).get("oid") or "")


def settle_roadmap(proj, number: int, sha: str, run=None) -> list[str]:
    """The roadmap lines the merged pull request finished settled: a markdown roadmap's line whose ready slug is one of the
    merge's names marked done in place (a line that only cites the number is reported, not marked), a roadmap file's
    doing item marked done at the merge commit; the lines say what changed. Raises when the roadmap cannot be read or
    written."""
    cfg = followups.load_config(proj.name)
    records = roadmap_stale.records_of(proj.name)
    names = frozenset(r["item"] for r in records if r.get("pr") == number)
    other = roadmap_stale.other_projects(proj.name)
    if cfg.get("source", followups.MARKDOWN) != followups.ROADMAP:
        result = md_roadmap.settle_file(md_roadmap.config_path(cfg), [md_roadmap.Merge(number, names)],
                                        md_roadmap.settings(cfg), other)
        return [md_roadmap.report(result) or f"roadmap: no line names #{number}"]
    rc = roadmap.config(proj)
    out, doing = [], []
    for row in followups.roadmap_rows(proj.name):
        if row["state"] == "done":
            continue
        if row["id"] not in names and number not in md_roadmap.cites(roadmap.text(row), other):
            continue
        if row["state"] != "doing":
            out.append(f"roadmap: {row['id']} is {row['state']}, not doing: settle it by hand")
            continue
        doing.append(row["id"])
    if doing:
        roadmap.on_trunk(rc, sha, run)
    for key in doing:
        roadmap.done(rc, key, sha, run=run)
        out.append(f"roadmap: {key} done at {sha[:8]}")
    return out or [f"roadmap: no item names #{number}"]


SETTLE_FAILS = (roadmap.RoadmapError, followups.FollowupsError, BoardPrError, OSError, ValueError, KeyError)


def apply(path: Path, r: board_check.Rules, edit, drop: bool = False, before_write=None, root=None, run=None) -> Done:
    """The edit written under the board's lock when the board it leaves breaks no limit and has no shape problem the
    old board did not, nor, given `root`, a branch it names that git lacks or the trunk holds (a drop always may: it
    only shrinks the board); `before_write` runs once the edit is known good and before it is written, and when it
    raises the board stays as it was; a board write that fails after it is a refusal that keeps what it said."""
    try:
        with board_edit.locked(path):
            try:
                text, eol = board_edit.read(path)
            except OSError:
                return Done(2, [f"refused: no such file: {r.file}: set board.file in lanes.json"])
            try:
                new = edit(text)
            except BoardPrError as exc:
                return Done(1, [f"refused: {exc}"])
            broken = [] if drop else over(new, r)
            if broken:
                return Done(1, ["refused, board unchanged: over its limits:", *(f"- {x}" for x in broken)])
            fresh = [] if drop else board_check.new_form_problems(text, new, r)
            if not drop and root is not None:
                fresh += board_check.new_branch_problems(text, new, r, root, run)
            if fresh:
                return Done(1, ["refused, board unchanged: board check would refuse it:", *(f"- {x}" for x in fresh)])
            try:
                said = list(before_write()) if before_write else []
            except SETTLE_FAILS as exc:
                return Done(1, [f"refused, board unchanged: {' '.join(str(exc).split())}"])
            if new == text:
                return Done(0, said + ["board: no change"])
            try:
                board_edit.write(path, new, eol)
            except OSError as exc:
                kept = ", the roadmap lines above stay settled" if said else ""
                return Done(1, said + [f"refused: the board write failed ({' '.join(str(exc).split())}), so the line "
                                       f"is still there{kept}: rerun to drop it"])
            return Done(0, said + [f"board: {len(new.encode('utf-8'))} bytes, {len(new.splitlines())} lines"], True)
    except BlockingIOError as exc:
        return Done(1, [f"refused: {exc}: retry"])
