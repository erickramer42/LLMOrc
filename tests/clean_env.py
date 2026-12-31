"""Removes the LLMORCH_ and LLMORC_ variables from the environment so config reads its defaults, then allows every model route (route_default), so a run of one test module has both."""

import os
import sys
import tempfile
from pathlib import Path

if sys.platform == "darwin":
    tempfile.tempdir = os.path.realpath(tempfile.gettempdir())

for _name in [n for n in os.environ if n.startswith(("LLMORCH_", "LLMORC_"))]:
    del os.environ[_name]

GIT_WITHOUT_BACKGROUND_WORK = {"GIT_CONFIG_COUNT": "2", "GIT_CONFIG_KEY_0": "gc.auto", "GIT_CONFIG_VALUE_0": "0",
                               "GIT_CONFIG_KEY_1": "maintenance.auto", "GIT_CONFIG_VALUE_1": "false"}

STOP_LOG = Path(__file__).resolve().parent.parent / "mcp_records" / "stop_writes.log"


def stop_log_state(path=STOP_LOG):
    try:
        info = path.stat()
    except OSError:
        return None
    return (info.st_size, info.st_mtime_ns)


STOP_LOG_AT_START = stop_log_state()

import route_default  # noqa: E402, F401
