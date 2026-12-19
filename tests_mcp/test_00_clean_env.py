"""The first module discovery loads in tests_mcp: scrubs the environment before config is imported."""

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "tests"))

import clean_env  # noqa: E402, F401
