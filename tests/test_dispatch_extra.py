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
from tasks import dispatch, dispatch_end, dispatch_env, dispatch_job, dispatch_run, dispatch_state, pr_hand_check  # noqa: E402
from tasks.board import Board  # noqa: E402
from tasks.dispatch_config import DispatchError  # noqa: E402
from tests.dispatch_fakes import FakeHub, make_config, raw_pull  # noqa: E402

HELD = ["blocker a.py:1: first", "concern b.py:2: second"]


class ExtraRound(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.cfg = make_config(Path(self.tmp.name), round_cap=10)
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

    def failed_start(self, rnd, why):
        rec = dispatch_state.new_record("x", "fix", "do x", "sonnet", "high", False, "tests", rnd)
        rec.update(pr=7, head="a" * 40, lane="dispatch1", extra_round=True)
        with mock.patch.object(dispatch_job, "free_gb", return_value=64.0), \
                mock.patch.object(dispatch_env, "build", return_value=SimpleNamespace(deny=None)), \
                mock.patch.object(dispatch_job, "make_worktree", side_effect=dispatch_job.JobError(why)):
            dispatch_run.run_job(self.cfg, mock.Mock(), rec, FakeHub(raw_pull(review="APPROVED")),
                                 lambda key, text: None)
        return rec

    def test_only_a_round_whose_client_started_spends_the_extra_round(self):
        dirty = "the earlier worktree dispatch-area.tests has uncommitted work: finish it there, nothing was removed"
        held = "the branch dispatch/x is held by the worktree dispatch-area.tests"
        old = ("client_started",)
        ran = "had its extra round"
        for name, change, drop, said in (
                ("failed starts before the client", {}, (), "started as the extra round"),
                ("old-shape failed starts with a null client_pid", {}, old, "started as the extra round"),
                ("a round whose client ran", {"client_started": True, "client_pid": 88}, (), ran),
                ("an old-shape round whose client ran", {"client_pid": 88}, old, ran),
                ("a start that cannot be told", {}, ("client_started", "client_pid"), ran)):
            with self.subTest(name):
                self.setUp()
                self.popen.reset_mock()
                ends = [self.failed_start(3, dirty), self.failed_start(4, held)]
                self.assertEqual([(r["state"], r["client_started"], r["client_pid"]) for r in ends], [("blocked", False, None)] * 2)
                self.assertIn("uncommitted work", ends[0]["note"])
                for end in ends:
                    end.update(change)
                    for key in drop:
                        end.pop(key)
                    dispatch_state.write(self.cfg.state_dir, end)
                if said.startswith("started"):
                    self.assertEqual(self.extra(), 0)
                    self.assertIn(said, self.said[-1])
                    self.popen.assert_called_once()
                else:
                    with self.assertRaisesRegex(DispatchError, said):
                        self.extra()
                    self.popen.assert_not_called()
        unread = dispatch_state.new_record("x", "fix", "do x", "sonnet", "high", False, None, 5)
        for state, ended in (("running", None), ("lost", "2026-12-24T10:00:00")):
            self.assertTrue(dispatch_state.spent({**unread, "state": state, "ended": ended}), state)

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
        build.assert_called_once_with(mock.ANY, "lane", pr=7, only=["a.py:1"], note="n", deep=mock.ANY)

    def test_a_note_alone_starts_the_extra_round_when_no_item_holds(self):
        with mock.patch.object(dispatch_end, "held_items", return_value=[]):
            self.assertEqual(self.extra([], "fix writes.md:253"), 0)
            self.assertIn("started as the extra round", self.said[-1])
        self.assertEqual(len(self.fixes()), 3)

    def test_a_blocked_job_with_nothing_held_runs_its_blocker_as_the_brief(self):
        last = max(dispatch_state.read_all(self.cfg.state_dir), key=lambda r: r["round"])
        last["note"] = "moved: the branch head abc1234 is not the job's last"
        dispatch_state.write(self.cfg.state_dir, last)
        with mock.patch.object(dispatch_end, "held_items", return_value=[]):
            self.assertEqual(self.extra(), 0)
        self.assertIn("started as the extra round", self.said[-1])
        new = max(self.fixes(), key=lambda r: r["round"])
        self.assertIn("moved: the branch head abc1234", new["owner_note"])
        self.popen.assert_called_once()

    def test_a_fix_rounds_stop_is_not_repeated_as_a_note(self):
        last = max(dispatch_state.read_all(self.cfg.state_dir), key=lambda r: r["round"])
        last.update(note="held after 2 fix rounds", stop="fix_rounds")
        dispatch_state.write(self.cfg.state_dir, last)
        self.assertEqual(self.extra(["a.py:1"]), 0)
        self.assertEqual(max(self.fixes(), key=lambda r: r["round"])["owner_note"], "")

    def test_only_and_note_need_extra_round(self):
        args = SimpleNamespace(action="fix", target="7", project="demo", only=["a.py:1"], note=None, extra_round=False, dry_run=False)
        with mock.patch.object(dispatch.dispatch_config, "load", return_value=self.cfg), \
                mock.patch("sys.stderr"):
            self.assertEqual(dispatch.command(args, self.said.append), 1)

    def test_a_note_over_the_limit_is_refused_at_the_command_naming_the_limit(self):
        limit = brief_pr.NOTE_LIMIT
        for note, code in (("x" * limit, 0), ("x" * (limit + 1), 1)):
            args = SimpleNamespace(action="fix", target="7", project="demo", only=None, note=note, extra_round=False, dry_run=False)
            with mock.patch.object(dispatch.dispatch_config, "load", return_value=self.cfg), \
                    mock.patch.object(dispatch, "handle_pull", return_value=0) as handle, \
                    mock.patch("sys.stderr") as err:
                self.assertEqual(dispatch.command(args, self.said.append), code)
            self.assertEqual(handle.called, code == 0)
            if code:
                self.assertIn(f"limit of {limit}", "".join(str(c.args[0]) for c in err.write.call_args_list))

    def test_a_long_note_reaches_the_brief_whole_with_its_lines(self):
        note = "\n".join(f"{n}. item {n} " + "w" * 150 for n in range(1, 13))
        answer = SimpleNamespace(pr=7, state="open", head="a" * 40, title="t", branch="dispatch/x", holders=[],
                                 cross_repo=False)
        with mock.patch.object(review, "report", return_value=SimpleNamespace(items=[])), \
                mock.patch.object(review, "repo_at"), mock.patch.object(owner, "find", return_value=answer), \
                mock.patch.object(owner, "where", return_value="tree"), \
                mock.patch.object(brief_pr, "ci_lines", return_value=[]):
            text = brief_pr.task(SimpleNamespace(github="o/demo"), 7, None, None, note)
        self.assertLess(len(note), brief_pr.NOTE_LIMIT)
        for n in range(1, 13):
            self.assertIn(f"item {n} " + "w" * 150, text)
        self.assertNotIn("...", text)


class HandBlocker(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.cfg = make_config(Path(self.tmp.name))
        env = mock.patch.dict("os.environ", {"LLMORCH_RECORDS_DIR": self.tmp.name})
        env.start()
        self.addCleanup(env.stop)
        posted = mock.patch.object(review, "posted", return_value=[])
        posted.start()
        self.addCleanup(posted.stop)
        self.board = Board(Path(self.tmp.name) / "tasks")

    def test_an_open_hand_check_blocker_is_trouble_that_names_its_file_and_line(self):
        head = "a" * 40
        pr_hand_check.record(self.board, "o/demo", 7, head, "body", ["docs/adr/writes.md:253 the claim\nis wrong"])
        pull = FakeHub(raw_pull(review="APPROVED")).view(7)
        self.assertEqual(dispatch_end.held_items(self.cfg, pull), ["blocker docs/adr/writes.md:253: the claim is wrong"])
        out = dispatch_end.handle(self.cfg, FakeHub(raw_pull(review="APPROVED")), {"pr": 7, "state": "ready", "safety": False}, [])
        self.assertEqual(out["state"], "held")
        self.assertIn("docs/adr/writes.md:253", out["trouble"])
        other = FakeHub(raw_pull(head="b" * 40, review="APPROVED")).view(7)
        self.assertEqual(dispatch_end.held_items(self.cfg, other), [])

    def test_the_brief_lists_a_hand_check_blocker_and_only_matches_its_file_and_line(self):
        head = "a" * 40
        pr_hand_check.record(self.board, "o/demo", 7, head, "body", ["docs/adr/writes.md:253 the claim is wrong"])
        answer = SimpleNamespace(pr=7, state="open", head=head, title="t", branch="b", holders=[], cross_repo=False)
        with mock.patch.object(review, "report", return_value=SimpleNamespace(items=[])), \
                mock.patch.object(review, "repo_at"), mock.patch.object(owner, "find", return_value=answer), \
                mock.patch.object(owner, "where", return_value="tree"), \
                mock.patch.object(brief_pr, "ci_lines", return_value=[]):
            scoped = brief_pr.task(SimpleNamespace(github="o/demo"), 7, None, ["docs/adr/writes.md:253"], "")
            missed = brief_pr.task(SimpleNamespace(github="o/demo"), 7, None, ["x.py:1"], "")
        self.assertIn("blocker docs/adr/writes.md:253: the claim is wrong", scoped)
        self.assertNotIn("writes.md", missed)


class RoadmapVariable(unittest.TestCase):
    def test_plan_and_fill_read_a_roadmap_path_whose_state_variable_is_unset(self):
        for action in ("plan", "fill"):
            for env in ({}, {"DEMO_STATE_DIR": ""}):
                with self.subTest(action=action, env=env), tempfile.TemporaryDirectory() as tmp:
                    root = Path(tmp)
                    (root / "state").mkdir()
                    (root / "state" / "roadmap.md").write_text("- [ready: sonnet low] x\n", encoding="utf-8")
                    cfg = make_config(root, state_env=(("DEMO_STATE_DIR", str(root / "state")),))
                    said, read = [], []
                    args = SimpleNamespace(action=action, project="demo", dry_run=action == "fill", scheduled=False)
                    with mock.patch.dict("os.environ", env, clear=True), \
                            mock.patch.object(dispatch.dispatch_config, "load", return_value=cfg), \
                            mock.patch.object(dispatch.followups, "load_config", return_value={"roadmap": "$DEMO_STATE_DIR/roadmap.md"}), \
                            mock.patch.object(dispatch.followups, "items", side_effect=lambda text, c, sink=read: sink.append(text) or []):
                        self.assertEqual(dispatch.command(args, said.append), 0)
                    self.assertEqual(read, ["- [ready: sonnet low] x\n"])


if __name__ == "__main__":
    unittest.main()
