"""The Design intent line of a pull request body, and the question a read is posted with."""

import re
from typing import Optional

from llmorch import decisions
from tasks import kinds

INTENT = re.compile(r"^[ \t>*_-]*design intent[*_]*[ \t]*:[*_]*[ \t]*(\S.*?)[ \t]*$",
                    re.IGNORECASE | re.MULTILINE)
MAX_INTENT = 500


def design_intent(body: Optional[str]) -> Optional[str]:
    """The first Design intent line's text, cut to MAX_INTENT, each line boundary str.splitlines
    knows in it (a Unicode line separator, a lone carriage return) a space; None when the body has none."""
    found = INTENT.search(body or "")
    return " ".join(found[1][:MAX_INTENT].splitlines()).strip() if found else None


def question(template: str, number: int, intent: Optional[str], rules: str = "") -> str:
    """The read's question for the pull request; with an intent, the author's line fenced as data
    between lines marked with a hash of it (kinds.fence), so no text in it can close the fence;
    with decisions, the project's decided rules fenced as data."""
    text = template.format(n=number)
    if intent:
        text = f"{text}\nDesign intent, the pull request author's text:\n{kinds.fence(intent)}"
    return text + rules


def decided(proj, record: dict) -> str:
    """The project's decisions section for a read's question; the record keeps what was read, or
    the error that names an unreadable source."""
    got = decisions.load(proj.decisions)
    if got.report:
        record["decisions"] = got.report
    return got.text
