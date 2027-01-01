"""A job's pull request stays the dispatcher's to the merge: one someone carried on after the job's run ended short is taken at its events, `dispatch fix` takes the pull request of any ended job and adopts a rewritten head, a finished run on an ended job's branch finds its pull request, and a fix round takes a clean worktree whose lock outlived its work."""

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

from tasks import dispatch, dispatch_event, dispatch_job, dispatch_m68, dispatch_state  # noqa: E402
from tests.dispatch_fakes import FakeHub, completed, make_config, raw_pull  # noqa: E402

HEAD, NEXT, OTHER = "a" * 40, "b" * 40, "c" * 40
ENDED, BEFORE, AFTER = "2026-12-22T12:00:00+00:00", "2026-12-22T11:00:00Z", "2026-12-22T13:00:00Z"
FAILED = {"status": "COMPLETED", "conclusion": "FAILURE"}
LOCK = "locked dispatch: unfinished work"


def job(**kw):
    rec = dispatch_state.new_record("x", kw.pop("kind", "task"), "do x", "sonnet", "high", False, None, kw.pop("round", 0))
    rec.update({"pr": 7, "head": HEAD, "lane": "dispatch1", "state": "blocked", "ended": ENDED, **kw})
    return rec


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.cfg = make_config(self.root)
        self.sent, self.said = [], []
        self.popen = mock.Mock(return_value=SimpleNamespace(pid=4242))
        for name, value in (("tasks.stop_writes.reason", None), ("tasks.dispatch_end.held_items", []),
                            ("tasks.dispatch_orphan.lane_holding", None)):
            patcher = mock.patch(name, return_value=value)
            patcher.start()
            self.addCleanup(patcher.stop)

    def fresh(self, name):
        self.cfg = make_config(self.root, state_dir=self.root / name.replace(" ", "-"))
        self.said.clear()
        self.popen.reset_mock()

    def disk(self):
        return dispatch_state.read_all(self.cfg.state_dir)

    def hub(self, commits=((HEAD, BEFORE), (NEXT, AFTER)), **kw):
        hub = FakeHub(raw_pull(**{"head": NEXT, **kw}))
        hub.commit_lists[7] = list(commits)
        return hub

    def handle(self, hub, *records, extra=None, asked=False):
        for rec in records:
            dispatch_state.write(self.cfg.state_dir, rec)
        return dispatch.handle_pull(self.cfg, 7, self.said.append, hub, lambda key, text: self.sent.append(text) or text,
                                    self.popen, extra, asked)


class CarriedOn(Base):
    def test_a_push_after_a_run_that_ended_short_is_adopted_and_the_pull_request_is_the_jobs_again(self):
        cases = [
            ("a second fault", {"fault": "lost", "note": "lost again after one retry"}),
            ("a wall stop", {"state": "stopped", "stop": "wall"}),
            ("uncommitted work a person finished", {"state": "unfinished", "fault": "failed"}),
            ("a start that failed on a passing cause", {"transient": True, "retry": "resume", "note": "the job could not run: git fetch failed"}),
        ]
        for name, fields in cases:
            with self.subTest(name):
                self.fresh(name)
                hub = self.hub()
                self.handle(hub, job(**fields))
                rec = self.disk()[-1]
                self.assertEqual((rec["state"], rec["head"], rec["adopted"], len(self.disk())), ("armed", NEXT, [NEXT], 1))
                self.assertEqual((rec["stop"], bool(rec.get("transient"))), (fields.get("stop"), False))
                self.assertIn(f"armed, no longer {fields.get('state', 'blocked')}", self.said[-1])
                self.popen.assert_not_called()

    def test_what_an_event_leaves_for_a_person(self):
        down = self.hub()
        down.commits = mock.Mock(side_effect=dispatch.HubError("network down"))
        cases = [
            ("a head the job itself can have pushed", {"fault": "lost"}, self.hub(((HEAD, BEFORE), (NEXT, BEFORE)))),
            ("a rewrite", {"fault": "lost"}, self.hub(((OTHER, AFTER), (NEXT, AFTER)))),
            ("a rule the job broke", {"note": "#7 is not a draft at exit"}, self.hub()),
            ("a job a person stopped", {"state": "stopped", "stop": "person"}, self.hub()),
            ("commits unread", {"fault": "lost"}, down),
            ("a run with no end time", {"fault": "lost", "ended": None}, self.hub()),
        ]
        for name, fields, hub in cases:
            with self.subTest(name):
                self.fresh(name)
                self.handle(hub, job(**fields))
                rec = self.disk()[-1]
                self.assertEqual((rec["state"], rec["head"], rec.get("adopted")), (fields.get("state", "blocked"), HEAD, None))
                self.assertNotIn("arm 7", hub.calls)
                self.assertIn("`dispatch fix 7 --project demo` takes it", self.said[-1])

    def test_a_carried_on_head_with_trouble_waits_and_is_taken_once_it_is_clear_with_no_new_push(self):
        hub = self.hub(rollup=[FAILED])
        self.handle(hub, job(state="stopped", stop="wall"))
        rec = self.disk()[-1]
        self.assertEqual((rec["state"], rec["head"], rec["adopted"]), ("stopped", NEXT, [NEXT]))
        self.assertIn("stopped: a person decides, no fix job", self.said[-1])
        self.popen.assert_not_called()
        hub.pulls[7]["statusCheckRollup"] = [{"status": "COMPLETED", "conclusion": "SUCCESS"}]
        hub.commits = mock.Mock(side_effect=AssertionError("the adopted head needs no second read of the commits"))
        self.handle(hub)
        self.assertEqual(self.disk()[-1]["state"], "armed")


