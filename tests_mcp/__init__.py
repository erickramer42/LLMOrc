"""Test package: scrubs the environment before any test module imports config."""

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "tests"))

import clean_env  # noqa: E402, F401
import route_default  # noqa: E402, F401
