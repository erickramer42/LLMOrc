"""The text of a batch pull request the text check refuses: model names stripped from the body, the title taken from the batch's commits (ADR-0169)."""

import re
import subprocess
from pathlib import Path
from typing import Callable, List, Optional

from agent_tools import prose_tells

TITLE_CHARS = 100
NAMES = re.compile(r"\(?" + prose_tells.MODEL_NAMES[0][0] + r"(?:[ -]\d+(?:\.\d+)?)?\)?[,:;]?\s*", re.IGNORECASE)
_PAIRS = ((re.compile(r"\(\s*\)"), ""), (re.compile(r"[ \t]{2,}"), " "), (re.compile(r"[ \t]+([,.;:])"), r"\1"))


def _cut(text: str) -> str:
    """The line with each model name out of its prose; a code span is left as it is, since the rules read none."""
    out, at = [], 0
    for span in prose_tells.CODE_SPAN.finditer(text):
        out.append(NAMES.sub(" ", text[at:span.start()]))
        out.append(span.group(0))
        at = span.end()
    out.append(NAMES.sub(" ", text[at:]))
    line = "".join(out)
    for rx, sub in _PAIRS:
        line = rx.sub(sub, line)
    return line.strip() if not text.startswith((" ", "\t")) else line.rstrip()


def strip_models(text: str) -> str:
    """The text with the model and assistant names out of its prose lines, and the words around them closed up
    ("the Fable audit" reads "the audit"); a fenced block and a line with no name stay as they are."""
    opened: Optional[str] = None
    out: List[str] = []
    for raw in text.split("\n"):
        fence, opened = prose_tells.fence_step(raw, opened)
        inside = fence or opened is not None
        out.append(raw if inside or not NAMES.search(raw) else _cut(raw))
    return "\n".join(out)


def commit_title(repo: Path, trunk: str, head: Optional[str], run: Callable = subprocess.run) -> Optional[str]:
    """The oldest commit subject the batch's head has past origin/<trunk> that the message rules accept, cut to the title's
    width; None when git cannot read one."""
    if not head:
        return None
    out = run(["git", "-C", str(repo), "log", "--reverse", "--no-merges", "--format=%s", f"origin/{trunk}..{head}"],
              capture_output=True, text=True, encoding="utf-8", errors="replace", check=False)
    if out.returncode != 0:
        return None
    for subject in (out.stdout or "").splitlines():
        if subject.strip() and not prose_tells.check_message(subject.strip(), subject=False, git_comments=False):
            return subject.strip()[:TITLE_CHARS]
    return None
