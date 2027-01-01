"""Removes the LLMORCH_ and LLMORC_ variables from the environment so config reads its defaults, puts the repository's root on the import path (a run from tests/ has only that folder), then allows every model route (route_default) and removes the client adapter's address variables and points its user and managed settings files at a folder that is not there, so a run of one test module has all three and no machine's own client settings reach a test."""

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

REPO_ROOT = str(Path(__file__).resolve().parent.parent)
if REPO_ROOT not in sys.path:
    sys.path.insert(0, REPO_ROOT)

import route_default  # noqa: E402, F401
from tasks import client_adapter  # noqa: E402

for _name in (*client_adapter.PrintMode.address_env, *client_adapter.PrintMode.provider_env, client_adapter.PrintMode.config_dir_env):
    os.environ.pop(_name, None)

NO_CLIENT_SETTINGS = Path(tempfile.gettempdir()) / f"llmorch-tests-no-client-settings-{os.getpid()}"
client_adapter.PrintMode.home = staticmethod(lambda: NO_CLIENT_SETTINGS)
client_adapter.PrintMode.managed_dirs = (NO_CLIENT_SETTINGS / "managed",)
