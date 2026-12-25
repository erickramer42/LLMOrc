"""A scheduled fill with no item in a free slot still runs the retries, the restarts and the resumes, and starts nothing."""

import clean_env  # noqa: F401  # isort: skip
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from tasks import dispatch  # noqa: E402
from tests.dispatch_fakes import completed, make_config  # noqa: E402


class ScheduledFill(unittest.TestCase):
    def test_each_step_runs_unless_the_project_holds_fills_and_no_run_starts_an_item_without_a_slot(self):
        for name, paused, slot, scheduled, steps in (
                ("no slot", False, False, True, 1), ("a slot", False, True, True, 1), ("held", True, True, True, 0),
                ("by hand, no slot", False, False, False, 1)):
            with self.subTest(name), tempfile.TemporaryDirectory() as tmp:
                cfg = make_config(Path(tmp))
                popen = mock.Mock()
                with mock.patch("tasks.stop_writes.reason", return_value=None), \
                        mock.patch("tasks.dispatch.lines_of", return_value=[]), \
                        mock.patch("tasks.dispatch.dispatch_hold.fill_paused", return_value=paused), \
                        mock.patch("tasks.dispatch.slot_free", return_value=slot), \
                        mock.patch("tasks.dispatch._settle_records"), \
                        mock.patch("tasks.dispatch.dispatch_runtime.prune"), \
                        mock.patch("tasks.dispatch.dispatch_retry.take_lean"), \
                        mock.patch("tasks.dispatch.dispatch_run.tell_asked"), \
                        mock.patch("tasks.dispatch.dispatch_retry.start_queued", return_value=False) as queued, \
                        mock.patch("tasks.dispatch.dispatch_retry.retry_all") as retry_all, \
                        mock.patch("tasks.dispatch.dispatch_reprepare.retry") as reprepare, \
                        mock.patch("tasks.dispatch.dispatch_reprepare.memory_retry") as memory:
                    started = dispatch.fill(cfg, lambda text: None, popen=popen, run=lambda *a, **k: completed(),
                                            free=lambda: 64.0, scheduled=scheduled)
                self.assertEqual([m.call_count for m in (queued, retry_all, reprepare, memory)], [steps] * 4)
                self.assertEqual((started, popen.call_count), (0, 0))


if __name__ == "__main__":
    unittest.main()
