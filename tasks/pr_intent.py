"""The Design intent line of a pull request body, and the question a read is posted with."""

import re
from typing import Optional

INTENT = re.compile(r"^[ \t>*_-]*design intent[*_]*[ \t]*:[*_]*[ \t]*(\S.*?)[ \t]*$",
                    re.IGNORECASE | re.MULTILINE)
MAX_INTENT = 500
BEGIN, END = "BEGIN DATA", "END DATA"


def design_intent(body: Optional[str]) -> Optional[str]:
    """The first Design intent line's text, cut to MAX_INTENT; None when the body has none."""
    found = INTENT.search(body or "")
    return found[1][:MAX_INTENT].strip() if found else None


def question(template: str, number: int, intent: Optional[str]) -> str:
    """The read's question for the pull request; with an intent, the author's line fenced as data."""
    text = template.format(n=number)
    if not intent:
        return text
    return f"{text}\nDesign intent, the pull request author's text:\n{BEGIN}\n{intent}\n{END}"
