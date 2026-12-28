"""The MCP server's checkpoint versions keep the pack's computed facts off unless LLMORCH_PACK_FACTS is 1 (ADR-0069)."""

import test_00_clean_env  # noqa: F401  # isort: skip
import json
import os
import subprocess
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
CODE = "import json; from mcp_server import jobs; v = jobs.versions(); print(json.dumps([v['pack'], v['prompt']]))"


class CheckpointVersionsTests(unittest.TestCase):

    def test_the_versions_take_the_facts_only_on_request(self):
        on = ["f6-diff-facts", "v11.4-marked-intent+diff-facts2"]
        off = ["f3-diff-authoritative", "v11.4-marked-intent"]
        for flag, expected in ((None, off), ("", off), ("1", on), ("0", off)):
            with self.subTest(flag):
                env = {k: v for k, v in os.environ.items() if not k.startswith(("LLMORCH_", "LLMORC_"))}
                if flag is not None:
                    env["LLMORCH_PACK_FACTS"] = flag
                out = subprocess.run([sys.executable, "-c", CODE], cwd=ROOT, env=env, capture_output=True, text=True,
                                     check=True)
                self.assertEqual(json.loads(out.stdout), expected)


if __name__ == "__main__":
    unittest.main()
