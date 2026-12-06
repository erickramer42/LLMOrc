"""A CHANGELOG's Unreleased section merged three ways by its bullets; pure, no git."""

import difflib
import re
from dataclasses import dataclass, field

UNRELEASED = re.compile(r"^##\s+\[?Unreleased\]?\s*$", re.I)
SECTION = re.compile(r"^##\s")
GROUP = re.compile(r"^###\s")
BULLET = re.compile(r"^[-*]\s")
LEAD = re.compile(r"^[-*]\s+\*\*(.+?)\*\*")
NEAR_RATIO = 0.75


class ChangelogError(Exception):
    """A changelog the union cannot merge; the message says what to resolve by hand."""


@dataclass
class Group:
    heading: str
    prose: tuple
    bullets: list


@dataclass
class Parsed:
    before: list
    groups: list
    after: list


@dataclass
class Merged:
    text: str
    added: int = 0
    exact: int = 0
    dropped: int = 0
    near: list = field(default_factory=list)


def parse(text: str, side: str) -> Parsed:
    lines = text.splitlines()
    start = next((i for i, x in enumerate(lines) if UNRELEASED.match(x)), None)
    if start is None:
        raise ChangelogError(f"no '## [Unreleased]' heading on {side}")
    end = next((i for i in range(start + 1, len(lines)) if SECTION.match(lines[i])), len(lines))
    groups, current = [], Group("", (), [])
    for line in lines[start + 1:end]:
        if GROUP.match(line):
            groups.append(current)
            current = Group(line.strip(), (), [])
        elif BULLET.match(line):
            current.bullets.append(line.rstrip())
        elif line.strip() and line[:1].isspace() and current.bullets:
            current.bullets[-1] += "\n" + line.rstrip()
        elif line.strip():
            current.prose += (line.rstrip(),)
    groups.append(current)
    return Parsed(lines[:start + 1], [g for g in groups if g.heading or g.prose or g.bullets],
                  lines[end:])


def _norm(bullet: str) -> str:
    return " ".join(bullet.split())


def _three_way(base, head, onto, what: str):
    if head == onto or head == base:
        return onto
    if onto == base:
        return head
    raise ChangelogError(f"both sides change {what}; resolve it by hand")


def near(a: str, b: str) -> bool:
    lead_a, lead_b = LEAD.match(a), LEAD.match(b)
    if lead_a and lead_b and _norm(lead_a.group(1)).lower() == _norm(lead_b.group(1)).lower():
        return True
    matcher = difflib.SequenceMatcher(None, _norm(a), _norm(b), autojunk=False)
    return matcher.quick_ratio() >= NEAR_RATIO and matcher.ratio() >= NEAR_RATIO


def _bullets(parsed: Parsed) -> set:
    return {_norm(b) for g in parsed.groups for b in g.bullets}


def _prose(base: Parsed, head: Parsed, onto: Parsed, heading: str) -> tuple:
    def of(p):
        return next((g.prose for g in p.groups if g.heading == heading), ())
    return _three_way(of(base), of(head), of(onto), f"the text under {heading or 'Unreleased'}")


def _pair(onto_kept: list, bullet: str):
    return next((o for o in onto_kept if near(bullet, o)), None)


def _render_bullet(onto_bullet: str, heads: list, labels) -> list:
    if not heads:
        return [onto_bullet]
    return ([f"<<<<<<< {labels[0]}"] + heads + ["======="] + [onto_bullet]
            + [f">>>>>>> {labels[1]}"])


def _place(kept: list, new: list) -> list:
    """The kept onto bullets with each new head bullet after the head bullet before it that
    is kept, or first; new is (bullet, the head bullets before it, nearest first)."""
    out = list(kept)
    for bullet, before in new:
        at = next((out.index(b) + 1 for b in before if b in out), 0)
        while at < len(out) and out[at] in {n for n, _ in new} and out[at] != bullet:
            at += 1
        out.insert(at, bullet)
    return out


def _sort_head(head: Parsed, in_base: set, in_onto: set, onto_kept: list, out: Merged) -> tuple:
    """Head bullets by fate: (onto bullet -> close head bullets, heading -> new bullets placed)."""
    pairs: dict = {}
    new: dict = {}
    for group in head.groups:
        for index, bullet in enumerate(group.bullets):
            key = _norm(bullet)
            if key in in_base:
                continue
            if key in in_onto:
                out.exact += 1
                continue
            match = _pair(onto_kept, bullet)
            if match is not None:
                pairs.setdefault(match, []).append(bullet)
                out.near.append((group.heading, bullet, match))
                continue
            before = [_canon(b, onto_kept) for b in reversed(group.bullets[:index])]
            new.setdefault(group.heading, []).append((bullet, before))
            out.added += 1
    return pairs, new


def _canon(bullet: str, onto_kept: list) -> str:
    """The onto spelling of a head bullet that differs only in whitespace."""
    key = _norm(bullet)
    return next((o for o in onto_kept if _norm(o) == key), bullet)


def merge(base_text: str, head_text: str, onto_text: str, labels=("head", "onto")) -> Merged:
    """Each side's Unreleased bullets, less what either side removed from the base; a head
    bullet that repeats an onto bullet exactly is dropped, one close to it is kept beside it
    inside conflict markers for a person to pick. A new head bullet goes after the head bullet
    before it. Text outside the section merges only when at most one side changed it."""
    base, head = parse(base_text, "the base"), parse(head_text, labels[0])
    onto = parse(onto_text, labels[1])
    before = _three_way(base.before, head.before, onto.before, "the text above Unreleased")
    after = _three_way(base.after, head.after, onto.after, "the releases below Unreleased")
    in_base, in_head, in_onto = _bullets(base), _bullets(head), _bullets(onto)
    gone = (in_base - in_head) | (in_base - in_onto)
    out = Merged("", dropped=len(gone))
    onto_kept = [b for g in onto.groups for b in g.bullets if _norm(b) not in gone]
    pairs, new = _sort_head(head, in_base, in_onto, onto_kept, out)
    order = [g.heading for g in onto.groups]
    order += [g.heading for g in head.groups if g.heading not in order]
    body = []
    for heading in order:
        kept = [b for g in onto.groups if g.heading == heading for b in g.bullets
                if _norm(b) not in gone]
        bullets = [x for b in _place(kept, new.get(heading, []))
                   for x in _render_bullet(b, pairs.get(b, []), labels)]
        prose = list(_prose(base, head, onto, heading))
        if not (bullets or prose):
            continue
        body += ([heading, ""] if heading else []) + prose + ([""] if prose else []) + bullets + [""]
    out.text = "\n".join(before + [""] + body + after).rstrip("\n") + "\n"
    return out
