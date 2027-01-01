"""Tests of the pr-watch stall check: running marker and step stamp, its states, one rerun per stall or silent pass."""

import clean_env  # noqa: F401  # isort: skip
import contextlib
import io
import json
import os
import plistlib
import sys
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

TESTS = Path(__file__).resolve().parent
for p in (TESTS.parent, TESTS):
    if str(p) not in sys.path:
        sys.path.insert(0, str(p))

from agent_tools import schedule_os  # noqa: E402
from schedule_fakes import FakeOS  # noqa: E402
from tasks import pr_notify, pr_service, pr_stall, service_restart  # noqa: E402
from tasks.__main__ import main  # noqa: E402
from test_pr_review import TOKEN, PullTestCase  # noqa: E402

NOW = datetime(2026, 12, 15, 12, 0, tzinfo=timezone.utc)
TASK = "llmorch pr-watch demo"


def at(minutes_ago: float) -> str:
    return (NOW - timedelta(minutes=minutes_ago)).isoformat(timespec="seconds")


def health(finished_ago=5.0, running_ago=None, pid=4242, step_ago=1):
    out = {"last_pass": {"result": "ok", "errors": [], "finished": at(finished_ago)},
           "last_ok": at(finished_ago), "errors_in_a_row": 0, "token_expires": None}
    if running_ago is not None:
        out["running"] = {"pid": pid, "started": at(running_ago),
                          **({"step_at": at(step_ago)} if step_ago is not None else {})}
    return out


BEGAN = NOW - timedelta(minutes=30, seconds=3)


class Procs:
    """Processes by pid with their start times, those Windows refuses this caller (alive reads them as gone), and the
    ends of a tree in order; by default the silent pass's python child, still running after its task's end."""

    def __init__(self, procs=None, denied=(), ends=True):
        self.procs = dict({4242: BEGAN} if procs is None else procs)
        self.denied, self.ends, self.ended = set(denied), ends, []

    def end(self, pid):
        self.ended.append(pid)
        if self.ends:
            self.procs.pop(pid, None)
        return None if self.ends else "Access is denied."

    def probes(self):
        return service_restart.Probes(lambda pid: pid in self.procs and pid not in self.denied, self.procs.get,
                                      self.end, None, lambda pid: pid in self.procs and pid in self.denied)


class Scheduler:
    def __init__(self, fail=()):
        self.calls, self.fail = [], fail

    def __call__(self, args, **kw):
        self.calls.append(args)
        return SimpleNamespace(returncode=1 if args[1] in self.fail else 0, stdout="",
                               stderr="ERROR: nope")


