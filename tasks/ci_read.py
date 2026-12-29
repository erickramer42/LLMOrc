"""The failed jobs and first failed step of the CI line's jobs read of a head, kept in memory for the fix round the same event may start, so that round names its step with no read of its own (ADR-0134)."""

from collections import OrderedDict
from typing import Dict, List, Optional

KEPT = 64
_reads: "OrderedDict[str, Dict[str, Optional[str]]]" = OrderedDict()


def keep(sha: str, jobs: Optional[List[dict]]) -> None:
    """The failed jobs of a read, each with its first failed step (None when it lists none), added to those kept for the head
    (one head can have several workflow runs, each read on its own); an unread or empty one keeps nothing."""
    found = {j["name"]: next((s.get("name") for s in j.get("steps") or [] if s.get("conclusion") == "failure"), None)
             for j in jobs or [] if j.get("conclusion") == "failure" and j.get("name")}
    if not found:
        return
    _reads[sha] = {**_reads.pop(sha, {}), **found}
    while len(_reads) > KEPT:
        _reads.popitem(last=False)


def steps(sha: Optional[str]) -> Dict[str, Optional[str]]:
    """Job name to first failed step of the head's kept read; empty when none was read in this process."""
    return dict(_reads.get(sha or "", {}))
