"""The dispatcher's cold-review fixes: the fix job's end, the event gates, the start race, the spawn, the sweep and the self-recovery."""

import clean_env  # noqa: F401  # isort: skip
import json
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from agent_tools import review  # noqa: E402
from tasks import (  # noqa: E402
    dispatch,
    dispatch_end,
    dispatch_job,
    dispatch_m68,
    dispatch_queue,
    dispatch_retry,
    dispatch_run,
    dispatch_state,
    hidden_console,
)
from tasks.dispatch_hub import HubError  # noqa: E402
from tests import dispatch_fakes  # noqa: E402
from tests.dispatch_fakes import FakeClient, FakeHub, completed, make_config, raw_pull, with_hooks  # noqa: E402
from tests.dispatch_fakes import result as result_event  # noqa: E402

HEAD = "a" * 40
RED = [{"status": "COMPLETED", "conclusion": "FAILURE"}]


def job(**kw):
    rec = dispatch_state.new_record("x", kw.pop("kind", "task"), "do x", "sonnet", "high", kw.pop("safety", False), None,
                                    kw.pop("round", 0))
    rec.update({"pr": 7, "head": HEAD, "lane": "dispatch1", "state": "draft", **kw})
    return rec


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.cfg = make_config(self.root)
        self.sent, self.said = [], []
        self.popen = mock.Mock(return_value=SimpleNamespace(pid=4242))
        for name in ("tasks.stop_writes.reason",):
            patcher = mock.patch(name, return_value=None)
            patcher.start()
            self.addCleanup(patcher.stop)

    def notify(self, key, text):
        self.sent.append(text)
        return text

    def disk(self):
        return dispatch_state.read_all(self.cfg.state_dir)


class FixJobEnd(Base):
    def test_a_fix_job_leaves_a_pull_request_that_still_holds_or_conflicts_unarmed_and_a_landed_one_unarmed(self):
        held = ["blocker a.py:1: still reads past the end"]
        for label, pull, items, state in (("held", raw_pull(), held, "held"),
                                          ("conflict", raw_pull(mergeable="CONFLICTING"), [], "held"),
                                          ("changes", raw_pull(review="CHANGES_REQUESTED"), [], "held"),
                                          ("merged", raw_pull(state="MERGED"), [], "merged"),
                                          ("clean", raw_pull(), [], "armed")):
            with self.subTest(label), mock.patch.object(dispatch_end, "held_items", return_value=items):
                hub = FakeHub(pull)
                out = dispatch_run._finish(self.cfg, hub, job(kind="fix", state="running"), HEAD)
                self.assertEqual(out["state"], state)
                self.assertEqual("arm 7" in hub.calls, state == "armed")

    def test_a_fix_job_that_ends_on_a_draft_stays_a_draft(self):
        out = dispatch_run._finish(self.cfg, FakeHub(raw_pull(draft=True)), job(kind="fix", state="running"), HEAD)
        self.assertEqual((out["state"], out["note"]), ("draft", None))


class Unreadable(Base):
    def test_an_unreadable_review_holds_the_pull_request_unarmed_and_no_review_is_not_unreadable(self):
        pull = FakeHub(raw_pull()).view(7)
        with mock.patch.object(review, "posted", return_value=[{}]), mock.patch.object(review, "project"), \
                mock.patch.object(review, "repo_at"), mock.patch.object(review, "report", side_effect=ValueError("torn")):
            with self.assertRaises(dispatch_end.ReviewUnread):
                dispatch_end.held_items(self.cfg, pull)
            hub = FakeHub(raw_pull())
            out = dispatch_end.handle(self.cfg, hub, job(state="ready"), [])
            self.assertEqual(out["state"], "held")
            self.assertNotIn("trouble", out)
            self.assertNotIn("arm 7", hub.calls)


