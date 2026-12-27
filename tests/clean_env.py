"""Removes the LLMORCH_ and LLMORC_ variables from the environment so config reads its defaults."""

import os
import sys
import tempfile
from pathlib import Path

if sys.platform == "darwin":
    tempfile.tempdir = os.path.realpath(tempfile.gettempdir())

for _name in [n for n in os.environ if n.startswith(("LLMORCH_", "LLMORC_"))]:
    del os.environ[_name]

STOP_LOG = Path(__file__).resolve().parent.parent / "mcp_records" / "stop_writes.log"


def stop_log_state(path=STOP_LOG):
    try:
        info = path.stat()
    except OSError:
        return None
    return (info.st_size, info.st_mtime_ns)


STOP_LOG_AT_START = stop_log_state()
