"""The last module discovery loads: a test run leaves the checkout's stop_writes.log as it found it."""

import sys
import tempfile
import unittest
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO_ROOT / "tests"))

import clean_env  # noqa: E402

FIX = ("a test refused a write through the real stop_writes.check and logged it into mcp_records; "
       "patch tasks.stop_writes._append or pass a temp records directory")


class StopLogTests(unittest.TestCase):

    def test_the_run_wrote_no_refusal_into_the_checkout(self):
        self.assertEqual(clean_env.stop_log_state(), clean_env.STOP_LOG_AT_START, FIX)

    def test_the_state_changes_when_a_line_is_appended(self):
        with tempfile.TemporaryDirectory() as tmp:
            log = Path(tmp) / "stop_writes.log"
            self.assertIsNone(clean_env.stop_log_state(log))
            log.write_text("site: why\n", encoding="utf-8")
            first = clean_env.stop_log_state(log)
            log.write_text("site: why\nsite: again\n", encoding="utf-8")
            self.assertNotEqual(clean_env.stop_log_state(log), first)


if __name__ == "__main__":
    unittest.main()