class EventGates(Base):
    def handle(self, rec, hub=None, extra=None):
        dispatch_state.write(self.cfg.state_dir, rec)
        return dispatch.handle_pull(self.cfg, 7, self.said.append, hub or FakeHub(raw_pull(rollup=RED)), self.notify,
                                    self.popen, extra)

    def test_a_stopped_blocked_or_ended_record_gets_no_fix_job_from_an_event(self):
        for state in ("stopped", "blocked", "unfinished", "merged", "closed"):
            with self.subTest(state):
                self.handle(job(state=state, stop="wall" if state == "stopped" else None))
                self.popen.assert_not_called()
                self.assertIn("no fix job", self.said[-1])

    def test_dispatch_fix_starts_a_fix_job_for_a_stopped_job_with_a_pull_request_as_status_offers(self):
        stopped = job(state="stopped", stop="person")
        dispatch_state.write(self.cfg.state_dir, stopped)
        self.assertIn("fix 7", dispatch_retry.restart_command(self.cfg, stopped))
        dispatch.handle_pull(self.cfg, 7, self.said.append, FakeHub(raw_pull(rollup=RED)), self.notify, self.popen, asked=True)
        self.popen.assert_called_once()
        self.assertEqual(self.disk()[-1]["kind"], "fix")
        self.assertIn("started", self.said[-1])

    def test_a_fix_round_a_person_starts_is_marked_and_m68_counts_it_and_an_event_s_is_not(self):
        for name, asked, steps in (("dispatch fix", True, ["fix"]), ("an event", False, [])):
            with self.subTest(name):
                self.cfg = make_config(self.root / name)
                dispatch_state.write(self.cfg.state_dir, job(state="draft"))
                dispatch.handle_pull(self.cfg, 7, self.said.append, FakeHub(raw_pull(rollup=RED)), self.notify, self.popen, asked=asked)
                new = self.disk()[-1]
                self.assertEqual((new["kind"], bool(new.get("fix_asked"))), ("fix", asked))
                self.assertEqual([s.kind for s in dispatch_m68.record_steps("x", self.disk())], steps)

    def test_dispatch_fix_leaves_a_stopped_job_whose_pull_request_needs_nothing_stopped(self):
        dispatch_state.write(self.cfg.state_dir, job(state="stopped", stop="person"))
        dispatch.handle_pull(self.cfg, 7, self.said.append, FakeHub(raw_pull()), self.notify, self.popen, asked=True)
        self.popen.assert_not_called()
        self.assertEqual(self.disk()[-1]["state"], "stopped")
        self.assertIn("nothing to fix", self.said[-1])

    def test_a_running_fix_job_for_the_pull_request_is_not_started_twice(self):
        dispatch_state.write(self.cfg.state_dir, job(kind="fix", round=1, state="running", runner_pid=99))
        stale = job(state="armed")
        with mock.patch("agent_tools.lane_status.alive", return_value=True):
            out = dispatch_run.start_fix(self.cfg, FakeHub(raw_pull(rollup=RED)), stale, [stale], "red", self.notify,
                                         self.popen)
        self.popen.assert_not_called()
        self.assertIn("already running", out)

    def test_the_stop_switch_and_a_full_slot_table_start_no_fix_job(self):
        self.cfg = make_config(self.root, max_jobs=1)
        dispatch_state.write(self.cfg.state_dir, job(kind="task", round=0, state="running", runner_pid=99, pr=None))
        with mock.patch("agent_tools.lane_status.alive", return_value=True):
            self.handle(job(state="armed", round=1))
            self.assertIn("slots are in use", self.said[-1])
        with mock.patch("tasks.stop_writes.reason", return_value="writes are stopped"):
            self.handle(job(state="armed", round=1))
            self.assertIn("writes are stopped", self.said[-1])
        self.popen.assert_not_called()

    def test_a_safety_pull_request_gets_a_fix_round_and_is_never_armed_by_it(self):
        hub = FakeHub(raw_pull())
        out = dispatch_run.start_fix(self.cfg, hub, rec := job(safety=True, state="ready"), [rec], "red", self.notify, self.popen)
        self.assertIn("fix job 1 for #7 started", out)
        self.popen.assert_called_once()
        self.assertNotIn("arm 7", hub.calls)


