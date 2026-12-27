"""A measurement entry's figures cited from other entries and its SE arithmetic, checked with no model: warnings only."""

import math
import re
from decimal import Decimal

REF = re.compile(r"(?<![\w-])M-(\d{2,})(?![\w-])")
NUMBER = re.compile(r"(?<![\w#=.\-/:`])[+\u2212-]?\d+(?:\.\d+)?%?(?![\w-])")
LINK_TARGET = re.compile(r"\]\([^)]*\)")
SENTENCE_END = re.compile(r"(?:\.\s+[A-Z`(]|;|\n\s*\n)")
WINDOW = 70
WORDS = {w: i for i, w in enumerate(("no", "one", "two", "three", "four", "five", "six", "seven", "eight", "nine", "ten",
                                     "eleven", "twelve"))}
COUNT_RUNS = re.compile(r"in (\d+) runs: ((?:\d+, )*\d+)(?:,? and (\w+) zeros?)?")
COUNT_OF = re.compile(r"\(((?:\d+ of \d+(?:, | and ))+)(\w+) zeros?\)")
STATED_SUM = re.compile(r"\s{0,3}[,:)]?\s{0,3}(?:give|gives)\s+(?:a sum of p\(1-p\) of\s+)?(\d+\.\d+)")
STATED_SE = re.compile(r"p\(1-p\)/(\d+) over (?:the )?(\w+) bugs?, divided by (\d+): (\d+\.\d+)")
STATED_ROOT = re.compile(r"square root of (\d+\.\d+)/(\d+) over (\d+),? (\d+\.\d+)")
AFTER_COUNTS = 700


def _zeros(word: str | None) -> int:
    if not word:
        return 0
    return int(word) if word.isdigit() else WORDS.get(word.lower(), 0)


def _value(token: str) -> Decimal:
    return Decimal(token.lstrip("+\u2212-").rstrip("%"))


def values(text: str) -> set[Decimal]:
    """Every figure in a text, unsigned, with a percentage also as its fraction."""
    found = set()
    for hit in NUMBER.finditer(LINK_TARGET.sub("]", text)):
        number = _value(hit.group())
        found.add(number)
        if hit.group().endswith("%"):
            found.add(number / 100)
    return found


def _present(number: str, held: set[Decimal]) -> bool:
    value = _value(number)
    if value in held:
        return True
    return (not number.endswith("%") and value <= 1 and value * 100 in held) or \
        (number.endswith("%") and value / 100 in held)


def citations(body: str, own: str) -> list[tuple[int, str, str]]:
    """(offset, cited id, number) for each figure that follows an M-NN of another entry in its sentence."""
    text = LINK_TARGET.sub(lambda m: "]" + " " * (len(m.group()) - 1), body)
    marks = [m for m in REF.finditer(text) if f"M-{m.group(1)}" != own]
    every = list(REF.finditer(text))
    found = []
    for mark in marks:
        later = [m.start() for m in every if m.start() >= mark.end()]
        end = min(mark.end() + WINDOW, later[0] if later else len(text))
        stop = SENTENCE_END.search(text, mark.end(), end)
        end = stop.start() + 1 if stop else end
        for number in NUMBER.finditer(text, mark.end(), end):
            found.append((number.start(), f"M-{mark.group(1)}", number.group()))
    return found


def _line(offset: int, body: str, first: int) -> int:
    return first + body.count("\n", 0, offset)


def citation_warnings(body: str, own: str, first: int, others: dict[str, str]) -> list[str]:
    out, cache = [], {}
    for at, ident, number in citations(body, own):
        if ident not in others:
            out.append(f"line {_line(at, body, first)}: {own} cites {number} for {ident}, which has no entry here")
            continue
        held = cache.setdefault(ident, values(others[ident]))
        if not _present(number, held):
            out.append(f"line {_line(at, body, first)}: {own} cites {number} for {ident}, which does not state {number}: "
                       f"read it from {ident}'s entry, or say it is derived and how")
    return out


def _decimals(token: str) -> int:
    return len(token.partition(".")[2])


def _off(stated: str, computed: float, units: float) -> bool:
    return abs(float(stated) - computed) > units * 10 ** -_decimals(stated) + 1e-9


def _rates(match: re.Match) -> list[float]:
    if match.re is COUNT_RUNS:
        runs = int(match.group(1))
        return [int(c) / runs for c in match.group(2).split(", ")] + [0.0] * _zeros(match.group(3))
    pairs = [(int(a), int(b)) for a, b in re.findall(r"(\d+) of (\d+)", match.group(1))]
    return [a / b for a, b in pairs] + [0.0] * _zeros(match.group(2))


def se_warnings(body: str, own: str, first: int) -> list[str]:
    """Each sum or SE stated beside a list of per-bug counts, recomputed from the counts."""
    out = []
    groups = sorted([*COUNT_RUNS.finditer(body), *COUNT_OF.finditer(body)], key=lambda m: m.start())
    for i, group in enumerate(groups):
        rates = _rates(group)
        total = sum(p * (1 - p) for p in rates)
        stop = groups[i + 1].start() if i + 1 < len(groups) else len(body)
        tail = body[group.end():min(stop, group.end() + AFTER_COUNTS)]
        line = _line(group.start(), body, first)
        said = STATED_SUM.match(tail)
        if said and _off(said.group(1), total, 0.5):
            out.append(f"line {line}: {own} states a sum of p(1-p) of {said.group(1)} for {len(rates)} counts that sum to "
                       f"{total:.2f}")
        for se in STATED_SE.finditer(tail):
            n, bugs, divisor, stated = int(se.group(1)), se.group(2), int(se.group(3)), se.group(4)
            if bugs.lower() in WORDS and WORDS[bugs.lower()] != len(rates):
                out.append(f"line {line}: {own} sums over {bugs} bugs but lists {len(rates)} counts")
            computed = math.sqrt(total / n) / divisor
            if _off(stated, computed, 0.5):
                out.append(f"line {line}: {own} states an SE of {stated} from counts that give {computed:.3f} "
                           f"(square root of {total:.2f}/{n}, over {divisor})")
    return out


def root_warnings(body: str, own: str, first: int) -> list[str]:
    """`square root of S/n over D, X` stated beside any sum: X against the arithmetic of the numbers it prints."""
    out = []
    for hit in STATED_ROOT.finditer(body):
        total, n, divisor, stated = float(hit.group(1)), int(hit.group(2)), int(hit.group(3)), hit.group(4)
        computed = math.sqrt(total / n) / divisor
        if _off(stated, computed, 1.5):
            out.append(f"line {_line(hit.start(), body, first)}: {own} states {stated} for the square root of "
                       f"{hit.group(1)}/{n} over {divisor}, which is {computed:.3f}")
    return out


def entry_warnings(body: str, own: str, first: int, others: dict[str, str]) -> list[str]:
    """The warnings for one entry's text (its first line numbered `first`), against every entry's text by id."""
    return sorted(set(citation_warnings(body, own, first, others) + se_warnings(body, own, first)
                      + root_warnings(body, own, first)), key=lambda w: int(w.split(":", 1)[0][5:]))
