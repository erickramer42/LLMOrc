"""One named case's result read from a ctest log's own lines, never from the run's exit code (ADR-0105)."""

import re
from typing import Optional, Tuple

PASSED, FAILED, TIMEOUT, UNRUNNABLE, ABSENT = "passed", "failed", "timeout", "unrunnable", "absent"
CASE_LINE = re.compile(r"Test\s+#\d+:\s+(\S+)\s+\.+\s*\**([^\n]*?)\s+[\d.]+ sec")
LISTED = re.compile(r"^\s*\d+\s+-\s+(\S+)\s+\(([^)\n]*)\)", re.MULTILINE)
CRASHES = ("exception", "segfault", "subprocess aborted", "child aborted", "illegal", "numerical")


def word_result(word: str) -> str:
    """failed only for a failure or a crash, timeout for a timeout, passed for a pass; a case that did
    not run (not run, disabled, skipped) or a word not known is unrunnable."""
    low = word.strip().lower()
    if low == "passed":
        return PASSED
    if low.startswith("failed") or low.startswith(CRASHES):
        return FAILED
    return TIMEOUT if low.startswith("timeout") else UNRUNNABLE


def case_result(log: str, case: str) -> Tuple[str, str]:
    """(result, the word ctest printed for the case): from the case's own `Test #n: case ... word` line,
    else from the failure list's parenthetical; absent when neither names it (a sibling's failure then
    says nothing about it)."""
    word: Optional[str] = None
    for name, printed in CASE_LINE.findall(log):
        if name == case:
            word = printed
    if word is None:
        word = next((w for name, w in LISTED.findall(log) if name == case), None)
    return (ABSENT, "") if word is None else (word_result(word), word.strip())