class Spawn(Base):
    def test_a_spawn_that_fails_ends_the_record_blocked_and_never_leaves_it_running(self):
        rec = job(state="running", kind="fix", round=1)
        self.assertFalse(dispatch_run.launch(self.cfg, rec, mock.Mock(side_effect=OSError("no log folder"))))
        self.assertEqual((self.disk()[0]["state"], rec["runner_pid"]), ("blocked", None))
        self.assertIn("could not start", rec["note"])

    def test_a_runner_leaves_its_starters_job_object_and_falls_back_when_that_is_refused(self):
        seen = []

        def popen(*a, **kw):
            seen.append(kw["creationflags"])
            if len(seen) == 1:
                raise PermissionError("access denied")
            return SimpleNamespace(pid=5)

        with mock.patch.object(hidden_console, "os", SimpleNamespace(name="nt")), \
                mock.patch.object(hidden_console.subprocess, "CREATE_BREAKAWAY_FROM_JOB", 0x01000000, create=True), \
                mock.patch.object(hidden_console.subprocess, "CREATE_NO_WINDOW", 0x08000000, create=True), \
                mock.patch.object(hidden_console.subprocess, "CREATE_NEW_PROCESS_GROUP", 0x200, create=True):
            self.assertEqual(dispatch_run.spawn(self.cfg, job(state="running"), popen), 5)
        self.assertEqual(seen, [0x09000200, 0x08000200])


class Breakaway(Base):
    def test_the_breakaway_flag_needs_no_windows_only_constant(self):
        bare = SimpleNamespace(CREATE_NO_WINDOW=0x08000000, CREATE_NEW_PROCESS_GROUP=0x200)
        with mock.patch.object(hidden_console, "os", SimpleNamespace(name="nt")), \
                mock.patch.object(hidden_console, "subprocess", bare):
            self.assertEqual(hidden_console.flags(new_group=True, breakaway=True), 0x09000200)


class OverlapHold(Base):
    def setUp(self):
        super().setUp()
        project = SimpleNamespace(order_bound_of=lambda shared: list(shared))
        patcher = mock.patch.object(dispatch_end, "load_project", return_value=project)
        patcher.start()
        self.addCleanup(patcher.stop)

    def other(self, state, pr=8, **kw):
        rec = dispatch_state.new_record("y", "task", "do y", "sonnet", "high", False, None, 0)
        rec.update(pr=pr, state=state, head=HEAD, **kw)
        dispatch_state.write(self.cfg.state_dir, rec)
        return rec

    def test_a_fix_job_exit_holds_a_pull_request_that_shares_an_order_bound_file_with_another_open_job_pull_request(self):
        for state in ("armed", "running", "blocked", "stopped", "unverified", "failed"):
            with self.subTest(state):
                self.other(state, pr=6)
                hub = FakeHub(raw_pull(), raw_pull(number=6, branch="dispatch/y"))
                out = dispatch_run._finish(self.cfg, hub, job(kind="fix", state="running"), HEAD)
                self.assertEqual(out["state"], "held")
                self.assertIn("waits for #6", out["note"])
                self.assertIn("order-bound", out["note"])
                self.assertNotIn("arm 7", hub.calls)

    def test_another_job_pull_request_github_cannot_read_holds_it_unarmed(self):
        self.other("armed", pr=6)
        hub = FakeHub(raw_pull())
        out = dispatch_run._finish(self.cfg, hub, job(kind="fix", state="running"), HEAD)
        self.assertEqual(out["state"], "held")
        self.assertTrue(out["note"].startswith("overlap: #6 could not be read, held until it can; to let #7 go first instead, "
                                               "hold #6 for merge order: dispatch mark 6 --as held"), out["note"])
        self.assertNotIn("arm 7", hub.calls)

    def test_a_merged_closed_or_dropped_job_and_a_closed_pull_request_hold_nothing(self):
        for state, pull_state in (("merged", "OPEN"), ("closed", "OPEN"), ("dropped", "OPEN"), ("armed", "CLOSED")):
            with self.subTest(f"{state} {pull_state}"):
                self.other(state)
                hub = FakeHub(raw_pull(), raw_pull(number=8, branch="dispatch/y", state=pull_state))
                out = dispatch_run._finish(self.cfg, hub, job(kind="fix", state="running"), HEAD)
                self.assertEqual(out["state"], "armed")


