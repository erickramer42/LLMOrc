"""The first module discovery loads: scrubs the environment before any test imports config."""

import os
import subprocess
import sys
import unittest
from pathlib import Path

import clean_env  # noqa: F401

REPO_ROOT = Path(__file__).resolve().parent.parent

PROBE = "\n".join([
    "import os, sys, unittest",
    "unittest.defaultTestLoader.discover(sys.argv[1])",
    "import config",
    "print(sorted(n for n in os.environ if n.startswith(('LLMORCH_', 'LLMORC_')) and n != 'LLMORCH_GPU_GUARD'))",
    "print(config.HOSTED_CHECK, config.SHADOW_CHECKERS, config.OLLAMA_BASE_URL)"])


class CleanEnvironmentTests(unittest.TestCase):

    def test_discovery_loads_config_from_a_clean_environment(self):
        leak = {"LLMORCH_HOSTED_CHECK_COMMAND": '["check", "{system_file}"]',
                "LLMORCH_SHADOW_CHECKERS": "local", "LLMORCH_OLLAMA_URL": "http://leak.invalid/api",
                "LLMORC_MAIN_PULL": "1"}
        for start in ("tests", "tests_mcp"):
            with self.subTest(start=start):
                done = subprocess.run([sys.executable, "-c", PROBE, start], cwd=REPO_ROOT,
                                      capture_output=True, text=True, check=True,
                                      env={**os.environ, **leak})
                self.assertEqual(done.stdout.splitlines(), [
                    "[]", "False () http://localhost:11434/api/chat"],
                    "a test module imports config before tests/clean_env.py runs; "
                    "import clean_env first in the module discovery loads first")


if __name__ == "__main__":
    unittest.main()
