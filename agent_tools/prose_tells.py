"""The words of generated prose and marketing copy, one list for the docs lint, unslop and the review bodies pr-watch posts."""

import re
from typing import List, Tuple

SLOP: List[Tuple[str, str]] = [
    (r"\b(?:powerful|seamless(?:ly)?|blazing(?:ly)?|cutting-edge|state-of-the-art|game-chang\w*"
     r"|revolutionary|effortless(?:ly)?|leverag(?:e|es|ed|ing)|delv(?:e|es|ing)|empower\w*"
     r"|supercharg\w*|world-class|best-in-class|next-generation|tapestry|testament to"
     r"|it'?s worth noting|in today'?s|rest assured|robust(?:ly|ness)?|comprehensive(?:ly)?)\b",
     "marketing or generated-prose word")]
SLOP_FIX = "say what it does in plain words, or cut the word"
_RULES = [(re.compile(rx, re.IGNORECASE), name) for rx, name in SLOP]
_FENCE = re.compile(r"^\s*(```|~~~)")
_CODE_SPAN = re.compile(r"`[^`\n]*`")


def line_hits(line: str) -> List[Tuple[str, str]]:
    """(matched text, rule name) for each slop word on one line."""
    return [(m.group(0), name) for rx, name in _RULES for m in rx.finditer(line)]


def prose_hits(text: str) -> List[Tuple[int, str, str]]:
    """(line number, matched text, rule name) over Markdown-like text, skipping fenced blocks, code spans and quoted lines."""
    out = []
    fenced = False
    for number, line in enumerate(text.splitlines(), 1):
        if _FENCE.match(line):
            fenced = not fenced
            continue
        if fenced or line.lstrip().startswith(">"):
            continue
        for word, name in line_hits(_CODE_SPAN.sub("", line)):
            out.append((number, word, name))
    return out