class Sweep(Base):
    def test_a_blocked_stopped_or_failed_record_settles_when_its_pull_request_merges_and_a_dirty_tree_stays(self):
        tree = self.root / "tree"
        tree.mkdir()
        for state in ("blocked", "stopped", "failed", "lost"):
            rec = job(state=state, worktree=str(tree))
            dispatch.sweep(self.cfg, [rec], FakeHub(raw_pull(state="MERGED")), self.notify, self.said.append,
                           lambda cmd, **kw: completed(""))
            self.assertEqual(rec["state"], "merged", state)
        calls = []
        rec = job(state="stopped", worktree=str(tree))
        dispatch.sweep(self.cfg, [rec], FakeHub(raw_pull(state="CLOSED")), self.notify, self.said.append,
                       lambda cmd, **kw: calls.append(cmd) or completed(" M a.py" if "status" in cmd else ""))
        self.assertEqual(rec["state"], "closed")
        self.assertTrue(all("remove" not in c for c in calls))
        self.assertIn("uncommitted work", self.said[-1])

    def test_a_merged_record_swept_with_no_notify_sends_its_landed_line_once_at_the_next_notifying_sweep(self):
        rec = job(state="armed", worktree=None)
        hub = FakeHub(raw_pull(state="MERGED"))
        for notify in (None, self.notify, self.notify):
            dispatch.sweep(self.cfg, [rec], hub, notify, self.said.append, lambda cmd, **kw: completed(""))
        self.assertEqual(rec["state"], "merged")
        self.assertEqual([t for t in self.sent if "drop its line from the roadmap" in t], ["x #7 merged: drop its line from the roadmap"])
        self.assertNotIn("undisposed", rec)

    def test_a_roadmap_item_swept_with_no_notify_is_settled_once_and_its_line_sent_later(self):
        rec = job(state="armed", worktree=None)
        hub = FakeHub(raw_pull(state="MERGED"))

        def settle(cfg, record, state, **kw):
            record["settled"] = "its roadmap item k is done at abc"
            return record["settled"]
        with mock.patch("tasks.dispatch_retry.dispatch_source.settle", side_effect=settle) as settled:
            for notify in (None, self.notify, self.notify):
                dispatch.sweep(self.cfg, [rec], hub, notify, self.said.append, lambda cmd, **kw: completed(""))
        self.assertEqual(settled.call_count, 1)
        self.assertEqual(self.sent, ["x #7 merged: its roadmap item k is done at abc"])

    def test_a_worktree_a_running_round_uses_is_not_removed_when_the_older_record_settles(self):
        tree = self.root / "shared"
        tree.mkdir()
        for name, newer, removed in (("running", "running", False), ("ended", "blocked", True)):
            with self.subTest(name):
                calls = []
                old = job(state="blocked", worktree=str(tree), round=0)
                records = [old, job(kind="fix", state=newer, worktree=str(tree), round=1, pr=8)]
                dispatch.sweep(self.cfg, records, FakeHub(raw_pull(state="CLOSED"), raw_pull(number=8)), self.notify,
                               self.said.append, lambda cmd, calls=calls, **kw: calls.append(cmd) or completed(""))
                self.assertEqual(old["state"], "closed")
                self.assertEqual(any("remove" in c for c in calls), removed)

    def test_a_worktree_git_no_longer_knows_counts_as_removed(self):
        tree = self.root / "tree"
        tree.mkdir()
        rec = job(state="armed", worktree=str(tree))
        dispatch.sweep(self.cfg, [rec], FakeHub(raw_pull(state="MERGED")), self.notify, self.said.append,
                       lambda cmd, **kw: completed("", 128, f"fatal: '{tree}' is not a working tree") if "remove" in cmd
                       else completed(""))
        self.assertEqual(rec["state"], "merged")
        self.assertEqual(self.said, [])


    def test_a_record_the_end_check_marked_merged_is_disposed_once_by_the_next_sweep_with_no_pull_request_read(self):
        tree = self.root / "tree"
        tree.mkdir()
        rec = job(state="armed", kind="fix", worktree=str(tree))
        dispatch_end.update(self.cfg.state_dir, rec, {"state": "merged", "note": None})
        calls = []
        for _ in range(2):
            dispatch.sweep(self.cfg, [rec], None, self.notify, self.said.append,
                           lambda cmd, **kw: calls.append(cmd) or completed(""))
        self.assertEqual(calls[-1][-3:], ["remove", "--force", str(tree)])
        self.assertEqual(sum("remove" in c for c in calls), 1)
        self.assertEqual((rec["state"], "undisposed" in rec), ("merged", False))
        self.assertEqual(len(self.sent), 1)
        self.assertIn("drop its line from the roadmap", self.sent[0])