class StallTests(PullTestCase):

    def setUp(self):
        super().setUp()
        self.inbox = self.tmp / "inbox.json"
        pr_notify.write_inbox(self.inbox, {pr_notify.SOCKET_VAR: "pipe",
                                           pr_notify.TOKEN_VAR: "tok"}, NOW)
        self.configure(notify={"inbox_file": str(self.inbox)}, watch_task=TASK)
        self.sent = []
        patch = mock.patch.object(pr_notify, "send", lambda address, data: self.sent.append(data))
        patch.start()
        self.addCleanup(patch.stop)
        windows = mock.patch.object(pr_stall, "OS_NAME", "windows")
        windows.start()
        self.addCleanup(windows.stop)
        self.run_sched = Scheduler()

    def configure(self, **fields):
        data = json.loads(self.projects.read_text(encoding="utf-8"))
        data["projects"]["demo"].update(fields)
        self.projects.write_text(json.dumps(data), encoding="utf-8")

    def check(self, h, alive=False, procs=None, **kw):
        self.procs = procs or getattr(self, "procs", None) or Procs()
        return pr_stall.check(self.board, "demo", h, NOW, run=self.run_sched,
                              alive=lambda pid: alive, probes=self.procs.probes(), sleep=lambda s: None, **kw)

    def test_each_state_and_whether_the_task_is_touched(self):
        cases = [
            ("a recent pass", health(), False, "ok", 0),
            ("no health file", None, False, "unknown", 0),
            ("a slow pass with a live process", health(finished_ago=45, running_ago=30), True,
             "running", 0),
            ("a running marker whose process is gone", health(finished_ago=45, running_ago=30),
             False, "stalled", 2),
            ("no marker and no pass for 35 minutes", health(finished_ago=35), False, "stalled", 2),
            ("a marker over a recent pass, process gone", health(finished_ago=5, running_ago=3),
             False, "ok", 0),
            ("a live pass with no step for 25 minutes",
             health(finished_ago=45, running_ago=30, step_ago=25), True, "silent", 2),
            ("a live pass that never logged a step, started 30 minutes ago",
             health(finished_ago=45, running_ago=30, step_ago=None), True, "silent", 2),
            ("a live pass that never logged a step, started 10 minutes ago",
             health(finished_ago=45, running_ago=10, step_ago=None), True, "running", 0),
        ]
        for name, h, alive, state, calls in cases:
            with self.subTest(name):
                self.run_sched.calls.clear()
                pr_stall.state_path(self.board, "demo").unlink(missing_ok=True)
                self.assertEqual(self.check(h, alive)["state"], state)
                self.assertEqual(len(self.run_sched.calls), calls)

    def test_a_stall_is_ended_then_run_logged_and_told_once(self):
        stalled = health(finished_ago=35)
        first = self.check(stalled)
        self.assertEqual(self.run_sched.calls,
                         [["schtasks", "/End", "/TN", TASK], ["schtasks", "/Run", "/TN", TASK]])
        self.assertIn(f"ended and reran scheduled task '{TASK}'", first["problems"][0])
        self.assertEqual(len(self.sent), 1)
        self.assertIn(b"no pass has finished since", self.sent[0])
        log = pr_service.paths(self.board, "demo").log.read_text(encoding="utf-8")
        self.assertEqual([line.split(" ", 1)[1][:6] for line in log.splitlines()],
                         ["stall:", "noted:"])
        again = self.check(stalled)
        self.assertEqual((len(self.run_sched.calls), len(self.sent)), (2, 1))
        self.assertIn("was rerun for it", again["problems"][0])
        newer = self.check(health(finished_ago=50))
        self.assertEqual((len(self.run_sched.calls), len(self.sent)), (4, 2))
        self.assertIn("ended and reran", newer["problems"][0])

    def test_a_silent_pass_is_ended_then_run_once_and_told_and_the_bound_is_configurable(self):
        silent = health(finished_ago=45, running_ago=30, step_ago=25)
        first = self.check(silent, alive=True)
        self.assertEqual(self.run_sched.calls,
                         [["schtasks", "/End", "/TN", TASK], ["schtasks", "/Run", "/TN", TASK]])
        self.assertIn("(pid 4242) has logged no step for 25 minutes; ended pr-watch pid 4242", first["problems"][0])
        self.assertIn(f"and its tree; ended and reran scheduled task '{TASK}'", first["problems"][0])
        self.assertEqual(len(self.sent), 1)
        again = self.check(silent, alive=True)
        self.assertEqual((len(self.run_sched.calls), len(self.sent)), (2, 1))
        self.assertIn("was rerun for it", again["problems"][0])
        patient = self.check(silent, alive=True, silent_minutes=30)
        self.assertEqual((patient["state"], patient["problems"]), ("running", []))
        self.assertEqual(len(self.run_sched.calls), 2)

    def test_a_silent_pass_s_process_tree_is_ended_before_its_task_runs_and_one_that_will_not_end_is_named(self):
        silent = health(finished_ago=45, running_ago=30, step_ago=25)
        rerun = [["schtasks", "/End", "/TN", TASK], ["schtasks", "/Run", "/TN", TASK]]
        reran, rerun_again = "; ended and reran scheduled task", "was rerun for it"
        kept, kept_again = ("its task was not run again",
                            f"pr-watch pid 4242 could not be ended for it, so scheduled task '{TASK}' was not rerun")
        unread = (f"pr-watch pid 4242 may still run and hold the lock: scheduled task '{TASK}' was started again without "
                  "it being ended")
        cases = [
            ("its python child outlives the task's end", Procs(), [4242], rerun,
             "ended pr-watch pid 4242 (demo.health.json, began", reran, rerun_again),
            ("a child in another session Windows refuses this caller", Procs(denied={4242}), [4242], rerun,
             "ended pr-watch pid 4242 (demo.health.json, began", reran, rerun_again),
            ("another session's child whose start time cannot be read", Procs({4242: None}, denied={4242}), [], rerun,
             "Windows refuses this caller its process (another session's, such as a scheduled task's in session 0)",
             unread, unread),
            ("a pid another process took since", Procs({4242: NOW - timedelta(minutes=2)}), [], rerun,
             "another process took its pid since: nothing to end", reran, rerun_again),
            ("a child that will not end", Procs(ends=False), [4242], [],
             "could not end pr-watch pid 4242 (demo.health.json, began", kept, kept_again),
            ("another session's child that will not end", Procs(denied={4242}, ends=False), [4242], [],
             "could not end pr-watch pid 4242 (demo.health.json, began", kept, kept_again),
        ]
        for name, procs, ended, calls, text, first_words, again_words in cases:
            with self.subTest(name):
                self.run_sched.calls.clear()
                pr_stall.state_path(self.board, "demo").unlink(missing_ok=True)
                said = self.check(silent, alive=True, procs=procs)["problems"][0]
                self.assertEqual((procs.ended, self.run_sched.calls), (ended, calls))
                self.assertIn(text, said)
                self.assertIn(first_words, said)
                again = self.check(silent, alive=True, procs=procs)["problems"][0]
                self.assertEqual(self.run_sched.calls, calls)
                self.assertIn(again_words, again)
                if first_words != reran:
                    self.assertNotIn("reran", said)
                    self.assertNotIn(rerun_again, again)

    def test_a_task_that_will_not_run_is_reported_and_not_retried(self):
        self.run_sched = Scheduler(fail=("/Run",))
        out = self.check(health(finished_ago=35))
        self.assertIn("could not run scheduled task", out["problems"][0])
        self.assertIn("ERROR: nope", out["problems"][0])
        self.check(health(finished_ago=35))
        self.assertEqual(len(self.run_sched.calls), 2)

    def test_a_running_pass_is_reported_only_past_the_limit_and_never_ended(self):
        quiet = self.check(health(finished_ago=45, running_ago=30), alive=True)
        self.assertEqual((quiet["problems"], quiet["minutes"]), ([], 30))
        long = self.check(health(finished_ago=200, running_ago=120), alive=True)
        self.assertIn("a pass has run 120 minutes (pid 4242", long["problems"][0])
        self.assertEqual(self.run_sched.calls, [])

    def test_without_a_task_name_or_scheduler_nothing_is_run(self):
        self.configure(watch_task=None)
        self.assertIn("set watch_task", self.check(health(finished_ago=35))["problems"][0])
        self.configure(watch_task=" ")
        self.assertIn("watch_task takes", self.check(health(finished_ago=35))["problems"][0])
        self.assertEqual((self.run_sched.calls, self.sent), ([], []))

    def test_on_linux_and_macos_the_job_is_restarted_through_its_own_scheduler(self):
        cases = {"linux": ["systemctl", "--user", "restart", "llmorch-pr-watch-demo.service"],
                 "macos": ["launchctl", "kickstart", "-k", "gui/0/com.llmorch.llmorch-pr-watch-demo"]}
        for os_name, want in cases.items():
            with self.subTest(os_name), tempfile.TemporaryDirectory() as tmp:
                fake = FakeOS()
                fake.units["llmorch-pr-watch-demo"] = "enabled"
                agents = Path(tmp) / "Library" / "LaunchAgents"
                agents.mkdir(parents=True)
                (agents / "com.llmorch.llmorch-pr-watch-demo.plist").write_bytes(
                    plistlib.dumps({"Label": "com.llmorch.llmorch-pr-watch-demo", "ServiceDescription": TASK}))
                pr_stall.state_path(self.board, "demo").unlink(missing_ok=True)
                with mock.patch.object(pr_stall, "OS_NAME", os_name), mock.patch.object(schedule_os.shutil, "which", fake.which), \
                        mock.patch.object(schedule_os.Path, "home", return_value=Path(tmp)), \
                        mock.patch.object(schedule_os, "_uid", return_value=0):
                    got = pr_stall.check(self.board, "demo", health(finished_ago=35), NOW, run=fake)
                self.assertIn(want, fake.calls)
                self.assertIn("ended and reran", got["problems"][0])

    def test_a_process_is_alive_by_its_id(self):
        self.assertEqual([pr_stall.pid_alive(os.getpid()), pr_stall.pid_alive(2 ** 22 + 12345),
                          pr_stall.pid_alive(None), pr_stall.pid_alive(0)],
                         [True, False, False, False])

    def test_a_pass_marks_itself_running_until_it_finishes_or_dies(self):
        where = pr_service.paths(self.board, "demo")
        seen = []

        def watch(*a, **kw):
            seen.append(pr_service.read_health(where.health)["running"])
            return []
        with mock.patch.object(pr_service.pr_watch, "watch_once", watch):
            done = pr_service.run_pass(self.board, "demo", secret=TOKEN, gh=mock.Mock(token_expiry=lambda: None))
        self.assertEqual(seen[0]["pid"], os.getpid())
        self.assertNotIn("running", done)
        self.assertNotIn("running", pr_service.read_health(where.health))
        with mock.patch.object(pr_service.pr_watch, "watch_once", side_effect=MemoryError), \
                self.assertRaises(MemoryError):
            pr_service.run_pass(self.board, "demo", secret=TOKEN, gh=mock.Mock(token_expiry=lambda: None))
        self.assertEqual(pr_service.read_health(where.health)["running"]["pid"], os.getpid())

    def test_a_pass_logs_each_step_as_it_ends_and_stamps_the_marker(self):
        where = pr_service.paths(self.board, "demo")
        step, seen = "#5 waiting: read t is open", []

        def watch(*a, say, **kw):
            say([step])
            seen.append((where.log.read_text(encoding="utf-8"),
                         pr_service.read_health(where.health)["running"]))
            return [step]
        with mock.patch.object(pr_service.pr_watch, "watch_once", watch):
            pr_service.run_pass(self.board, "demo", secret=TOKEN,
                                gh=mock.Mock(token_expiry=lambda: None))
        log, running = seen[0]
        self.assertEqual([line.split(" ", 1)[1] for line in log.splitlines()], [step])
        self.assertEqual(running["step_at"], log.split(" ", 1)[0])
        lines = [line.split(" ", 1)[1] for line in
                 where.log.read_text(encoding="utf-8").splitlines()]
        self.assertEqual((lines.count(step), lines[-1]), (1, "pass ok"))

    def test_the_command_reports_the_state_and_a_running_pass_is_not_a_stale_one(self):
        silent = health(finished_ago=45, running_ago=30, step_ago=25)
        for name, h, alive, healthy, flags in (
                ("running", health(finished_ago=45, running_ago=30), True, True, []),
                ("stalled", health(finished_ago=35), False, False, []),
                ("silent", silent, True, False, []),
                ("running", silent, True, True, ["--silent-minutes", "30"])):
            with self.subTest(name, flags=flags):
                out = io.StringIO()
                with mock.patch.object(pr_service, "read_health", return_value=h), \
                        mock.patch.object(pr_stall, "pid_alive", lambda pid, a=alive: a), \
                        mock.patch.object(pr_stall, "_probes", lambda: Procs().probes()), \
                        mock.patch.object(pr_stall.subprocess, "run", self.run_sched), \
                        mock.patch("tasks.__main__.datetime") as clock, \
                        contextlib.redirect_stdout(out):
                    clock.now.return_value = NOW
                    code = main(["pr-watch-health", "--project", "demo", *flags])
                printed = json.loads(out.getvalue())
                self.assertEqual((printed["healthy"], printed["pass"]["state"], code),
                                 (healthy, name, 0 if healthy else 1))


if __name__ == "__main__":
    unittest.main()
