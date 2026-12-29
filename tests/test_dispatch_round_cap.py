"""The round cap on each path that starts a fix round, its notice, and the one-retry and resume caps over a lineage (ADR-0143)."""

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

from agent_tools import ci, review  # noqa: E402
from tasks import (  # noqa: E402
    dispatch,
    dispatch_cap,
    dispatch_reprepare,
    dispatch_resume,
    dispatch_retry,
    dispatch_run,
    dispatch_state,
)
from tests.dispatch_fakes import FakeHub, completed, make_config, raw_pull  # noqa: E402

HEAD = "a" * 40
REVIEW = {"id": 31, "state": "COMMENTED", "body": "Bound the footer.", "at": "2026-12-24T12:00:00Z", "comments": []}
HELD = ["blocker a.py:1: the footer overflows", "concern b.py:2: a name"]
ACTIONS = {"items": [{"what": "pull", "pr": 7, "state": "held: a blocker", "need": "act on its reason"},
                     {"what": "pull", "pr": 8, "state": "checks failed", "need": "fix the failed checks and push"}]}


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.cfg = make_config(self.root, owner="owner1")
        self.tree = self.root / "trees" / "dispatch-x-0"
        self.tree.mkdir(parents=True)
        self.sent, self.said = [], []
        self.popen = mock.Mock(return_value=SimpleNamespace(pid=4242))
        for target, kw in (("tasks.stop_writes.reason", {"return_value": None}),
                           ("tasks.dispatch_end.held_items", {"return_value": HELD}),
                           ("tasks.dispatch_cap.actions", {"return_value": ACTIONS})):
            patcher = mock.patch(target, **kw)
            patcher.start()
            self.addCleanup(patcher.stop)
        patcher = mock.patch.object(review, "posted", return_value=[])
        patcher.start()
        self.addCleanup(patcher.stop)

    def notify(self, key, text):
        self.sent.append((key, text))
        return text

    def lineage(self, fixes: int, retried: tuple = (), **last) -> dict:
        """The item's task round, then fix rounds 1 to fixes, each spent, those in retried the one retry of a lost round, the
        last one taking the given fields."""
        rows = [dispatch_state.new_record("x", "task", "do x", "sonnet", "high", False, None, 0)]
        rows += [dispatch_state.new_record("x", "fix", "do x", "sonnet", "high", False, None, n) for n in range(1, fixes + 1)]
        for rec in rows:
            at = f"2026-12-24T05:{rec['round']:02d}"
            rec.update(pr=7, head=HEAD, lane="dispatch1", state="ready", started=f"{at}:00-06:00", ended=f"{at}:30-06:00",
                       client_started=True, due="red", branch="dispatch/x", **({"retry": "resume"} if rec["round"] in retried else {}))
        for rec in rows:
            if rec["round"] + 1 in retried:
                rec.update(state="lost", fault="lost")
        rows[-1].update(last)
        for rec in rows:
            dispatch_state.write(self.cfg.state_dir, rec)
        return rows[-1]

    def git(self, cmd, **kw):
        if "symbolic-ref" in cmd:
            return completed("dispatch/x\n")
        return completed("2\n" if "rev-list" in cmd else "")

    def hand_check(self, fixes: int) -> None:
        self.lineage(fixes, tuple(range(2, fixes)), state="blocked", stop="fix_rounds", note="red after 2 fix rounds")
        hub = FakeHub(raw_pull())
        hub.person[7] = [REVIEW]
        dispatch.handle_pull(self.cfg, 7, self.said.append, hub, self.notify, self.popen)

    def retry(self, fixes: int) -> None:
        self.lineage(fixes, state="failed", fault="failed", worktree=None)
        dispatch_retry.retry_all(self.cfg, FakeHub(raw_pull()), dispatch_state.read_all(self.cfg.state_dir), self.notify,
                                 self.said.append, self.popen, self.git, lambda: 64.0, lambda cfg: None)

    def restart(self, fixes: int) -> None:
        self.lineage(fixes, state="blocked", prepare_memory=True, memory_need=1.0, memory_holder="h")
        with mock.patch.object(dispatch_reprepare, "_held", return_value=False):
            dispatch_reprepare.memory_retry(self.cfg, FakeHub(raw_pull()), dispatch_state.read_all(self.cfg.state_dir),
                                            self.said.append, self.popen, self.git, lambda: 64.0, lambda cfg: None, self.notify)

    def resume(self, fixes: int) -> None:
        self.lineage(fixes, state="lost", fault="lost", runner_pid=999999, worktree=str(self.tree), note=dispatch_state.LOST)
        dispatch_resume.resume_all(self.cfg, FakeHub(raw_pull()), dispatch_state.read_all(self.cfg.state_dir), self.notify,
                                   self.said.append, self.popen, self.git, lambda: 64.0, lambda cfg: None)


