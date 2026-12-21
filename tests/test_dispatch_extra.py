"""dispatch fix --extra-round: one round past fix_rounds, scoped to named held items plus a note, counted in the record."""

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

from agent_tools import brief_pr, owner, review  # noqa: E402
from tasks import dispatch, dispatch_end, dispatch_job, dispatch_state  # noqa: E402
from tasks.dispatch_config import DispatchError  # noqa: E402
from tests.dispatch_fakes import FakeHub, make_config, raw_pull  # noqa: E402

HELD = ["blocker a.py:1: first", "concern b.py:2: second"]


class ExtraRound(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.cfg = make_config(Path(self.tmp.name))
        self.said = []
        self.popen = mock.Mock(return_value=SimpleNamespace(pid=77))
        for n in (1, 2):
            rec = dispatch_state.new_record("x", "fix", "do x", "sonnet", "high", False, None, n)
            rec.update(pr=7, head="a" * 40, lane="dispatch1", state="blocked")
            dispatch_state.write(self.cfg.state_dir, rec)
        patcher = mock.patch.object(dispatch_end, "held_items", return_value=HELD)
        patcher.start()
        self.addCleanup(patcher.stop)

    def extra(self, only=(), note="", hub=None):
        return dispatch.handle_pull(self.cfg, 7, self.said.append, hub or FakeHub(raw_pull(review="APPROVED")),
                                    lambda key, text: text, self.popen, {"only": list(only), "note": note})

    def fixes(self):
        return [r for r in dispatch_state.read_all(self.cfg.state_dir) if r["kind"] == "fix"]

    def test_one_round_past_fix_rounds_runs_once_scoped_and_is_counted_in_the_record(self):
        self.assertEqual(self.extra(["a.py:1"], "only the bounds"), 0)
        self.assertIn("started as the extra round", self.said[-1])
        new = max(self.fixes(), key=lambda r: r["round"])
        self.assertEqual((new["extra_round"], new["only"], new["owner_note"]), (True, ["a.py:1"], "only the bounds"))
        self.assertEqual(len(self.fixes()), 3)
        self.popen.assert_called_once()
        new.update(state="blocked", pr=7)
        dispatch_state.write(self.cfg.state_dir, new)
        with self.assertRaisesRegex(DispatchError, "had its extra round"):
            self.extra()
        self.assertEqual(len(self.fixes()), 3)

    def test_a_name_that_does_not_hold_is_refused_and_a_plain_fix_still_stops_at_the_cap(self):
        with self.assertRaisesRegex(DispatchError, r"c\.py:9 is not a review item holding"):
            self.extra(["c.py:9"])
        self.popen.assert_not_called()
        held = max(self.fixes(), key=lambda r: r["round"])
        held["state"] = "held"
        dispatch_state.write(self.cfg.state_dir, held)
        dispatch.handle_pull(self.cfg, 7, self.said.append, FakeHub(raw_pull(review="APPROVED")),
                             lambda key, text: text, self.popen)
        self.assertIn("after 2 fix rounds", self.said[-1])
        self.popen.assert_not_called()

    def test_the_brief_names_only_the_scoped_items_and_the_note(self):
        held = [review.Item("blocker", "a.py", "q", "first claim", "h", True, review.HOLDS, 1),
                review.Item("concern", "b.py", "q", "second claim", "h", True, review.HOLDS, 2)]
        answer = SimpleNamespace(pr=7, state="open", head="a" * 40, title="t", branch="dispatch/x", holders=[],
                                 cross_repo=False)
        with mock.patch.object(review, "report", return_value=SimpleNamespace(items=held)), \
                mock.patch.object(review, "repo_at"), mock.patch.object(owner, "find", return_value=answer), \
                mock.patch.object(owner, "where", return_value="tree"), \
                mock.patch.object(brief_pr, "ci_lines", return_value=["ci red now:"]):
            scoped = brief_pr.task(SimpleNamespace(github="o/demo"), 7, None, ["b.py:2"], "mind the  bounds")
            plain = brief_pr.task(SimpleNamespace(github="o/demo"), 7)
        self.assertIn("b.py:2: second claim", scoped)
        self.assertNotIn("a.py", scoped)
        self.assertNotIn("ci red now", scoped)
        self.assertIn("note: mind the bounds", scoped)
        self.assertIn("a.py:1: first claim", plain)
        self.assertIn("ci red now", plain)

    def test_the_job_reads_its_scope_from_its_record(self):
        rec = dispatch_state.new_record("x", "fix", "do x", "sonnet", "high", False, None, 3)
        rec.update(only=["a.py:1"], owner_note="n")
        with mock.patch.object(dispatch_job.brief, "build", return_value="b") as build:
            dispatch_job.footer(object(), self.cfg, rec, "lane", Path("."), 7)
        build.assert_called_once_with(mock.ANY, "lane", pr=7, only=["a.py:1"], note="n")

    def test_only_and_note_need_extra_round(self):
        args = SimpleNamespace(action="fix", target="7", project="demo", only=["a.py:1"], note=None, extra_round=False)
        with mock.patch.object(dispatch.dispatch_config, "load", return_value=self.cfg), \
                mock.patch("sys.stderr"):
            self.assertEqual(dispatch.command(args, self.said.append), 1)


if __name__ == "__main__":
    unittest.main()
