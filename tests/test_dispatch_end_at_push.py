"""A job that ends at its push (dispatch.end_at_push): its brief, its end waiting on CI, and the passes that settle its head."""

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

from agent_tools import outcome_calc  # noqa: E402
from tasks import (  # noqa: E402
    dispatch,
    dispatch_ci_note,
    dispatch_config,
    dispatch_env,
    dispatch_event,
    dispatch_run,
    dispatch_state,
)
from tests.dispatch_fakes import FakeHub, make_config, raw_pull  # noqa: E402

HEAD = "a" * 40
RED = [{"status": "COMPLETED", "conclusion": "FAILURE", "name": "test"}]
PENDING = [{"status": "IN_PROGRESS", "conclusion": None, "name": "test"}]
WAITING = f"waiting on CI at {HEAD[:7]}"


def job(**kw):
    rec = dispatch_state.new_record("x", kw.pop("kind", "fix"), "do x", "sonnet", "high", False, None, kw.pop("round", 1))
    rec.update({"pr": 7, "head": HEAD, "lane": "dispatch1", "state": "ready", **kw})
    return rec


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.cfg = make_config(self.root, end_at_push=True)
        self.said, self.sent = [], []
        self.popen = mock.Mock(return_value=SimpleNamespace(pid=4242))
        for name, value in (("tasks.stop_writes.reason", None), ("tasks.dispatch_end.held_items", [])):
            patcher = mock.patch(name, return_value=value)
            patcher.start()
            self.addCleanup(patcher.stop)

    def notify(self, key, text):
        self.sent.append(text)
        return text

    def disk(self):
        return dispatch_state.read_all(self.cfg.state_dir)

    def handle(self, rec, rollup, cfg=None):
        cfg = cfg or self.cfg
        dispatch_state.write(cfg.state_dir, rec)
        hub = FakeHub(raw_pull(rollup=rollup))
        dispatch.handle_pull(cfg, 7, self.said.append, hub, self.notify, self.popen)
        return hub


class Brief(Base):
    def test_the_setting_off_keeps_the_ci_wait_note_and_on_the_job_ends_at_its_push(self):
        rec = job(branch="dispatch/x")
        off = make_config(self.root)
        wait = dispatch_ci_note.CI_NOTE.format(root=dispatch_env.REPO_ROOT.as_posix(), project="demo", branch="dispatch/x")
        for name, cfg, want in (("off", off, wait), ("on", self.cfg, dispatch_ci_note.PUSH_END)):
            with self.subTest(name):
                self.assertEqual(dispatch_ci_note.ci_note(cfg, rec), want)
                self.assertIn(want, dispatch_run.job_notes(cfg, rec, self.root))
                self.assertEqual(dispatch_ci_note.ci_note(cfg, {**rec, "report": True}), "")
        self.assertNotIn("--block", dispatch_ci_note.PUSH_END)
        self.assertFalse(off.end_at_push)
        with self.assertRaises(dispatch_config.DispatchError):
            dispatch_config._end_at_push({"end_at_push": "yes"}, "demo")


class RoundEnd(Base):
    def test_a_round_ends_at_its_push_waiting_on_ci_and_nothing_arms_until_the_checks_end(self):
        for name, cfg, pull, state, ci_head in (
                ("ready, CI running", self.cfg, raw_pull(rollup=PENDING), "ready", HEAD),
                ("draft, CI running", self.cfg, raw_pull(rollup=PENDING, draft=True), "draft", HEAD),
                ("red already", self.cfg, raw_pull(rollup=RED), "held", HEAD),
                ("green already", self.cfg, raw_pull(), "armed", None),
                ("setting off", make_config(self.root / "off"), raw_pull(rollup=PENDING), "armed", None)):
            with self.subTest(name):
                hub = FakeHub(pull)
                out = dispatch_run._finish(cfg, hub, job(state="running"), HEAD)
                self.assertEqual((out["state"], out.get("ci_head")), (state, ci_head))
                self.assertEqual("arm 7" in hub.calls, state == "armed")
                if state in ("ready", "draft"):
                    self.assertEqual(out["note"], WAITING)

    def test_a_task_s_draft_keeps_its_pushed_head_as_waiting_on_ci(self):
        for cfg, want in ((self.cfg, HEAD), (make_config(self.root / "off"), None)):
            with self.subTest(end_at_push=cfg.end_at_push):
                rec = job(kind="task", round=0, branch="dispatch/x", pr=None, state="running")
                out = dispatch_run._finish(cfg, FakeHub(raw_pull(draft=True, rollup=PENDING)), rec, HEAD, mock.Mock())
                self.assertEqual((out["state"], out.get("ci_head")), ("draft", want))

    def test_the_status_line_says_the_job_waits_on_ci_at_its_head(self):
        dispatch_state.write(self.cfg.state_dir, job(ci_head=HEAD, note=WAITING, started="2026-12-30T10:00:00+00:00"))
        lines = []
        dispatch.status(self.cfg, lines.append, alive=lambda pid: False, waiting=lambda rec: None)
        self.assertTrue(any(line.startswith("x fix1 ready #7") and WAITING in line for line in lines), lines)
        self.assertEqual(dispatch_state.slots_taken(self.disk(), dispatch_state.live), 0)


