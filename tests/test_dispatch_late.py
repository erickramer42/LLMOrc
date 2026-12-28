"""An answer or a fix note for a job that still runs is kept with it and told in its next round's brief once."""

import clean_env  # noqa: F401  # isort: skip
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from tasks import dispatch, dispatch_job, dispatch_retry, dispatch_run, dispatch_state  # noqa: E402
from tasks.dispatch_job import JobError  # noqa: E402
from tests.dispatch_fakes import FakeHub, make_config, raw_pull  # noqa: E402


class Late(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.cfg = make_config(self.root)
        self.popen = mock.Mock(return_value=mock.Mock(pid=4242))
        self.tree = self.root / "trees" / "dispatch-x-1"
        self.tree.mkdir(parents=True)
        self.rec = dispatch_state.new_record("x", "task", "do x", "opus", "medium", False, "core", 1)
        self.rec.update(state="running", worktree=str(self.tree), lane="dispatch1", pr=7)
        dispatch_state.write(self.cfg.state_dir, self.rec)

    def stored(self):
        return dispatch_state.latest(dispatch_state.read_all(self.cfg.state_dir), "x")

    def test_an_answer_to_a_running_job_is_stored_with_it_and_starts_no_round(self):
        said = dispatch_retry.answer(self.cfg, "x", " the lock is fixed ", [self.rec], self.popen)
        self.assertIn("waits for its next round", said)
        self.assertEqual(self.stored()["late_notes"], ["the lock is fixed"])
        self.assertEqual((self.stored()["state"], self.stored()["round"]), ("running", 1))
        self.popen.assert_not_called()
        with self.assertRaises(JobError):
            dispatch_retry.answer(self.cfg, "x", "  ", [self.rec], self.popen)

    def test_a_second_note_adds_to_the_first_and_a_runner_close_keeps_both(self):
        dispatch_retry.answer(self.cfg, "x", "one", [self.rec], self.popen)
        dispatch_retry.answer(self.cfg, "x", "two", [self.rec], self.popen)
        closing = dict(self.rec, state="draft")
        closing.pop("late_notes", None)
        dispatch_state.keep_marks(self.cfg.state_dir, closing)
        self.assertEqual(closing["late_notes"], ["one", "two"])

    def test_the_next_round_s_brief_carries_the_notes_once(self):
        dispatch_retry.answer(self.cfg, "x", "use the lock", [self.rec], self.popen)
        ended = dict(self.stored(), state="draft")
        second = dispatch_state.carry(dispatch_state.new_record("x", "task", "do x", "opus", "medium", False, "core", 2), ended)
        self.assertIn("- use the lock", dispatch_state.told_brief(second))
        third = dispatch_state.carry(dispatch_state.new_record("x", "task", "do x", "opus", "medium", False, "core", 3), second)
        self.assertEqual(dispatch_state.told_brief(third), "")
        self.assertEqual(dispatch_state.told_brief(self.rec), "")

    def test_a_task_round_s_brief_text_holds_the_note(self):
        dispatch_retry.answer(self.cfg, "x", "use the lock", [self.rec], self.popen)
        second = dispatch_state.carry(dispatch_state.new_record("x", "task", "do x", "opus", "medium", False, "core", 2),
                                      dict(self.stored(), state="draft"))
        read = lambda proj, lane, task_file=None, pr=None: Path(task_file).read_text(encoding="utf-8")  # noqa: E731
        with mock.patch("tasks.dispatch_job.brief.build", read):
            text = dispatch_job.footer(mock.Mock(), self.cfg, second, "dispatch1", self.root)
        self.assertEqual(text.count("- use the lock"), 1)

    def test_status_shows_the_pending_note(self):
        dispatch_retry.answer(self.cfg, "x", "use the lock", [self.rec], self.popen)
        lines = []
        dispatch.status(self.cfg, lines.append)
        self.assertIn("1 note pending for its next round", lines[0])

    def test_fix_note_on_a_running_job_is_stored_and_a_dry_run_stores_nothing(self):
        hub = FakeHub(raw_pull(branch="dispatch/x"))
        records = [self.rec]
        said = []
        with mock.patch("tasks.dispatch._pull_job", return_value=self.rec):
            dispatch.handle_pull(self.cfg, 7, said.append, hub=hub, extra={"only": [], "note": "late fact"}, asked=True, dry=True)
            self.assertNotIn("late_notes", self.stored())
            dispatch.handle_pull(self.cfg, 7, said.append, hub=hub, extra={"only": [], "note": "late fact"}, asked=True)
        self.assertEqual(self.stored()["late_notes"], ["late fact"])
        self.assertIn("still running", said[-1])
        self.assertTrue(records)

    def late_note(self, *found):
        said = []
        with mock.patch("tasks.dispatch._pull_job", side_effect=list(found)), \
                mock.patch("tasks.dispatch_end.others", return_value=[]), \
                mock.patch("tasks.dispatch_end.handle", return_value={}), \
                mock.patch("tasks.dispatch_run.start_fix", return_value="fix job 2 for #7 started") as start:
            code = dispatch.handle_pull(self.cfg, 7, said.append, hub=FakeHub(raw_pull(branch="dispatch/x")),
                                        notify=lambda key, text: text, extra={"only": [], "note": "late fact"}, asked=True)
        return code, said, start

    def test_a_note_that_comes_as_the_job_ends_starts_the_round_with_it(self):
        ended = dict(self.rec, state="draft", head="a" * 40)
        dispatch_state.write(self.cfg.state_dir, ended)
        code, said, start = self.late_note(dict(self.rec), ended)
        self.assertEqual((code, said[-1]), (0, "fix job 2 for #7 started"))
        start.assert_called_once()
        self.assertEqual(start.call_args.args[7]["note"], "late fact")
        self.assertNotIn("late_notes", self.stored())

    def test_a_note_that_cannot_be_kept_says_so_and_fails(self):
        dispatch_state.write(self.cfg.state_dir, dict(self.rec, state="draft"))
        code, said, start = self.late_note(dict(self.rec), dict(self.rec))
        self.assertEqual(code, 1)
        self.assertIn("the note was not kept", said[-1])
        start.assert_not_called()

    def _ended(self, state, **fields):
        dispatch_retry.answer(self.cfg, "x", "use the lock", [self.rec], self.popen)
        return dict(self.stored(), state=state, **fields)

    def test_a_note_left_on_a_job_that_ends_merge_ready_starts_a_round_with_it(self):
        ended = self._ended("merge-ready")
        notify = mock.Mock()
        with mock.patch("tasks.dispatch_run.start_fix", return_value="fix job 1 for #7 started: held") as start:
            said = dispatch_run.late_round(self.cfg, FakeHub(raw_pull(branch="dispatch/x")), ended, notify, self.popen)
        start.assert_called_once()
        self.assertEqual(start.call_args.args[5], notify)
        self.assertEqual(start.call_args.args[7], {"only": [], "note": ""})
        self.assertTrue(said.startswith("fix job"))
        notify.assert_not_called()
        second = dispatch_state.carry(dispatch_state.new_record("x", "fix", "do x", "opus", "medium", False, "core", 2), ended)
        self.assertIn("- use the lock", dispatch_state.told_brief(second))

    def test_a_refused_round_tells_report_to_and_keeps_the_note(self):
        ended = self._ended("armed")
        notify = mock.Mock()
        with mock.patch("tasks.dispatch_run.start_fix", return_value="no fix job for #7: round cap reached"):
            dispatch_run.late_round(self.cfg, FakeHub(raw_pull(branch="dispatch/x")), ended, notify, self.popen)
        notify.assert_called_once()
        self.assertEqual(ended["late_notes"], ["use the lock"])

    def test_a_safety_job_s_note_goes_to_report_to_and_starts_no_round(self):
        ended = self._ended("draft", safety=True)
        notify = mock.Mock()
        with mock.patch("tasks.dispatch_run.start_fix") as start:
            dispatch_run.late_round(self.cfg, FakeHub(raw_pull(branch="dispatch/x")), ended, notify, self.popen)
        start.assert_not_called()
        self.assertIn("use the lock", notify.call_args.args[1])

    def test_a_note_left_on_a_job_that_ends_blocked_is_in_the_resume_brief(self):
        ended = self._ended("blocked", pr=None)
        with mock.patch("tasks.dispatch_run.start_fix") as start:
            self.assertEqual(dispatch_run.late_round(self.cfg, FakeHub(raw_pull(branch="dispatch/x")), ended, mock.Mock(), self.popen), "")
        start.assert_not_called()
        second = dispatch_state.carry(dispatch_state.new_record("x", "task", "do x", "opus", "medium", False, "core", 2), ended)
        second["retry"] = "reuse"
        read = lambda proj, lane, task_file=None, pr=None: Path(task_file).read_text(encoding="utf-8")  # noqa: E731
        with mock.patch("tasks.dispatch_job.brief.build", read):
            text = dispatch_job.footer(mock.Mock(), self.cfg, second, "dispatch1", self.root)
        self.assertEqual(text.count("- use the lock"), 1)


if __name__ == "__main__":
    unittest.main()