class Plan(Base):
    def test_a_task_round_and_its_fix_round_count_as_one_open_pull_request(self):
        records = [job(state="armed", round=0), job(kind="fix", round=1, state="held")]
        item = dispatch_queue.Item("y", "do y", "sonnet", "low", False, None, 1)
        entries, _ = dispatch_queue.plan([item], records, 4, 2, None, 0.0, lambda r: True)
        self.assertIsNone(entries[0].blocker)


class Recheck(Base):
    def test_a_branch_that_moved_after_an_unverified_end_is_blocked_not_adopted(self):
        rec = job(state="unverified", head=HEAD)
        hub = FakeHub(raw_pull(draft=True, head="b" * 40))
        dispatch_state.write(self.cfg.state_dir, rec)
        dispatch_run.recheck(self.cfg, hub, rec, [rec], [], self.notify, self.popen)
        self.assertEqual(rec["state"], "blocked")
        self.assertIn("moved", rec["note"])

    def test_the_head_an_unverified_task_ends_with_is_the_jobs_last_push(self):
        out = dispatch_run._finish(self.cfg, mock.Mock(for_branch=mock.Mock(side_effect=HubError("down"))),
                                   job(state="running"), HEAD)
        self.assertEqual((out["state"], out["head"]), ("unverified", HEAD))


class Pushed(Base):
    def test_the_pushed_head_is_the_remote_branch_after_a_fetch_not_the_local_head(self):
        calls = []

        def run(cmd, **kw):
            calls.append(cmd)
            return completed("b" * 40 + "\n" if "origin/dispatch/x" in cmd else "c" * 40 + "\n")

        self.assertEqual(dispatch_run._pushed(self.root, "dispatch/x", run), "b" * 40)
        self.assertIn("fetch", calls[0])


class Lock(Base):
    def test_the_start_lock_file_is_never_deleted_so_no_next_holder_loses_it(self):
        state = self.root / "s"
        with dispatch_state.start_lock(state):
            pass
        with dispatch_state.start_lock(state):
            self.assertTrue((state / "start.lock").exists())
        self.assertEqual((state / "start.lock").read_bytes(), b"")


