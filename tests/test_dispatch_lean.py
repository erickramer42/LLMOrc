"""A job's question and its lean are kept in the record, status --json prints the records, and a non-safety job goes on its lean after lean_after_min."""

import clean_env  # noqa: F401  # isort: skip
import io
import json
import sys
import tempfile
import unittest
from contextlib import redirect_stderr
from datetime import datetime, timedelta
from pathlib import Path
from unittest import mock

REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from tasks import dispatch, dispatch_config, dispatch_job, dispatch_m68, dispatch_retry, dispatch_run, dispatch_state  # noqa: E402
from tests.dispatch_fakes import completed, make_config  # noqa: E402

ASKED = "Which first, the lock or the queue? lean the lock"


def asked_rec(minutes_ago, safety=False, item="x", **kw):
    rec = dispatch_state.new_record(item, "task", f"do {item}", "opus", "medium", safety, None, 1)
    when = (datetime.now().astimezone() - timedelta(minutes=minutes_ago)).isoformat(timespec="seconds")
    rec.update(state="question", lane="dispatch1", question=ASKED, note=ASKED, lean="the lock", asked=when, **kw)
    return rec


class Lean(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.cfg = make_config(self.root, lean_after_min=30)
        self.popen = mock.Mock(return_value=mock.Mock(pid=4242))
        self.tree = self.root / "trees" / "dispatch-x-1"
        self.tree.mkdir(parents=True)

    def test_the_lean_is_what_follows_the_last_lean_word_of_the_question(self):
        for line, want in (("X or Y? lean X", "X"), (ASKED, "the lock"), ("Which? lean a. Or? lean b.", "b"),
                           ("Lean the queue ", "the queue"), ("no preference stated", None), ("", None), (None, None)):
            with self.subTest(line=line):
                self.assertEqual(dispatch_job.lean_of(line), want)

    def test_the_record_of_a_question_keeps_its_text_and_its_lean_and_when_it_was_asked(self):
        got = dispatch_run._question(ASKED, "a" * 40, self.tree)
        self.assertEqual((got["question"], got["lean"]), (ASKED, "the lock"))
        self.assertTrue(datetime.fromisoformat(got["asked"]).tzinfo)
        self.assertIsNone(dispatch_run._question("Which first?", None, self.tree)["lean"])

    def test_the_config_key_is_off_by_default_and_takes_whole_minutes(self):
        proj = mock.Mock(github="o/r", coordination=None, owner=None)
        proj.name = "demo"
        base = {"client": "agent", "settings_flag": "--settings", "worktree_root": "trees"}
        for extra, want in (({}, None), ({"lean_after_min": 45}, 45)):
            with self.subTest(extra):
                self.assertEqual(dispatch_config.parse({**base, **extra}, proj, self.root, self.root).lean_after_min, want)
        for bad in (0, -5, "30", True, 1.5):
            with self.subTest(bad=bad), self.assertRaisesRegex(dispatch_config.DispatchError, "lean_after_min takes a whole number"):
                dispatch_config.parse({**base, "lean_after_min": bad}, proj, self.root, self.root)

    def test_only_an_unanswered_non_safety_question_with_a_lean_is_due_and_never_while_the_key_is_unset(self):
        cases = [("overdue", asked_rec(31), True), ("not yet", asked_rec(29), False), ("safety", asked_rec(99, safety=True), False),
                 ("no lean", dict(asked_rec(99), lean=None), False), ("answer kept", dict(asked_rec(99), queued={"verb": "answer", "text": "y"}), False),
                 ("taken", dict(asked_rec(99), lean_taken=True), False), ("no stamp", dict(asked_rec(99), asked=None), False),
                 ("not a question", dict(asked_rec(99), state="draft"), False)]
        for name, rec, due in cases:
            with self.subTest(name):
                self.assertEqual(bool(dispatch_retry.lean_due(self.cfg, [rec])), due)
        self.assertEqual(dispatch_retry.lean_due(make_config(self.root), [asked_rec(999)]), [])

    def test_fill_answers_a_due_question_with_its_lean_and_the_brief_says_no_one_answered(self):
        rec = asked_rec(40, worktree=str(self.tree))
        dispatch_state.write(self.cfg.state_dir, rec)
        sent, said = [], []
        with mock.patch("tasks.dispatch.lines_of", return_value=[]), mock.patch("tasks.stop_writes.reason", return_value=None), \
                mock.patch.object(dispatch_run, "start_gate", return_value=None), mock.patch("tasks.dispatch_state.runner_alive", return_value=True):
            dispatch.fill(self.cfg, said.append, popen=self.popen, run=lambda cmd, **k: completed(), free=lambda: 64.0,
                          notify=lambda key, text: sent.append(text) or text)
        new = dispatch_state.latest(dispatch_state.read_all(self.cfg.state_dir), "x")
        self.assertEqual((new["round"], new["state"], new["answer"], new["by_lean"]), (2, "running", "the lock", True))
        self.assertIn("proceeds on its lean, the lock", sent[0])
        self.assertIn("counts: ", "\n".join(self._status()))
        self.assertIn("answered by a person 0; answered on the lean 1", dispatch_state.counts(dispatch_state.read_all(self.cfg.state_dir)))
        cfg = make_config(self.root)
        with mock.patch("tasks.dispatch_job.brief.build", lambda proj, lane, task_file=None, pr=None: Path(task_file).read_text(encoding="utf-8")):
            text = dispatch_job.footer(mock.Mock(), cfg, new, "dispatch1", self.root)
        self.assertIn(f"No one answered your question ({ASKED}) in time, so go on with your lean: the lock", text)
        self.assertNotIn("A person answered", text)

    def test_a_person_s_answer_after_the_lean_was_taken_is_the_person_s(self):
        rec = dict(asked_rec(40, worktree=str(self.tree)), lean_taken=True,
                   queued={"verb": "answer", "text": "the lock", "by_lean": True})
        dispatch_state.write(self.cfg.state_dir, rec)
        with mock.patch.object(dispatch_run, "start_gate", return_value=None):
            dispatch_retry.answer(self.cfg, "x", "the queue", dispatch_state.read_all(self.cfg.state_dir), self.popen)
        new = dispatch_state.latest(dispatch_state.read_all(self.cfg.state_dir), "x")
        self.assertEqual((new["answer"], "by_lean" in new), ("the queue", False))
        self.assertEqual([s.kind for s in dispatch_m68.record_steps("x", [new])], ["answer"])

    def test_a_safety_question_waits_for_a_person_however_long_it_waits(self):
        dispatch_state.write(self.cfg.state_dir, asked_rec(9999, safety=True, worktree=str(self.tree)))
        said = []
        with mock.patch("tasks.dispatch.lines_of", return_value=[]), mock.patch("tasks.stop_writes.reason", return_value=None), \
                mock.patch.object(dispatch_run, "start_gate", return_value=None):
            dispatch.fill(self.cfg, said.append, popen=self.popen, run=lambda cmd, **k: completed(), free=lambda: 64.0,
                          notify=lambda key, text: text)
            self.assertFalse(dispatch.slot_free(self.cfg))
        self.popen.assert_not_called()
        self.assertEqual(dispatch_state.latest(dispatch_state.read_all(self.cfg.state_dir), "x")["state"], "question")

    def _status(self, **kw):
        lines = []
        dispatch.status(self.cfg, lines.append, **kw)
        return lines

    def test_a_scheduled_fill_has_work_when_a_question_is_due(self):
        dispatch_state.write(self.cfg.state_dir, asked_rec(40, worktree=str(self.tree)))
        with mock.patch("tasks.dispatch.lines_of", return_value=[]):
            self.assertTrue(dispatch.slot_free(self.cfg))

    def test_status_json_prints_one_parseable_array_with_the_question_the_lean_and_the_restart_command(self):
        dispatch_state.write(self.cfg.state_dir, asked_rec(5))
        done = dispatch_state.new_record("y", "task", "do y", "opus", "medium", False, None)
        done.update(state="merged", pr=3)
        dispatch_state.write(self.cfg.state_dir, done)
        got = self._status(as_json=True)
        self.assertEqual(len(got), 1)
        rows = json.loads(got[0])
        self.assertEqual([r["item"] for r in rows], ["x"])
        self.assertEqual((rows[0]["question"], rows[0]["lean"], rows[0]["age_min"]), (ASKED, "the lock", 0))
        self.assertIn("dispatch answer x", rows[0]["restart"])
        self.assertEqual(sorted(r["item"] for r in json.loads(self._status(as_json=True, every=True)[0])), ["x", "y"])

    def test_status_json_keeps_the_sweeps_lines_off_stdout(self):
        dispatch_state.write(self.cfg.state_dir, dict(asked_rec(5), state="draft", pr=7))
        hub = mock.Mock()
        hub.view.return_value = {"state": "MERGED"}
        err = io.StringIO()
        with redirect_stderr(err), mock.patch("tasks.dispatch_retry.dispose", side_effect=lambda cfg, rec, st, n, say, run, records: say("worktree kept: busy")):
            got = self._status(as_json=True, hub=hub)
        self.assertEqual(json.loads(got[0]), [])
        self.assertIn("worktree kept: busy", err.getvalue())


if __name__ == "__main__":
    unittest.main()