class RoundCap(Base):
    def test_each_path_starts_the_third_fix_round_and_none_starts_a_fourth(self):
        for name, path in (("hand check", self.hand_check), ("retry", self.retry), ("restart", self.restart),
                           ("resume", self.resume)):
            for fixes, starts in ((2, True), (3, False)):
                with self.subTest(path=name, fixes=fixes):
                    self.setUp()
                    path(fixes)
                    recs = dispatch_state.read_all(self.cfg.state_dir)
                    latest = dispatch_state.latest(recs, "x")
                    self.assertEqual(dispatch_state.fix_rounds_run(recs, "x"), 3 if starts else fixes, self.said)
                    self.assertEqual(self.popen.called, starts, self.said)
                    if starts:
                        self.assertEqual((latest["round"], latest["state"]), (fixes + 1, "running"), self.said)
                        self.assertFalse([k for k, _ in self.sent if k.endswith(":round-cap")])
                    else:
                        self.assertEqual((latest["round"], latest["state"], latest["stop"]), (fixes, "blocked", "round_cap"))
                        self.assertIn("round cap reached: 3 fix rounds ran", latest["note"])
                        self.assertEqual([k for k, _ in self.sent if k.endswith(":round-cap")], ["dispatch:x:round-cap"])

    def test_a_resume_by_hand_on_a_pull_request_at_the_cap_is_blocked(self):
        for fixes, starts in ((2, True), (3, False)):
            with self.subTest(fixes=fixes):
                self.setUp()
                self.lineage(fixes, state="unfinished", worktree=str(self.tree))
                with mock.patch.object(dispatch_run, "start_gate", return_value=None), \
                        mock.patch("tasks.dispatch_cap.notifier", return_value=self.notify), \
                        mock.patch("tasks.dispatch_cap.Hub", return_value=FakeHub(raw_pull())):
                    said = dispatch_retry.resume(self.cfg, "x", dispatch_state.read_all(self.cfg.state_dir), self.popen, self.git)
                latest = dispatch_state.latest(dispatch_state.read_all(self.cfg.state_dir), "x")
                self.assertEqual((self.popen.called, latest["state"]), (starts, "running" if starts else "blocked"), said)
                self.assertEqual(bool(self.sent), not starts)

    def test_the_notice_names_the_pull_request_its_open_items_and_the_hand_step_once(self):
        cases = (("all items shown", 6, HELD, ["open: pr-actions: held: a blocker; next: act on its reason",
                                               f"open: {HELD[0]}", f"open: {HELD[1]}"]),
                 ("the rest counted", 4, HELD, ["open: pr-actions: held: a blocker; next: act on its reason", "open: 2 more open items"]),
                 ("none open", 6, [], ["open: pr-actions: held: a blocker; next: act on its reason"]))
        for name, lines, held, middle in cases:
            with self.subTest(name):
                self.setUp()
                self.cfg = self.cfg._replace(report_lines=lines)
                rec = self.lineage(3, state="failed", fault="failed")
                with mock.patch("tasks.dispatch_end.held_items", return_value=held):
                    dispatch_cap.block(self.cfg, rec, self.notify, FakeHub(raw_pull()))
                    dispatch_cap.block(self.cfg, rec, self.notify, FakeHub(raw_pull()))
                self.assertEqual(len(self.sent), 1)
                key, text = self.sent[0]
                self.assertEqual(text.splitlines(), [
                    "x #7 blocked: round cap reached: 3 fix rounds ran (dispatch.round_cap), no path starts another",
                    *middle, "next: owner decision: `dispatch fix 7 --extra --project demo` runs one more round; the dispatcher starts no further round by itself"])
                self.assertLessEqual(len(text.splitlines()), lines)

    def test_a_launch_of_a_fourth_fix_round_is_refused_whatever_built_it(self):
        for fixes, starts in ((2, True), (3, False)):
            with self.subTest(fixes=fixes):
                self.setUp()
                self.lineage(fixes)
                new = dispatch_state.new_record("x", "fix", "do x", "sonnet", "high", False, None, fixes + 1)
                new.update(pr=7, head=HEAD, lane="dispatch2", branch="dispatch/x")
                self.assertEqual(dispatch_run.launch(self.cfg, new, self.popen), starts)
                self.assertEqual(self.popen.called, starts)
                if not starts:
                    self.assertEqual((new["state"], new["stop"], new["client_started"]), ("blocked", "round_cap", False))

    def test_a_requeued_item_starts_a_new_lineage(self):
        self.lineage(3)
        for rec in dispatch_state.read_all(self.cfg.state_dir):
            rec["item"] = "x-was1"
        recs = dispatch_state.read_all(self.cfg.state_dir)
        self.assertEqual(dispatch_state.fix_rounds_run([{**r, "item": "x-was1"} for r in recs], "x"), 0)
        self.assertEqual(dispatch_state.fix_rounds_run(recs, "x"), 3)


