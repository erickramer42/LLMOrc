"""The scheduled fill takes the run-queue pass itself, so a project with no pr-watch task starts a queued local run that is due."""

import clean_env  # noqa: F401  # isort: skip
import json
import os
import sys
import tempfile
import unittest
from datetime import datetime, timezone
from pathlib import Path
from unittest import mock

REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from tasks import dispatch, dispatch_queue, dispatch_source, run_queue  # noqa: E402
from tasks.board import Board  # noqa: E402
from tests.dispatch_fakes import completed, make_config  # noqa: E402

NOW = datetime(2026, 12, 29, 12, 0, tzinfo=timezone.utc)
DUE = {"id": "m83", "rank": 1, "title": "Run m83", "tags": ["gpu"], "size": "S", "state": "open", "lane": None, "sha": None,
       "taken_utc": None, "done_utc": None, "run": {"cmd": "train m83", "not_before": "2026-12-29T00:00:00Z"}}


class Fill(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.dir = Path(tmp.name)
        (self.dir / "repo" / "state").mkdir(parents=True)
        (self.dir / "repo" / "state" / "roadmap.json").write_text(json.dumps({"version": 1, "items": [DUE]}), encoding="utf-8")
        (self.dir / "projects.json").write_text(json.dumps({"projects": {"p": {
            "root": "repo", "roadmap": {"file": "state/roadmap.json"}, "notify": {"inbox_file": str(self.dir / "inbox.json")}}}}),
            encoding="utf-8")
        env = mock.patch.dict(os.environ, {"LLMORCH_PROJECTS_FILE": str(self.dir / "projects.json")})
        env.start()
        self.addCleanup(env.stop)
        self.board, self.launched, self.live, self.said = Board(self.dir / "records" / "tasks"), [], set(), []

    def launch(self, argv, log, cwd, env):
        self.launched.append(argv)
        self.live.add(1000 + len(self.launched))
        return 1000 + len(self.launched)

    def step(self, project: str, board=None) -> list:
        return run_queue.step(board or self.board, project, now=NOW, alive=lambda pid: pid in self.live, launch=self.launch,
                              today="2026-12-29", denied=lambda pid: False, notify=lambda key, text: "")

    def fill(self, dry=False, scheduled=True, paused=False, slot=True, usage=None, queue_step=None) -> int:
        cfg = make_config(self.dir, project="p")
        quiet = dispatch_source.Queue(*dispatch_queue.parse([]))
        with mock.patch("tasks.stop_writes.reason", return_value=None), \
                mock.patch("tasks.dispatch.dispatch_hold.fill_paused", return_value=paused), \
                mock.patch("tasks.dispatch.slot_free", return_value=slot), \
                mock.patch("tasks.dispatch._usage_hold", return_value=usage), \
                mock.patch("tasks.dispatch.queue_of", return_value=quiet), \
                mock.patch("tasks.dispatch._settle_records"), mock.patch("tasks.dispatch.dispatch_runtime.prune"), \
                mock.patch("tasks.dispatch.dispatch_retry.take_lean"), mock.patch("tasks.dispatch.dispatch_run.tell_asked"), \
                mock.patch("tasks.dispatch.dispatch_retry.start_queued", return_value=False), \
                mock.patch("tasks.dispatch.dispatch_retry.retry_all"), mock.patch("tasks.dispatch.dispatch_reprepare.retry"), \
                mock.patch("tasks.dispatch.dispatch_reprepare.memory_retry"):
            more = {} if queue_step is False else {"queue_step": queue_step or (lambda project: self.step(project))}
            return dispatch.fill(cfg, self.said.append, dry, popen=mock.Mock(), run=lambda *a, **k: completed(), free=lambda: 64.0,
                                 scheduled=scheduled, **more)

    def test_a_due_run_starts_by_a_scheduled_fill_however_the_fill_is_held_and_by_no_other(self):
        for name, kw, starts in (
                ("free", {}, 1), ("paused", {"paused": True}, 1), ("no free slot", {"slot": False}, 1),
                ("held by usage", {"usage": ("usage cap reached", False)}, 1), ("dry run", {"dry": True}, 0),
                ("fill by hand", {"scheduled": False}, 0)):
            with self.subTest(name):
                self.launched.clear()
                self.live.clear()
                (self.dir / "repo" / "state" / "roadmap.json").write_text(json.dumps({"version": 1, "items": [DUE]}), encoding="utf-8")
                self.assertEqual((self.fill(**kw), len(self.launched)), (0, starts))
                self.assertEqual(sum("started m83" in line for line in self.said), starts)
                self.said.clear()
                for path in (self.dir / "records").rglob("m83.*"):
                    path.unlink()

    def test_an_error_in_the_step_is_one_line_and_the_fill_goes_on(self):
        def broken(project):
            raise RuntimeError("roadmap unreadable")
        with mock.patch("tasks.dispatch.dispatch_retry.start_queued", return_value=False):
            self.assertEqual(self.fill(queue_step=broken), 0)
        self.assertEqual([line for line in self.said if "run-queue" in line], ["run-queue p: roadmap unreadable"])

    def test_the_default_step_reads_the_project_by_name_and_says_nothing_for_a_project_with_no_runs(self):
        with mock.patch("tasks.dispatch.run_queue.step", return_value=[]) as step, mock.patch("tasks.dispatch.Board") as board:
            self.assertEqual(self.fill(queue_step=False), 0)
        step.assert_called_once_with(board.return_value, "p")

    def test_both_callers_passing_at_once_start_the_run_once(self):
        nested = []

        def launch_and_meet(argv, log, cwd, env):
            """Another caller's pass arrives while this one holds the lock and is about to start the run."""
            self.fill()
            nested.append(run_queue.step(self.board, "p", now=NOW, launch=self.launch, today="2026-12-29"))
            return self.launch(argv, log, cwd, env)
        first = run_queue.step(self.board, "p", now=NOW, alive=lambda pid: pid in self.live, launch=launch_and_meet,
                               today="2026-12-29", denied=lambda pid: False, notify=lambda key, text: "")
        self.assertEqual(len(self.launched), 1)
        self.assertIn("started m83", first[0])
        self.assertEqual(nested, [["run-queue p: another pass is running"]])
        self.assertEqual([line for line in self.said if "run-queue" in line], ["run-queue p: another pass is running"])
        self.assertEqual(self.fill(), 0)
        self.assertEqual(len(self.launched), 1)


if __name__ == "__main__":
    unittest.main()
