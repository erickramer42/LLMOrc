"""dispatch.pause_fill stops the automatic fills while a person fills by hand, and max_open counts a blocked job's open pull request."""

import clean_env  # noqa: F401  # isort: skip
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from tasks import dispatch, dispatch_config, dispatch_event, dispatch_queue, dispatch_state  # noqa: E402
from tasks.dispatch_config import DispatchError  # noqa: E402
from tests.dispatch_fakes import completed, make_config  # noqa: E402


def job(item, pr, state, rnd=0):
    rec = dispatch_state.new_record(item, "task" if rnd == 0 else "fix", f"do {item}", "opus", "medium", False, None, rnd)
    rec.update(state=state, pr=pr)
    return rec


class Pause(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.cfg = make_config(Path(self.tmp.name), max_jobs=2, pause_fill=True)
        for text in (mock.patch("tasks.dispatch.lines_of", return_value=["- one [ready: sonnet high]"]),
                     mock.patch("tasks.stop_writes.reason", return_value=None)):
            text.start()
            self.addCleanup(text.stop)
        self.popen = mock.Mock(side_effect=[SimpleNamespace(pid=101), SimpleNamespace(pid=102)])
        self.said = []

    def fill(self, **kw):
        return dispatch.fill(self.cfg, self.said.append, popen=self.popen, run=lambda *a, **k: completed(), free=lambda: 64.0, **kw)

    def test_the_scheduled_fill_starts_nothing_while_paused_and_a_hand_fill_starts_the_item(self):
        self.assertEqual(self.fill(scheduled=True), 0)
        self.popen.assert_not_called()
        self.assertEqual(self.fill(), 1)
        self.assertEqual(self.popen.call_count, 1)

    def test_the_webhook_starts_no_fill_while_paused(self):
        popen = mock.Mock(return_value=mock.Mock(pid=4242))
        for paused, spawned in ((True, 0), (False, 1)):
            with self.subTest(paused=paused), \
                    mock.patch.object(dispatch_event, "load", return_value=self.cfg._replace(pause_fill=paused)):
                popen.reset_mock()
                self.assertEqual(bool(dispatch_event.start_fill(mock.Mock(), "demo", popen)), bool(spawned))
                self.assertEqual(popen.call_count, spawned)

    def test_a_job_exit_fills_only_when_not_paused(self):
        for paused, fills in ((True, 0), (False, 1)):
            cfg = self.cfg._replace(pause_fill=paused)
            with self.subTest(paused=paused), \
                    mock.patch("tasks.dispatch.dispatch_state.read_all", return_value=[job("one", None, "running")]), \
                    mock.patch("tasks.dispatch.load_project"), mock.patch("tasks.dispatch.Hub"), \
                    mock.patch("tasks.dispatch.notifier"), \
                    mock.patch("tasks.dispatch.fill") as filled, \
                    mock.patch("tasks.dispatch.dispatch_run.run_job", side_effect=lambda *a, fill, **k: fill()):
                dispatch._runner(cfg, "one")
                self.assertEqual(filled.call_count, fills)

    def test_status_says_the_fills_are_paused_and_the_key_takes_a_boolean(self):
        lines = []
        dispatch.status(self.cfg, lines.append)
        self.assertIn("fills paused: dispatch.pause_fill is on, so the webhook, a job's exit and the scheduled task start no fill and an "
                      "event's job recovery starts no retry round, `dispatch fill` and `dispatch fix` by hand still do", lines)
        proj = mock.Mock(github="o/p", coordination=None)
        proj.name = "p"
        ok = {"client": "c", "settings_flag": "--s", "worktree_root": "w"}
        with self.assertRaises(DispatchError) as ctx:
            dispatch_config.parse({**ok, "pause_fill": "yes"}, proj, Path("."), Path("rec"))
        self.assertIn("dispatch.pause_fill takes true", str(ctx.exception))
        self.assertTrue(dispatch_config.parse({**ok, "pause_fill": True}, proj, Path("."), Path("rec")).pause_fill)


class OpenCount(unittest.TestCase):
    def blocker(self, records, max_open=2):
        item = dispatch_queue.Item("next", "do next", "sonnet", "low", False, None, 1)
        entries, _ = dispatch_queue.plan([item], records, 9, max_open)
        return entries[0].blocker

    def test_max_open_counts_the_open_pull_request_of_a_blocked_job_and_not_a_blocked_job_without_one(self):
        self.assertIn("2 job pull requests", self.blocker([job("a", 11, "blocked"), job("b", 12, "question")]))
        self.assertIsNone(self.blocker([job("a", None, "blocked"), job("b", 12, "draft")]))
        self.assertIsNone(self.blocker([job("a", 11, "merged"), job("b", 12, "blocked")]))


if __name__ == "__main__":
    unittest.main()