class RetryCaps(Base):
    def test_a_memory_restart_of_the_one_retry_carries_it_as_spent(self):
        for name, fields, spent in (("after the one retry", {"retry": "fresh"}, True), ("before any retry", {}, False)):
            with self.subTest(name):
                self.setUp()
                rec = dispatch_state.new_record("y", "task", "do y", "sonnet", "high", False, None, 1)
                rec.update(state="blocked", prepare_memory=True, memory_need=1.0, memory_holder="h", branch="dispatch/y",
                           lane="dispatch1", **fields)
                dispatch_state.write(self.cfg.state_dir, rec)
                with mock.patch.object(dispatch_reprepare, "_held", return_value=False):
                    dispatch_reprepare.memory_retry(self.cfg, FakeHub(), dispatch_state.read_all(self.cfg.state_dir),
                                                    self.said.append, self.popen, self.git, lambda: 64.0, lambda cfg: None)
                new = dispatch_state.latest(dispatch_state.read_all(self.cfg.state_dir), "y")
                self.assertEqual((new["round"], new["memory_restart"], bool(new.get("retry_spent"))), (2, True, spent), self.said)
                self.assertEqual(dispatch_retry.retried([new], new), spent)

    def test_resumes_count_across_the_lineage_past_a_retry(self):
        self.cfg = self.cfg._replace(resume_max=1)
        first = dispatch_state.new_record("y", "task", "do y", "sonnet", "high", False, None, 1)
        first.update(state="lost", resumes=1, retry="reuse", branch="dispatch/y")
        again = dispatch_state.new_record("y", "task", "do y", "sonnet", "high", False, None, 2)
        again.update(state="lost", fault="lost", runner_pid=999999, worktree=str(self.tree), retry="fresh", branch="dispatch/y")
        why = dispatch_resume.refusal(self.cfg, FakeHub(), again, [first, again], self.git)
        self.assertEqual(why, "resumed 1 times already (resume_max)")
        self.assertEqual(dispatch_resume.refusal(self.cfg, FakeHub(), again, [again], lambda cmd, **kw: completed("dispatch/y\n")), "")


