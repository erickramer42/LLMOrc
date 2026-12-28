"""A review's claim, and a model's reason after it, posts as prose when rl5 would post it (balanced code spans aside), else in a code fence, and a path in a span, so none goes live (review rules r20 and r24, design 117-A)."""

import json
import re
import sys
from pathlib import Path
from typing import Iterator, List, Optional, Tuple

from tasks.pr_release import AUTOLINK, MARKUP4, POSTABLE

INDENT = "  "


def _longest(text: str) -> int:
    return max((len(r) for r in re.findall(r"`+", text)), default=0)


def outside_spans(claim: str) -> Optional[str]:
    """The claim with each code span replaced by a space, or None when a span is not well formed: a backtick
    run that no later run of the same length closes, or a newline inside a span. Text inside a span is
    inert on GitHub, so it may hold any other character."""
    runs = list(re.finditer(r"`+", claim))
    out, at, i = [], 0, 0
    while i < len(runs):
        opener = runs[i]
        closer = next((j for j in range(i + 1, len(runs)) if len(runs[j].group()) == len(opener.group())), None)
        if closer is None or "\n" in claim[opener.end():runs[closer].start()]:
            return None
        out += [claim[at:opener.start()], " "]
        at, i = runs[closer].end(), closer + 1
    return "".join(out) + claim[at:]


def passes(claim: str) -> bool:
    """Whether the claim posts as prose: blank, or one line whose text outside its balanced code spans is
    POSTABLE characters with no AUTOLINK or MARKUP4 shape (links, images, mentions, issue numbers, entities,
    tags), the rl5 test of a reason, each span opened and closed by equal backtick runs with no newline
    inside. Any other claim could let an image, a link, a mention or a line-leading comment go live. Nothing
    here holds a review."""
    if not claim.strip():
        return True
    outside = outside_spans(claim)
    if outside is None:
        return False
    text = outside.strip()
    return (not text or bool(POSTABLE.fullmatch(text))) and not AUTOLINK.search(outside) and not MARKUP4.search(outside)


def span(text: str) -> str:
    """The text in a code span longer than any backtick run in it, padded with a space when it holds one."""
    fence = "`" * (_longest(text) + 1)
    return f"{fence} {text} {fence}" if "`" in text else f"{fence}{text}{fence}"


def block(text: str, indent: str = INDENT) -> str:
    """The text in a code fence of at least three backticks and longer than any run in it, each line indented."""
    fence = "`" * max(3, _longest(text) + 1)
    return "\n".join(indent + line for line in [fence, *text.splitlines(), fence])


def item(where: str, claim: str, tail: str = "", said: str = "", end: str = "") -> str:
    """A list item: the path in a span, then the claim as prose after it or, when it does not pass, in a block
    on the lines below; the tail follows the claim, on its own paragraph after a block. The tail is the
    board's words (a verdict, a label) and then said, the words a model wrote (a reason), and end (a closing
    parenthesis). Said takes the claim's rule (review rules r24): prose when it passes, else the board's words
    stay where they are and said posts in a block of its own below them, so a model's reason cannot go live
    either; a parenthesis with no board words in it before said is then left out with its end."""
    claim, said = str(claim), str(said)
    fenced = not passes(said)
    words = f"{tail}{said}{end}"
    if fenced:
        words = f"{tail.rstrip()}{end}" if tail.strip(" (") else ""
    if passes(claim):
        out = f"- {span(where)}: {claim}{words}"
    else:
        out = f"- {span(where)}:\n\n{block(claim)}"
        out = f"{out}\n\n{INDENT}{words.strip()}" if words.strip() else out
    return f"{out}\n\n{block(said)}" if fenced else out


def _claims(node, record: str, found: List[Tuple[str, str, str, str]]) -> None:
    if isinstance(node, dict):
        if all(isinstance(node.get(k), str) for k in ("file", "quote", "claim")):
            found.append((record, node["file"], node["quote"], node["claim"]))
        for value in node.values():
            _claims(value, record, found)
    elif isinstance(node, list):
        for value in node:
            _claims(value, record, found)


def replay(directory: Path) -> Tuple[int, int, List[str]]:
    """(claims, blocks, a sample of the claims that would post as blocks) over every finding row stored in
    the review records under the directory, each counted once per pull request; no model, no network."""
    seen, blocks, sample = set(), 0, []
    for path in sorted(Path(directory).glob("*_pr*_*.json")):
        try:
            record = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        found: List[Tuple[str, str, str, str]] = []
        _claims(record, f"{record.get('repo')}#{record.get('pr')}" if isinstance(record, dict) else path.name, found)
        for key in found:
            if key in seen:
                continue
            seen.add(key)
            if not passes(key[3]):
                blocks += 1
                sample.append(key[3])
    return len(seen), blocks, sample


def _rows(directory: Path) -> Iterator[str]:
    claims, blocks, sample = replay(directory)
    share = f"{100 * blocks / claims:.1f}%" if claims else "n/a"
    yield f"{claims} claims, {blocks} would post as a block ({share})"
    for text in sample[:5]:
        yield f"  e.g. {text[:100]!r}"


def main(argv: Optional[List[str]] = None) -> int:
    """`python -m tasks.post_fence DIR`: the model-free replay over the stored review records under DIR, printing
    how many of their claims would post as a block."""
    args = sys.argv[1:] if argv is None else argv
    if len(args) != 1:
        print("usage: python -m tasks.post_fence DIR")
        return 2
    print("\n".join(_rows(Path(args[0]))))
    return 0


if __name__ == "__main__":
    sys.exit(main())