class Capped(Base):
    def test_a_client_that_stops_at_its_own_cost_cap_is_a_cost_stop_not_a_failed_fault(self):
        log = self.root / "c.log"
        log.write_text(json.dumps({"type": "result", "subtype": "error_max_budget_usd", "is_error": True}) + "\n",
                       encoding="utf-8")
        self.assertTrue(dispatch_job.capped(self.cfg, log))
        log.write_text(json.dumps(result_event()) + "\n", encoding="utf-8")
        self.assertFalse(dispatch_job.capped(self.cfg, log))

    def test_run_job_records_the_cap_as_stopped_cost(self):
        cfg = make_config(self.root)
        cfg.repo.mkdir(parents=True)
        rec = dispatch_state.new_record("x", "task", "do x", "sonnet", "high", False, None)
        rec["lane"] = "dispatch1"
        event = {"type": "result", "subtype": "error_max_budget_usd", "is_error": True, "total_cost_usd": 2.0}

        def git(args, **kw):
            if "add" in args:
                Path(args[args.index("add") + 3]).mkdir(parents=True, exist_ok=True)
            return completed("")

        with mock.patch("tasks.dispatch_job.footer", return_value="You are dispatch1.\n\nTask: x"):
            out = dispatch_run.run_job(cfg, mock.Mock(), rec, FakeHub(), self.notify, run=with_hooks(git, cfg.repo / "hooks"),
                                       popen=lambda *a, **k: FakeClient([event], 1))
        self.assertEqual((out["state"], out["stop"]), ("stopped", "cost"))


