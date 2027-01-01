"""One call of a code host's command-line tool: its timeout and the back-off after one or a rate limit."""

import re
import subprocess
import time
from typing import List, Optional

from tasks.board import TaskError

GH_TIMEOUT_S = 120.0
GH_BACKOFF_S = 300.0
RATE_LIMITED = re.compile(r"rate limit|HTTP 429\b", re.IGNORECASE)


def call(tool: str, service: str, client, what: str, args: List[str], data: Optional[bytes], env: Optional[dict]):
    """The tool's answer through client._run; client._down holds the back-off, and service names the host."""
    if client._down and time.monotonic() < client._down[1]:
        raise TaskError(f"{tool} api {what} not run: {client._down[0]}; a later pass asks again")
    try:
        out = client._run([tool, *args], input=data, capture_output=True, env=env,
                          check=False, timeout=GH_TIMEOUT_S)
    except subprocess.TimeoutExpired:
        client._down = (f"{tool} timed out after {GH_TIMEOUT_S:g} s", time.monotonic() + GH_BACKOFF_S)
        raise TaskError(f"{tool} api {what} timed out after {GH_TIMEOUT_S:g} s") from None
    except OSError as exc:
        raise TaskError(f"{tool} could not run: {exc}") from None
    err = getattr(out, "stderr", None) or b""
    if out.returncode != 0 and RATE_LIMITED.search(err.decode("utf-8", "replace")
                                                   if isinstance(err, bytes) else str(err)):
        client._down = (f"{service} refused a call for a rate limit", time.monotonic() + GH_BACKOFF_S)
    return out