class Asked(Base):
    def test_dispatch_fix_takes_the_pull_request_of_any_ended_job(self):
        cases = [
            ("uncommitted work, its pull request found by the branch", {"state": "unfinished", "fault": "lost", "pr": None, "head": None}, self.hub(()), "armed"),
            ("a second fault", {"fault": "failed", "note": "failed again after one retry"}, self.hub(((HEAD, BEFORE),), head=HEAD), "armed"),
            ("a job that skipped the draft", {"note": "#7 is not a draft at exit"}, self.hub(((HEAD, BEFORE),), head=HEAD), "armed"),
            ("a budget stop on a draft", {"state": "stopped", "stop": "tokens"}, self.hub(((HEAD, BEFORE),), head=HEAD, draft=True), "draft"),
            ("a job a person stopped", {"state": "stopped", "stop": "person"}, self.hub(((HEAD, BEFORE),), head=HEAD), "stopped"),
        ]
        for name, fields, hub, state in cases:
            with self.subTest(name):
                self.fresh(name)
                self.assertEqual(self.handle(hub, job(**fields), asked=True), 0)
                rec = self.disk()[-1]
                self.assertEqual((rec["state"], rec["pr"], len(self.disk()), "arm 7" in hub.calls), (state, 7, 1, state == "armed"))
                self.assertEqual([s.kind for s in dispatch_m68.record_steps("x", [rec])], [] if state == "stopped" else ["fix"])
                self.assertEqual("the stopped job stays stopped" in self.said[-1], state == "stopped")
                self.assertEqual([c for c in hub.calls if c.split()[0] in ("arm", "label", "body")], ["arm 7"] if state == "armed" else [])
                self.popen.assert_not_called()

    def test_dispatch_fix_takes_an_unverified_job_once_its_pull_request_reads_and_not_before(self):
        spent = {"state": "unverified", "rechecks": make_config(self.root).fix_rounds}
        for name, down, state, line in (("the pull request reads", False, "armed", None),
                                        ("the pull request cannot be read", True, "unverified", "unverified after 2 rechecks")):
            with self.subTest(name):
                self.fresh(name)
                hub = self.hub(((HEAD, BEFORE),), head=HEAD)
                hub.down = down
                self.assertEqual(self.handle(hub, job(**spent), asked=True), 0)
                rec = self.disk()[-1]
                self.assertEqual((rec["state"], rec["pr"], len(self.disk())), (state, 7, 1))
                self.assertEqual("arm 7" in hub.calls, state == "armed")
                self.assertEqual(line is None or line in self.said[-1], True, self.said)

    def test_with_trouble_or_a_note_it_starts_the_fix_round_on_that_pull_request(self):
        cases = [
            ("a red check", {"state": "unfinished", "fault": "lost", "pr": None, "head": None}, self.hub((), rollup=[FAILED]), None, "red"),
            ("a note", {"state": "unfinished", "fault": "lost", "pr": None, "head": None}, self.hub(()), {"only": [], "note": "also cover the tablet"},
             "held: an extra round on the note, no item holds"),
            ("a person's stop with a red check", {"state": "stopped", "stop": "person"}, self.hub(((HEAD, BEFORE),), head=HEAD, rollup=[FAILED]), None, "red"),
        ]
        for name, fields, hub, extra, note in cases:
            with self.subTest(name):
                self.fresh(name)
                self.handle(hub, job(**fields, worktree="kept"), extra=extra, asked=True)
                first, fix = self.disk()
                self.assertEqual((fix["kind"], fix["pr"], fix["head"], fix["note"], fix["prev_worktree"]),
                                 ("fix", 7, first["head"], note, "kept"))
                self.assertEqual(self.popen.call_count, 1)

    def test_dispatch_fix_takes_a_pull_request_opened_by_hand_on_a_blocked_batch_members_branch_or_its_batch_branch(self):
        batch, other = "dispatch/batch-x-1", "dispatch/batch-x-2"
        blocked = {"state": "blocked", "pr": None, "batch": "x-1", "area": "x", "note": "the batch branch did not fast-forward"}
        mate = dict(job(state="batched", pr=None, batch="x-1", area="x"), item="y", branch="dispatch/y")
        cases = [
            ("its own branch", "dispatch/x", (), 0, "dispatch/x", None),
            ("its batch branch", batch, (), 0, batch, "dispatch/x"),
            ("another batch's branch", other, (), 1, "dispatch/x", None),
            ("its batch branch while another member is in the batch", batch, (mate,), 1, "dispatch/x", None),
        ]
        for name, head_branch, more, code, branch, member in cases:
            with self.subTest(name):
                self.fresh(name)
                hub = self.hub(((HEAD, BEFORE),), head=HEAD, branch=head_branch)
                self.assertEqual(self.handle(hub, *more, job(**blocked), asked=True), code, self.said)
                rec = dispatch_state.latest(self.disk(), "x")
                self.assertEqual((rec["branch"], rec.get("member_branch")), (branch, member))
                if code:
                    self.assertEqual((rec["pr"], rec["batch"], self.said[-1]), (None, "x-1", "#7 is not a dispatcher job's pull request, and no review item holds at its head"))
                else:
                    self.assertEqual((rec["pr"], rec["state"], rec["batch"], rec["left_batch"]), (7, "armed", None, "x-1"))

    def test_a_rewritten_head_is_adopted_only_when_a_person_asks(self):
        rewrite = ((OTHER, AFTER), (NEXT, AFTER))
        self.handle(self.hub(rewrite), job(state="ready", ended=None))
        rec = self.disk()[-1]
        self.assertEqual((rec["state"], rec["head"], rec["note"][:6]), ("blocked", HEAD, "moved:"))
        hub = self.hub(rewrite)
        self.handle(hub, asked=True)
        rec = self.disk()[-1]
        self.assertEqual((rec["state"], rec["head"], rec["adopted"], rec["rewritten"]), ("armed", NEXT, [NEXT], True))
        self.assertIn("armed, no longer blocked", self.said[-1])