class Recover(Base):
    def retry(self, records, ahead=0, free=lambda: 64.0):
        for r in records:
            dispatch_state.write(self.cfg.state_dir, r)
        dispatch_retry.retry_all(self.cfg, FakeHub(raw_pull()), records, self.notify, self.said.append, self.popen,
                                 lambda cmd, **kw: completed(f"{ahead}\n" if "rev-list" in cmd else ""), free)
        return self.disk()

    def test_a_retry_counts_only_when_the_faulted_record_is_itself_the_retry(self):
        for retry, blocked in ((None, False), ("reuse", False), ("fresh", True), ("resume", True)):
            with self.subTest(retry):
                self.assertEqual(dispatch_retry.retried([], job(state="failed", retry=retry, pr=None)), blocked)

    def test_a_retry_resets_no_branch_whose_commits_git_cannot_count(self):
        cases = (("ahead", (0, "2\n"), 0, ("task", "resume")), ("level", (0, "0\n"), 0, ("task", "fresh")),
                 ("no branch", (128, ""), 1, ("task", "fresh")), ("unreadable", (128, ""), 0, None))
        for name, (code, out), branch, want in cases:
            with self.subTest(name):
                def run(cmd, code=code, out=out, branch=branch, **kw):
                    return completed(out, code, "fatal: bad object") if "rev-list" in cmd else completed("", branch)
                rec = job(state="failed", pr=None)
                if want:
                    self.assertEqual(dispatch_retry.how(self.cfg, rec, run), want)
                else:
                    with self.assertRaisesRegex(dispatch_job.JobError, "could not count the commits"):
                        dispatch_retry.how(self.cfg, rec, run)

    def test_a_fix_job_that_fails_after_a_retried_task_still_gets_its_one_retry(self):
        recs = self.retry([job(round=0, retry="fresh", state="merged"), job(kind="fix", round=1, state="failed")], ahead=2)
        self.assertEqual(recs[-1]["retry"], "resume")
        self.assertEqual(recs[-1]["kind"], "fix")

    def test_a_lost_fix_job_restarts_by_itself_at_the_next_event_for_its_pull_request(self):
        rec = job(kind="fix", round=1, state="running", runner_pid=99)
        dispatch_state.write(self.cfg.state_dir, rec)
        with mock.patch("agent_tools.lane_status.alive", return_value=False), \
                mock.patch.object(dispatch_retry, "_ahead", return_value=True):
            dispatch.handle_pull(self.cfg, 7, self.said.append, FakeHub(raw_pull()), self.notify, self.popen)
        recs = self.disk()
        self.assertEqual([(r["state"], r["retry"]) for r in recs], [("lost", None), ("running", "resume")])
        self.assertEqual(recs[1]["kind"], "fix")
        self.popen.assert_called_once()

    def test_an_event_under_the_fill_hold_starts_no_retry_round_and_runs_as_before_with_no_hold(self):
        dispatch_state.write(self.cfg.state_dir, job(kind="fix", round=1, state="running", runner_pid=99))
        with mock.patch("agent_tools.lane_status.alive", return_value=False), \
                mock.patch.object(dispatch_retry, "_ahead", return_value=True):
            with mock.patch("tasks.dispatch_hold.fill_paused", return_value="held by the project: release"):
                dispatch.handle_pull(self.cfg, 7, self.said.append, FakeHub(raw_pull()), self.notify, self.popen)
            self.popen.assert_not_called()
            self.assertEqual([r["state"] for r in self.disk()], ["lost"])
            self.assertIn("#7: no retry: held by the project: release", self.said)
            with mock.patch("tasks.dispatch_hold.fill_paused", return_value=None):
                dispatch.handle_pull(self.cfg, 7, self.said.append, FakeHub(raw_pull()), self.notify, self.popen)
        self.assertEqual([(r["state"], r["retry"]) for r in self.disk()], [("lost", None), ("running", "resume")])
        self.popen.assert_called_once()

    def test_a_merged_or_closed_pull_request_settles_its_lost_job_at_an_event_under_the_fill_hold_and_starts_nothing(self):
        for pull_state, want in (("MERGED", "merged"), ("CLOSED", "closed")):
            with self.subTest(pull_state):
                dispatch_state.write(self.cfg.state_dir, job(state="lost", worktree=None))
                with mock.patch("tasks.dispatch_hold.fill_paused", return_value="held by the project: release"), \
                        mock.patch("tasks.dispatch_retry.dispatch_source.settle", return_value=""):
                    dispatch.handle_pull(self.cfg, 7, self.said.append, FakeHub(raw_pull(state=pull_state)), self.notify, self.popen)
                self.assertEqual([r["state"] for r in self.disk()], [want])
                self.popen.assert_not_called()
                self.assertNotIn("#7: no retry: held by the project: release", self.said)

    def test_dispatch_fix_by_hand_recovers_a_lost_job_under_the_fill_hold(self):
        dispatch_state.write(self.cfg.state_dir, job(kind="fix", round=1, state="running", runner_pid=99))
        with mock.patch("agent_tools.lane_status.alive", return_value=False), \
                mock.patch.object(dispatch_retry, "_ahead", return_value=True), \
                mock.patch("tasks.dispatch_hold.fill_paused", return_value="held by the project: release"):
            dispatch.handle_pull(self.cfg, 7, self.said.append, FakeHub(raw_pull()), self.notify, self.popen, asked=True)
        self.assertEqual([(r["state"], r["retry"]) for r in self.disk()], [("lost", None), ("running", "resume")])
        self.popen.assert_called_once()

    def test_a_job_blocked_on_a_transient_cause_retries_once_and_then_stays_blocked(self):
        first = self.retry([job(state="blocked", transient=True, pr=None, head=None)])
        self.assertEqual([(r["state"], r["retry"]) for r in first], [("blocked", None), ("running", "fresh")])
        second = job(state="blocked", transient=True, pr=None, head=None, round=1, retry="fresh")
        self.popen.reset_mock()
        recs = self.retry([first[0], second])
        self.popen.assert_not_called()
        self.assertIn("again after one retry", recs[-1]["note"])

    def test_a_job_blocked_for_a_cause_that_does_not_pass_is_not_retried(self):
        self.retry([job(state="blocked", pr=None, head=None, note="no pull request for the branch")])
        self.popen.assert_not_called()

    def test_a_retry_waits_for_the_free_memory_floor(self):
        self.cfg = make_config(self.root, min_free_gb=8.0)
        self.retry([job(state="lost", pr=None, head=None)], free=lambda: 2.0)
        self.popen.assert_not_called()
        self.assertIn("free memory", self.said[-1])

    def test_a_runner_that_finds_memory_under_the_floor_ends_blocked_transient(self):
        cfg = make_config(self.root, min_free_gb=8.0)
        rec = dispatch_state.new_record("x", "task", "do x", "sonnet", "high", False, None)
        with mock.patch("tasks.dispatch_job.free_gb", return_value=1.0):
            out = dispatch_run.run_job(cfg, mock.Mock(), rec, FakeHub(), self.notify, run=lambda *a, **k: completed(""))
        self.assertEqual((out["state"], out["transient"]), ("blocked", True))

    def test_a_worktree_git_forgot_does_not_stop_a_retry_that_removes_nothing(self):
        tree = self.root / "gone"
        tree.mkdir()

        def run(cmd, **kw):
            return completed("", 128, "fatal: is not a working tree") if "remove" in cmd else completed("")
        dispatch_job.remove_worktree(self.cfg, {"worktree": str(tree)}, run)

    def test_a_status_git_cannot_read_is_dirty_and_the_worktree_stays(self):
        tree = self.root / "kept"
        tree.mkdir()
        for name, code, out, dirty in (("failed", 128, "", True), ("clean", 0, "", False), ("changed", 0, " M a.py\n", True)):
            with self.subTest(name):
                calls = []

                def run(cmd, calls=calls, out=out, code=code, **kw):
                    calls.append(cmd)
                    if "status" in cmd:
                        return completed(out, code, "fatal: index file corrupt" if code else "")
                    return completed(str(tree) if "rev-parse" in cmd else "")
                self.assertEqual(dispatch_job.dirty(tree, run), dirty)
                if dirty:
                    with self.assertRaises(dispatch_job.JobError):
                        dispatch_job.remove_worktree(self.cfg, {"worktree": str(tree)}, run)
                    self.assertFalse([c for c in calls if "remove" in c])