class ExtraRound(Base):
    def blocked(self):
        self.lineage(3, state="ready")
        rec = dispatch_state.latest(dispatch_state.read_all(self.cfg.state_dir), "x")
        with mock.patch.object(dispatch_run, "start_gate", return_value=None):
            dispatch_cap.block(self.cfg, rec, self.notify, FakeHub(raw_pull()))
        return dispatch_state.latest(dispatch_state.read_all(self.cfg.state_dir), "x")

    def extra(self, asked: bool) -> str:
        rec = self.blocked()
        with mock.patch.object(dispatch_run, "start_gate", return_value=None):
            return dispatch_run.start_fix(self.cfg, FakeHub(raw_pull()), rec, dispatch_state.read_all(self.cfg.state_dir), "held: x",
                                          self.notify, self.popen, {"only": [], "note": "go on"}, asked)

    def test_the_cap_ends_blocked_on_an_owner_decision_naming_the_extra_round_and_no_lane(self):
        rec = self.blocked()
        self.assertEqual((rec["state"], rec["stop"]), ("blocked", "round_cap"))
        self.assertIn("dispatch fix 7 --extra --project demo", rec["note"])
        self.assertNotIn("lane", self.sent[0][1].lower())

    def test_a_person_s_extra_round_runs_past_the_cap_once_and_the_cap_holds_again_after_it(self):
        self.assertIn("started", self.extra(True))
        recs = dispatch_state.read_all(self.cfg.state_dir)
        latest = dispatch_state.latest(recs, "x")
        self.assertTrue(latest["cap_extra"])
        latest.update(state="ready", client_started=True)
        self.assertTrue(dispatch_cap.reached(self.cfg, recs, "x"))

    def test_an_event_or_a_resume_gets_no_extra_round_only_the_asked_one_does(self):
        self.assertIn("round cap reached", self.extra(False))
        self.popen.assert_not_called()

    def test_the_extra_flag_is_an_alias_of_extra_round(self):
        import argparse

        parser = argparse.ArgumentParser()
        dispatch.add_parser(parser.add_subparsers())
        args = parser.parse_args(["dispatch", "fix", "7", "--project", "demo", "--extra"])
        self.assertTrue(args.extra_round)


def red_report(run_head: str = HEAD, jobs: tuple = ("build / linux",), name: str = "ci") -> ci.Report:
    """CI of the pull request at HEAD whose newest red run of the workflow is at run_head (as `ci.report` lists runs by branch)."""
    run = {"id": 5, "status": "completed", "conclusion": "failure", "head_sha": run_head}
    found = [ci.Job(job, 90 + i, "failure", "Run tests", "test", "FAIL: test_footer (tests.test_x.X)", found=["AssertionError: 3 != 4"])
             for i, job in enumerate(jobs)]
    return ci.Report(7, "?", "dispatch/x", HEAD, [ci.Flow(name, run, run, False, found)])


