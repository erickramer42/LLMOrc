"""Where a quote sits in a file and when two findings' quotes overlap; pure, no board or git."""

from typing import Callable, Optional, Set


def quote_lines(text: Optional[str], quote: str) -> Set[int]:
    """The lines of the file the quote spans, by its first and last
    non-blank lines with whitespace collapsed; empty when not found."""
    want = [" ".join(q.split()) for q in quote.splitlines() if q.strip()]
    if not text or not want:
        return set()
    have = [" ".join(line.split()) for line in text.splitlines()]
    for n in range(len(have)):
        if have[n] == want[0]:
            end, k = n, 1
            for m in range(n + 1, len(have)):
                if k == len(want):
                    break
                if have[m] == want[k]:
                    end, k = m, k + 1
                elif have[m]:
                    break
            if k == len(want):
                return set(range(n + 1, end + 2))
    return set()


def _squashed(quote: str) -> str:
    return " ".join(quote.split())


def same(a: dict, b: dict, show: Callable[[str], Optional[str]]) -> bool:
    """Two findings in one file whose quotes overlap: their lines at the
    head, or, where either cannot be located, the text of one holding the
    other's, whitespace collapsed."""
    if a["file"] != b["file"]:
        return False
    text = show(a["file"])
    spans = quote_lines(text, a["quote"]), quote_lines(text, b["quote"])
    if spans[0] and spans[1]:
        return bool(spans[0] & spans[1])
    one, two = _squashed(a["quote"]), _squashed(b["quote"])
    return bool(one and two) and (one in two or two in one)