class DryRun(Base):
    def test_a_dry_fill_writes_no_record_and_removes_no_worktree(self):
        rec = job(state="running", runner_pid=99, pr=None)
        dispatch_state.write(self.cfg.state_dir, rec)
        with mock.patch("agent_tools.lane_status.alive", return_value=False), \
                mock.patch("tasks.dispatch.lines_of", return_value=[]):
            dispatch.fill(self.cfg, self.said.append, True, run=lambda *a, **k: completed(""), free=lambda: 64.0,
                          hub=FakeHub(raw_pull(state="MERGED")))
        self.assertEqual(self.disk()[0]["state"], "running")


class Resumed(Base):
    def test_a_resumed_tree_that_still_holds_work_stays_locked_at_a_pull_request(self):
        tree = self.root / "kept"
        tree.mkdir()
        calls = []

        def run(cmd, **kw):
            calls.append(cmd)
            return completed(" M a.py" if "status" in cmd else (HEAD + "\n" if "rev-parse" in cmd else ""))

        rec = dispatch_state.new_record("x", "task", "do x", "sonnet", "high", False, None, 1)
        rec.update(retry="reuse", prev_worktree=str(tree), lane="dispatch1")
        with mock.patch("tasks.dispatch_job.footer", return_value="You are dispatch1.\n\nTask: x"), \
                mock.patch("tasks.dispatch_env.build", return_value=SimpleNamespace(settings=None, mcp=None, deny=None, hooks=None)):
            dispatch_run.run_job(make_config(self.root), mock.Mock(), rec, FakeHub(raw_pull(draft=True, branch="dispatch/x")),
                                 self.notify, run=run, popen=lambda *a, **k: FakeClient([result_event()], 0))
        self.assertTrue(all("unlock" not in c for c in calls))


def setUpModule():
    dispatch_fakes.unguarded()


if __name__ == "__main__":
    unittest.main()