class RedPastCap(Base):
    """`dispatch.red_past_cap`: a draft past the cap that is red on CI alone gets one automatic round, the second red tells report_to."""

    def setUp(self):
        super().setUp()
        self.cfg = self.cfg._replace(red_past_cap=True)
        for target, kw in (("tasks.dispatch_cap.ci.report", {"return_value": red_report()}),
                           ("tasks.dispatch_merge.merge", {"return_value": None}),
                           ("tasks.dispatch_run.start_gate", {"return_value": None})):
            patcher = mock.patch(target, **kw)
            patcher.start()
            self.addCleanup(patcher.stop)

    def red(self, problem: str = "red", pull: dict = None, held: list = (), **last) -> str:
        rec = self.lineage(3, state="draft", **last)
        with mock.patch("tasks.dispatch_end.held_items", return_value=list(held)):
            return dispatch_run.start_fix(self.cfg, FakeHub(pull or raw_pull(draft=True)), rec, dispatch_state.read_all(self.cfg.state_dir),
                                          problem, self.notify, self.popen)

    def test_a_draft_red_on_ci_alone_gets_one_round_whose_brief_names_the_failing_jobs_and_log_lines(self):
        self.assertIn("started", self.red())
        new = dispatch_state.latest(dispatch_state.read_all(self.cfg.state_dir), "x")
        self.assertEqual((new["round"], new["state"], new["cap_extra"], new["cap_auto"], new["started_by"]),
                         (4, "running", True, True, dispatch_cap.RED_BY))
        for want in ("3 fix rounds ran", "build / linux", "FAIL: test_footer (tests.test_x.X)", "AssertionError: 3 != 4", "hand check of its exact head"):
            self.assertIn(want, new["owner_note"])
        self.assertEqual(self.sent, [])

    def test_a_workflow_red_at_an_earlier_commit_is_left_out_of_the_brief(self):
        both = red_report(jobs=("build / linux",), name="ci")
        old = red_report(run_head="b" * 40, jobs=("docs / lint",), name="docs").flows[0]
        brief = dispatch_cap.red_brief(self.cfg, ci.Report(7, "?", "dispatch/x", HEAD, both.flows + [old]), HEAD)
        self.assertIn("build / linux", brief)
        self.assertNotIn("docs / lint", brief)

    def test_the_second_red_tells_the_coordinator_and_starts_nothing(self):
        for problem, says_again in (("red", True), ("conflict", False)):
            with self.subTest(problem):
                self.setUp()
                self.assertIn("started", self.red())
                new = dispatch_state.latest(dispatch_state.read_all(self.cfg.state_dir), "x")
                new.update(state="draft", client_started=True, ended="2026-12-24T06:00:00-06:00")
                dispatch_state.write(self.cfg.state_dir, new)
                self.popen.reset_mock()
                with mock.patch("tasks.dispatch_end.held_items", return_value=[]):
                    said = dispatch_run.start_fix(self.cfg, FakeHub(raw_pull(draft=True)), new, dispatch_state.read_all(self.cfg.state_dir),
                                                  problem, self.notify, self.popen)
                self.assertIn("round cap reached", said)
                self.popen.assert_not_called()
                self.assertEqual([k for k, _ in self.sent], ["dispatch:x:round-cap"])
                self.assertEqual("ran and CI is red again" in self.sent[0][1], says_again)

    def test_a_round_is_refused_unless_the_red_is_alone_on_a_non_safety_draft_and_the_setting_is_on(self):
        red = [{"status": "COMPLETED", "conclusion": "FAILURE"}]
        cases = (("setting off", {}, False, {"cfg": {"red_past_cap": False}}),
                 ("a conflict", {"problem": "conflict"}, False, {}),
                 ("a review item holds", {"held": HELD}, False, {}),
                 ("a person's request for changes", {"pull": raw_pull(draft=True, review="CHANGES_REQUESTED", rollup=red)}, False, {}),
                 ("a safety file", {"pull": raw_pull(draft=True, files=("src/safe/a.py",), rollup=red)}, False, {}),
                 ("a safety job", {"safety": True}, False, {}),
                 ("not a draft", {"pull": raw_pull(draft=False, rollup=red)}, False, {}),
                 ("the red run is at an earlier commit", {}, False, {"report": red_report(run_head="b" * 40)}),
                 ("no red job read", {}, False, {"report": ci.Report(7, "?", "dispatch/x", HEAD, [])}),
                 ("the clean case", {}, True, {}))
        for name, how, starts, setup in cases:
            with self.subTest(name):
                self.setUp()
                self.cfg = self.cfg._replace(**setup.get("cfg", {}))
                with mock.patch("tasks.dispatch_cap.ci.report", return_value=setup.get("report", red_report())):
                    said = self.red(how.get("problem", "red"), how.get("pull"), how.get("held", ()), **({"safety": True} if how.get("safety") else {}))
                self.assertEqual(self.popen.called, starts, said)
                self.assertEqual(bool(self.sent), not starts, said)


if __name__ == "__main__":
    unittest.main()
