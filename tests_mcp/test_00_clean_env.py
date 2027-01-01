"""The first module discovery loads in tests_mcp, which `discover -s tests_mcp` runs with no package: scrubs the environment and allows every model route (tests/route_default.py)."""

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "tests"))

import clean_env  # noqa: E402, F401
import route_default  # noqa: E402, F401
