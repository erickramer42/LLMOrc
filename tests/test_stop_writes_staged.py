"""Tests of scripts/stop_writes_staged.py: which staged files trigger the scan, and the message on a hit."""
import clean_env  # noqa: F401  # isort: skip
import importlib.util
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
_SPEC = importlib.util.spec_from_file_location("stop_writes_staged", ROOT / "scripts" / "stop_writes_staged.py")
gate = importlib.util.module_from_spec(_SPEC)
_SPEC.loader.exec_module(gate)


class StopWritesStagedTests(unittest.TestCase):
    def test_only_python_files_that_can_write_trigger_the_scan(self):
        out = "tasks/a.py\nagent_tools/b.py\nscripts/c.py\nmcp_server/d.py\nland.py\ntests/test_stop_writes.py\n"
        self.assertEqual(len(gate.relevant(out)), 6)
        out = "tests/test_x.py\ndocs/a.py\ntasks/a.md\nscripts/run.sh\ntasks/data.json\n"
        self.assertEqual(gate.relevant(out), [])

    def test_a_hit_names_the_unguarded_call_and_the_fix(self):
        rc, msg = gate.check(["tasks/a.py"], lambda: ["tasks/a.py:wipe makes a branch delete"])
        self.assertEqual(rc, 1)
        self.assertIn("tasks/a.py:wipe makes a branch delete", msg)
        self.assertIn("call stop_writes.check", msg)

    def test_clean_trees_pass_and_no_files_skip_the_scan(self):
        self.assertEqual(gate.check(["tasks/a.py"], lambda: []), (0, ""))
        self.assertEqual(gate.check([], lambda: self.fail("scanned")), (0, ""))


if __name__ == "__main__":
    unittest.main()