class Settled(Base):
    def test_green_goes_on_to_landing_with_no_model_turn(self):
        hub = self.handle(job(ci_head=HEAD, note=WAITING), None)
        rec = self.disk()[-1]
        self.assertEqual((rec["round"], rec["state"], "ci_head" in rec), (1, "armed", False))
        self.assertIn("arm 7", hub.calls)
        self.popen.assert_not_called()

    def test_red_starts_a_round_that_counts_as_a_wait_that_ended_red_and_its_own_red_counts(self):
        self.handle(job(ci_head=HEAD, note=WAITING), RED)
        first = self.disk()[-1]
        self.assertEqual((first["round"], first.get("ci_round"), first["start_cause"]), (2, True, "red CI"))
        self.assertEqual([f["job"] for f in first["start_failed"]], ["test"])
        self.assertEqual(dispatch_state.fix_rounds_run(self.disk(), "x"), 1)
        first.update(state="ready", ci_head=HEAD, note=WAITING, runner_pid=None)
        self.handle(first, RED)
        second = self.disk()[-1]
        self.assertEqual((second["round"], second.get("ci_round")), (3, None))
        self.assertEqual(dispatch_state.fix_rounds_run(self.disk(), "x"), 2)

    def test_the_round_cap_and_fix_rounds_let_a_ci_round_start_and_block_the_same_red_without_it(self):
        for name, cfg, ci, started in (("ended at push", make_config(self.root / "on", end_at_push=True, round_cap=1, fix_rounds=1), True, True),
                                       ("waited in session", make_config(self.root / "off", round_cap=1, fix_rounds=1), False, False)):
            with self.subTest(name):
                self.popen.reset_mock()
                self.handle(job(**({"ci_head": HEAD} if ci else {})), RED, cfg)
                self.assertEqual(self.popen.called, started)
                last = dispatch_state.read_all(cfg.state_dir)[-1]
                self.assertEqual(last["kind"] == "fix" and last["round"] == 2, started)

    def test_the_outcome_report_counts_no_ci_round_and_sums_its_cost(self):
        recs = [{"kind": "task", "cost": 1.0, "tokens": 1}, {"kind": "fix", "cost": 2.0, "tokens": 1, "ci_round": True},
                {"kind": "fix", "cost": 3.0, "tokens": 1}]
        self.assertEqual(outcome_calc.fix_part([{"items": {"x": recs}}])["rounds"]["median"], 1.0)
        self.assertEqual(outcome_calc.item_cost(recs)["cost"], 6.0)


class Passes(Base):
    """The webhook's CI line (dispatch_event.fire) and the scheduled pr-watch pass (dispatch_event.step)."""

    def setUp(self):
        super().setUp()
        self.hub = FakeHub(raw_pull(rollup=PENDING))
        for name, value in (("tasks.dispatch_event.load", self.cfg), ("tasks.dispatch.Hub", self.hub),
                            ("tasks.dispatch_notify.notifier", self.notify), ("tasks.dispatch_safety_read.on_push", None)):
            patcher = mock.patch(name, return_value=value)
            patcher.start()
            self.addCleanup(patcher.stop)
        dispatch_state.write(self.cfg.state_dir, job(branch="dispatch/x", ci_head=HEAD, note=WAITING))

    def checks(self, rollup):
        self.hub.pulls[7]["statusCheckRollup"] = rollup

    def test_an_infrastructure_failure_is_rerun_first_and_its_green_rerun_lands(self):
        self.checks(RED)
        self.assertEqual(dispatch_event.fire(None, "demo", "dispatch/x", held=True), [])
        self.assertEqual((self.disk()[-1]["state"], self.disk()[-1]["ci_head"]), ("ready", HEAD))
        self.checks([{"status": "COMPLETED", "conclusion": "SUCCESS", "name": "test"}])
        dispatch_event.fire(None, "demo", "dispatch/x", held=False)
        self.assertEqual((self.disk()[-1]["state"], "ci_head" in self.disk()[-1]), ("armed", False))
        self.popen.assert_not_called()

    def test_a_ci_line_that_never_comes_is_settled_by_the_scheduled_pass(self):
        dispatch_event.step(None, "demo", 7)
        self.assertEqual((self.disk()[-1]["state"], self.disk()[-1]["ci_head"]), ("ready", HEAD))
        self.assertNotIn("arm 7", self.hub.calls)
        self.checks(RED)
        dispatch_event.step(None, "demo", 7)
        self.assertEqual((self.disk()[-1]["kind"], self.disk()[-1]["round"], self.disk()[-1].get("ci_round")), ("fix", 2, True))


if __name__ == "__main__":
    unittest.main()
