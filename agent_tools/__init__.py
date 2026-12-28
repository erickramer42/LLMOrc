"""Short-answer tools for hosted agents: digests of logs, diffs, CI and pull requests in place of the raw text."""

import os
import tempfile

VERSION = "0.37.0"
MACHINE_TMP = "AGENT_TOOLS_MACHINE_TMP"


def keep_machine_tmp(environ=os.environ) -> None:
    """A run started inside a test turn that has a temp folder of its own (`test_places`) keeps the machine's temp
    folder, named in AGENT_TOOLS_MACHINE_TMP, for every `{tmp}` it resolves, the lock state folder first; its own
    children still get the turn's folder."""
    if os.path.isdir(environ.get(MACHINE_TMP, "")):
        tempfile.tempdir = environ[MACHINE_TMP]


keep_machine_tmp()
