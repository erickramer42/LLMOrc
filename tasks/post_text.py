"""The review rules pr-watch runs over a text before it posts; a hit posts nothing and is held for a person."""

import json
from datetime import datetime, timezone
from pathlib import Path
from typing import List

from agent_tools import prose_tells
from agent_tools.prose_tells import Finding

FILE = "text_holds.json"


class TextHeld(Exception):
    """Text a rule hits: nothing was posted. Not a TaskError, so no step that names a TaskError and moves on drops it
    before pr-watch records the hold."""

    def __init__(self, what: str, text: str, findings: List[Finding]):
        self.what, self.text, self.findings = what, text, list(findings)
        first = self.findings[0]
        super().__init__(f"{what} held for a person, nothing posted: {len(self.findings)} text findings, "
                         f"line {first.line} {first.rule}")


def check(what: str, text: str) -> None:
    """Raises TextHeld when the review rules hit the text; returns when it is clean."""
    found = prose_tells.check_review(text)
    if found:
        raise TextHeld(what, text, found)


def path(records: Path) -> Path:
    return records / FILE


def record(records: Path, project: str, number: int, head: str, held: TextHeld) -> None:
    """Keeps the held text, with each finding and its fix, under the project and pull request: the newest hold only."""
    target = path(records)
    data = json.loads(target.read_text(encoding="utf-8")) if target.is_file() else {}
    data.setdefault(project, {})[str(number)] = {
        "head": head, "what": held.what, "held_utc": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "findings": [{"line": f.line, "rule": f.rule, "text": f.text, "fix": f.fix} for f in held.findings],
        "text": held.text}
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(json.dumps(data, indent=2, ensure_ascii=False), encoding="utf-8")


def reason(held: TextHeld) -> str:
    """The pr-watch hold's reason for a held text."""
    return f"text check: {held}; the text is in {FILE}"
