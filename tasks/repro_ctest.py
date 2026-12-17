"""One named case's result read from a ctest log's own lines, never from the run's exit code (ADR-0105)."""

import re
from typing import Optional

PASSED, FAILED, ABSENT = "passed", "failed", "absent"
CASE_LINE = re.compile(r"Test\s+#\d+:\s+(\S+)\s+\.+\s*\**([^\n]*?)\s+[\d.]+ sec")
FAILED_LIST = re.compile(r"^\s*\d+\s+-\s+(\S+)\s+\(", re.MULTILINE)


def case_result(log: str, case: str) -> str:
    """passed or failed from the case's own `Test #n: case ... Passed|***Failed` line, failed also when
    the case heads an entry of ctest's final list of failures; absent when neither names it (a sibling's
    failure then says nothing about it)."""
    own: Optional[str] = None
    for name, word in CASE_LINE.findall(log):
        if name == case:
            own = PASSED if word.strip() == "Passed" else FAILED
    if own is None and case in FAILED_LIST.findall(log):
        own = FAILED
    return own or ABSENT