class Branch(Base):
    def fire(self, hub, branch="dispatch/x"):
        with mock.patch.object(dispatch_event, "load", return_value=self.cfg), mock.patch.object(dispatch_event, "Hub", return_value=hub), \
                mock.patch("tasks.dispatch.handle_pull", side_effect=lambda cfg, n, say, **k: say(f"#{n}: armed")) as handle:
            return dispatch_event.fire(mock.Mock(), "demo", branch, False), handle

    def test_a_finished_run_on_an_ended_jobs_branch_finds_its_pull_request_and_settles_it(self):
        dispatch_state.write(self.cfg.state_dir, job(state="unfinished", fault="lost", pr=None, head=None))
        hub = self.hub()
        out, handle = self.fire(hub)
        self.assertEqual((out, handle.call_args.args[1]), (["dispatch #7: armed"], 7))
        rec = self.disk()[0]
        self.assertEqual((rec["pr"], rec["head"], rec["found_pr"]), (7, NEXT, True))

    def test_a_branch_with_no_pull_request_or_a_job_that_still_runs_settles_nothing(self):
        for name, rec, hub, reads in (("no pull request", job(state="unfinished", pr=None, head=None), FakeHub(), 1),
                                      ("a running job", job(state="running", pr=None, head=None), self.hub(), 0)):
            with self.subTest(name):
                self.fresh(name)
                dispatch_state.write(self.cfg.state_dir, rec)
                out, handle = self.fire(hub)
                self.assertEqual((out, handle.called, len(hub.calls)), ([], False, reads))


class SpentLock(Base):
    def run_git(self, lock=LOCK, ahead="0", dirty=""):
        self.calls = []

        def run(cmd, **kw):
            self.calls.append(cmd)
            if "list" in cmd:
                return completed(f"worktree {self.tree}\nHEAD {HEAD}\nbranch refs/heads/dispatch/x\n{lock}\n")
            if "status" in cmd:
                return completed(dirty)
            if "--abbrev-ref" in cmd:
                return completed("dispatch/x\n")
            if "--show-toplevel" in cmd:
                return completed(f"{self.tree}\n")
            return completed(f"{ahead}\n" if "rev-list" in cmd else "")
        return run

    def setUp(self):
        super().setUp()
        self.tree = self.root / "kept"
        self.tree.mkdir()
        self.rec = job(kind="fix", round=1, state="running", prev_worktree=str(self.tree))

    def test_a_fix_round_takes_a_clean_worktree_whose_lock_kept_work_that_is_now_pushed(self):
        got = dispatch_job.make_worktree(self.cfg, self.rec, self.run_git())
        self.assertEqual(got, self.tree)
        self.assertTrue(any("unlock" in c for c in self.calls))
        self.assertFalse(any("remove" in c for c in self.calls))

    def test_a_lock_that_still_keeps_something_refuses_the_round_and_removes_nothing(self):
        cases = [("commits the remote lacks", {"ahead": "2"}, "is locked"), ("another hand's lock", {"lock": "locked a person's"}, "is locked"),
                 ("a lock with no reason", {"lock": "locked"}, "is locked")]
        for name, kw, why in cases:
            with self.subTest(name):
                with self.assertRaisesRegex(dispatch_job.JobError, why):
                    dispatch_job.make_worktree(self.cfg, self.rec, self.run_git(**kw))
                self.assertFalse(any("unlock" in c or "remove" in c for c in self.calls))


if __name__ == "__main__":
    unittest.main()
