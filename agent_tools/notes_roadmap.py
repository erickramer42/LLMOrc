"""A notes file that is a markdown roadmap, read with no model: its done items to archive and its stale lines to name, never moved."""

import re
from datetime import date, datetime
from typing import Callable, List, Optional, Set, Tuple

from agent_tools import notes_sweep
from tasks.projects_coordination import RoadmapKeys

HEADING = re.compile(r"^#{1,6}\s")
READY = re.compile(r"\[ready:")
Take = Tuple[int, int, str]
Said = Tuple[int, str]


def mark_pattern(mark: str) -> re.Pattern:
    """The done mark (text with one {n}, such as "[done as #{n}]") with any number in place of {n}."""
    before, after = mark.split("{n}")
    return re.compile(re.escape(before) + r"\d+" + re.escape(after))


def _own(lines: List[str], start: int, end: int, item: re.Pattern) -> List[int]:
    """The item's own lines as md_roadmap.spans reads them with the project's settle_item (`item`), so the mark its settle
    pass writes ends the last of them: the list line and the indented non-blank lines right under it, up to the first
    blank line or line `item` matches (with the default, a nested list line is an item of its own)."""
    out = [start]
    for i in range(start + 1, end):
        text = notes_sweep._plain(lines[i])
        if not text.strip() or item.match(text) or text[:1] not in " \t":
            break
        out.append(i)
    return out


def _day(text: str, pattern: re.Pattern, today: date) -> Optional[date]:
    """The first date in the line: groups year, month, day, or month and day alone (the latest such day not after today)."""
    found = pattern.search(text)
    if not found:
        return None
    try:
        parts = [int(x) for x in found.groups()[:3]]
        if len(parts) == 3:
            return date(*parts)
        day = date(today.year, *parts)
        return day if day <= today else date(today.year - 1, *parts)
    except (TypeError, ValueError):
        return None


def scan(lines: List[str], keys: RoadmapKeys, mark: str, tagged: Callable[[str], Optional[bool]], now: datetime,
         taken: Set[int], item: re.Pattern) -> Tuple[List[Take], List[Said]]:
    """The done items to move as (start, end, the mark) and the lines to name as (index, why), none in a code fence nor in
    `taken` (the lines an (until ...) tag moves); `item` is the project's settle_item, which says where an item's own
    lines end."""
    done_mark, held, followup = mark_pattern(mark), re.compile(keys.held_re), re.compile(keys.followup_re)
    when, release = re.compile(keys.date_re), re.compile(keys.release_re)
    take: List[Take] = []
    said: List[Said] = []
    gone: Set[int] = set()
    fenced, heading = False, ""
    for i, line in enumerate(lines):
        text = notes_sweep._plain(line)
        if notes_sweep.FENCE.match(text):
            fenced = not fenced
            continue
        if not fenced and HEADING.match(text):
            heading = text
        if fenced or i in taken or i in gone:
            continue
        if not notes_sweep.LIST_LINE.match(text):
            found = release.match(text)
            if found and tagged(found.group(1)) is True:
                said.append((i, f"the release section of {found.group(1)}, which is tagged: archive or trim it by hand"))
            continue
        end = notes_sweep._block_end(lines, i)
        own = _own(lines, i, end, item)
        tail = notes_sweep._plain(lines[own[-1]]).rstrip()
        ends = [m for m in done_mark.finditer(tail) if m.end() == len(tail)]
        inside = [j for j in own if any(m.end() != len(notes_sweep._plain(lines[j]).rstrip())
                                        for m in done_mark.finditer(notes_sweep._plain(lines[j])))]
        if inside:
            said.append((inside[0], "has the done mark inside a line, so the item does not move; end the item with the mark "
                                    "or split the list"))
            continue
        if ends:
            if not any(j in taken for j in range(i, end)):
                take.append((i, end, ends[-1].group(0)))
                gone.update(range(i, end))
            continue
        joined = " ".join(notes_sweep._plain(lines[j]).strip() for j in own)
        if (found := held.search(joined)) and tagged(found.group(1)) is True:
            said.append((i, f"is held until {found.group(1)} is tagged, and {found.group(1)} is tagged"))
            continue
        if (keys.stale_days and end == i + 1 and (followup.search(text) or followup.search(heading))
                and not notes_sweep.TAG.search(text) and not READY.search(text)
                and (day := _day(text, when, now.date())) and (now.date() - day).days > keys.stale_days):
            said.append((i, f"is a follow-up from {day.isoformat()}, {(now.date() - day).days} days old (over {keys.stale_days}), "
                            "with no (until) or ready tag"))
    return take, said
