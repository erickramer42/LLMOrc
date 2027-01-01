"""The gh-webhook supervisor (ADR-0085): one locked instance, a secret kept across restarts, backoff and a log line per start and exit, the schtasks commands, and the health problem for a forwarder down more than 15 minutes; processes are fakes."""

import clean_env  # noqa: F401  # isort: skip
import contextlib
import io
import json
import os
import subprocess
import sys
import types
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest import mock
from xml.etree import ElementTree as ET

TESTS = Path(__file__).resolve().parent
for p in (TESTS.parent, TESTS):
    if str(p) not in sys.path:
        sys.path.insert(0, str(p))

from tasks import __main__ as cli  # noqa: E402
from tasks import gh_webhook_service as svc  # noqa: E402
from tasks import pr_ci, pr_notify, pr_service  # noqa: E402
from tasks.board import TaskError  # noqa: E402
from tasks.pr_github import GitHub  # noqa: E402
from test_main_ci import MainCiTestCase, run  # noqa: E402

T0 = datetime(2026, 12, 12, 12, 0, tzinfo=timezone.utc)


def run_green(rid):
    return run(rid, "a" * 40, 1)


class Proc:
    def __init__(self, pid):
        self.pid, self.code, self.ended = pid, None, []

    def poll(self):
        return self.code

    def terminate(self):
        self.ended.append("terminate")
        self.code = -15

    def wait(self, timeout=None):
        return self.code

    def kill(self):
        self.ended.append("kill")


class Fakes:
    """A clock and a popen whose children write a line and exit when told."""

    def __init__(self):
        self.now, self.procs, self.fail, self.said = T0, {}, {}, {}

    def clock(self):
        return self.now

    def popen(self, argv, env, stdout, **kw):
        name = svc.LISTENER if "gh-webhook" in argv else svc.FORWARDER
        if self.fail.get(name):
            raise OSError(2, "no such file")
        proc = Proc(len(self.procs) + 100)
        self.procs.setdefault(name, []).append(proc)
        stdout.write(self.said.get(name, "").encode("utf-8"))
        return proc

    def last(self, name):
        return self.procs[name][-1]


class Shell:
    """The supervisor's gh, process list and kill calls: hooks as the repository lists them, rows as the process list shows them."""

    def __init__(self):
        self.hooks, self.rows, self.calls, self.fail = [], "", [], set()

    def __call__(self, argv, **kw):
        self.calls.append(argv)
        out = subprocess.CompletedProcess(argv, 0, "", "")
        if argv[1:2] == ["api"] and "DELETE" in argv:
            out.returncode = 1 if "delete" in self.fail else 0
            out.stderr = "HTTP 403" if out.returncode else ""
        elif argv[1:2] == ["api"]:
            out.returncode = 1 if "list" in self.fail else 0
            out.stdout, out.stderr = (json.dumps(self.hooks), "") if not out.returncode else ("", "HTTP 401")
        elif argv[0] in ("ps", "powershell"):
            out.stdout = self.rows
        return out

    def deleted(self):
        return [a[-1] for a in self.calls if "DELETE" in a]

    def ended(self):
        return [a[-1] for a in self.calls if a[0] in ("taskkill", "kill")]


def hook(ident, name="cli", url="https://webhook-forwarder.github.com/hook/abc"):
    return {"id": ident, "name": name, "config": {"url": url}}


class ServiceCase(MainCiTestCase):

    def setUp(self):
        super().setUp()
        self.fakes = Fakes()
        self.key = "k" * 64
        kids = svc.children(self.board, "demo", "o/demo", 8775, self.key, "gh")
        self.sh = Shell()
        self.sup = svc.Supervisor(kids, svc.state_path(self.board, "demo"), svc.log_path(self.board, "demo"),
                                  [self.key], self.fakes.popen, self.fakes.clock, run=self.sh)

    def tick(self, seconds=0):
        self.fakes.now += timedelta(seconds=seconds)
        self.sup.step()

    def log(self):
        where = svc.log_path(self.board, "demo")
        return where.read_text(encoding="utf-8").splitlines() if where.is_file() else []

    def state(self):
        return json.loads(svc.state_path(self.board, "demo").read_text(encoding="utf-8"))


class SecretTests(ServiceCase):

    def test_the_secret_is_made_once_and_reused_by_a_restart(self):
        where = svc.secret_path(self.board, "demo")
        first = svc.secret(where)
        self.assertEqual((len(first), svc.secret(where)), (64, first))
        self.assertEqual(where.parent, self.board.dir.parent / "pr_watch")

    def test_the_listener_and_the_forwarder_sign_with_the_same_stored_secret(self):
        seen = []
        for _ in range(2):
            with mock.patch.object(svc.Supervisor, "run", lambda s: seen.append(s.children)), \
                    mock.patch.object(svc.shutil, "which", return_value="gh"), \
                    contextlib.redirect_stdout(io.StringIO()):
                self.assertEqual(svc.serve(self.board, "demo", 9001), 0)
        key = svc.secret(svc.secret_path(self.board, "demo"))
        for kids in seen:
            listener, forwarder = kids
            self.assertEqual(listener.env["GH_WEBHOOK_SECRET"], key)
            self.assertEqual(listener.argv[-4:], ["--project", "demo", "--port", "9001"])
            self.assertIn(f"--secret={key}", forwarder.argv)
            self.assertIn("--repo=o/demo", forwarder.argv)
            self.assertIn("--url=http://127.0.0.1:9001/", forwarder.argv)
            self.assertIn("--events=workflow_run,check_suite,pull_request,pull_request_review,push", forwarder.argv)


class LockTests(ServiceCase):

    def test_a_second_copy_exits_at_once_and_starts_nothing(self):
        out = io.StringIO()
        with pr_service.lock(svc._file(self.board, "demo", "webhook_service.lock")), \
                mock.patch.object(svc.Supervisor, "run") as run, mock.patch.object(svc.shutil, "which", return_value="gh"), \
                contextlib.redirect_stdout(out):
            self.assertEqual(svc.serve(self.board, "demo", 9001), 0)
        run.assert_not_called()
        self.assertIn("another pass holds demo.webhook_service.lock", json.loads(out.getvalue())["skipped"])

    def serve_once(self, ran, start):
        out = io.StringIO()
        with mock.patch.object(svc.Supervisor, "run", return_value=ran), mock.patch.object(svc.shutil, "which", return_value="gh"), \
                mock.patch.object(svc.dispatch_detach, "start", start), contextlib.redirect_stdout(out):
            self.assertEqual(svc.serve(self.board, "demo", 9001), 0)
        return out.getvalue()

    def test_a_stop_on_changed_code_starts_one_detached_successor_after_the_lock_is_free(self):
        lock = svc._file(self.board, "demo", "webhook_service.lock")
        seen = []

        def start(argv, log, cwd, env, flags, fallback):
            with pr_service.lock(lock):
                seen.append((argv, cwd, flags, fallback))
            return 4242

        self.serve_once(True, start)
        self.assertEqual(len(seen), 1)
        argv, cwd, flags, fallback = seen[0]
        self.assertEqual((argv, cwd), (svc.service_argv("demo", 9001), str(svc.REPO)))
        self.assertEqual(flags, svc.hidden_console.flags(new_group=True, breakaway=True))
        self.assertEqual(fallback, svc.hidden_console.flags(new_group=True))
        self.assertIn("started successor pid 4242", svc.log_path(self.board, "demo").read_text(encoding="utf-8"))

    def test_the_successor_holds_the_lock_so_a_second_start_is_refused_and_starts_no_successor(self):
        lock = svc._file(self.board, "demo", "webhook_service.lock")
        held = contextlib.ExitStack()
        calls = []

        def start(*args):
            calls.append(args)
            held.enter_context(pr_service.lock(lock))
            return 4242

        with held:
            self.serve_once(True, start)
            second = mock.Mock(side_effect=AssertionError("a refused start started a successor"))
            said = self.serve_once(True, second)
        self.assertEqual(len(calls), 1)
        self.assertIn("another pass holds demo.webhook_service.lock", json.loads(said)["skipped"])

    def test_an_interrupt_or_a_failed_start_starts_no_successor_or_leaves_it_to_the_repeating_task(self):
        never = mock.Mock(side_effect=AssertionError("started a successor"))
        self.serve_once(False, never)
        never.assert_not_called()
        self.serve_once(True, mock.Mock(side_effect=OSError("no pid")))
        self.assertIn("successor start failed, the repeating task starts it: no pid",
                      svc.log_path(self.board, "demo").read_text(encoding="utf-8"))

    def test_without_gh_it_says_how_to_install_it(self):
        out = io.StringIO()
        with mock.patch.object(svc.shutil, "which", return_value=None), contextlib.redirect_stdout(out):
            self.assertEqual(svc.command(self.board, "demo", 9001, False, False), 1)
        self.assertIn("gh extension install cli/gh-webhook", json.loads(out.getvalue())["error"])


class SuperviseTests(ServiceCase):

    def test_both_start_and_each_start_is_logged(self):
        self.tick()
        self.assertEqual([x.split(" ", 1)[1] for x in self.log()], ["start listener pid 100", "start forwarder pid 101"])
        self.assertEqual({k: v["state"] for k, v in self.state()["children"].items()}, {"listener": "up", "forwarder": "up"})

    def test_an_exit_is_logged_with_its_last_line_and_the_child_restarts_after_the_delay(self):
        self.fakes.said[svc.FORWARDER] = "error: HTTP 401\n"
        self.tick()
        self.fakes.last(svc.FORWARDER).code = 1
        self.tick(3)
        self.assertIn("exit forwarder code 1 after 3s; restart in 5s: error: HTTP 401", self.log()[-1])
        self.assertEqual(len(self.fakes.procs[svc.FORWARDER]), 1)
        self.tick(4)
        self.assertEqual(len(self.fakes.procs[svc.FORWARDER]), 1)
        self.tick(1)
        self.assertEqual(len(self.fakes.procs[svc.FORWARDER]), 2)
        self.assertEqual(len(self.fakes.procs[svc.LISTENER]), 1)

    def test_an_exit_logs_every_line_before_the_usage_text_and_names_the_fix_for_a_stale_hook(self):
        self.fakes.said[svc.FORWARDER] = (
            "Error: error creating webhook: HTTP 422: Validation Failed (https://api.github.com/repos/o/demo/hooks)\n"
            "Hook already exists on this repository\nUsage:\n  forward --events=<types> [--url=<url>] [flags]\n\n"
            "Flags:\n  -U, --url string           Address of the local server to receive events.\n\n")
        self.tick()
        self.fakes.last(svc.FORWARDER).code = 1
        self.tick(1)
        exit_line = [x for x in self.log() if "exit forwarder" in x][-1]
        self.assertIn("restart in 5s: Error: error creating webhook: HTTP 422: Validation Failed "
                      "(https://api.github.com/repos/o/demo/hooks) | Hook already exists on this repository (a stale cli hook",
                      exit_line)
        self.assertIn("gh api -X DELETE repos/o/demo/hooks/<id>", exit_line)
        self.assertNotIn("--url string", exit_line)

    def exits(self, said="Hook already exists on this repository\n"):
        self.fakes.said[svc.FORWARDER] = said
        self.tick()
        self.fakes.last(svc.FORWARDER).code = 1
        self.tick(1)

    def test_a_422_deletes_the_repos_own_stale_cli_hook_then_restarts_the_forwarder_at_once(self):
        self.sh.hooks = [hook(7), hook(8, "web"), hook(9, url="https://example.com/hook"),
                         hook(10, url="https://webhook-forwarder.github.com.evil.test/x"),
                         hook(11, url="https://other.github.com/hook"), hook("12")]
        self.exits()
        self.assertEqual(self.sh.deleted(), ["repos/o/demo/hooks/7"])
        self.assertEqual(len(self.fakes.procs[svc.FORWARDER]), 2)
        said = self.log()[-3:]
        self.assertIn("exit forwarder", said[0])
        self.assertIn("deleted stale cli hook 7 on o/demo; restart forwarder now", said[1])
        self.assertIn("start forwarder", said[2])

    def test_no_hook_but_the_stale_cli_one_is_deleted_and_the_forwarder_waits_its_backoff(self):
        self.sh.hooks = [hook(8, "web"), hook(9, url="https://example.com/hook"), hook(10, "cli", "")]
        self.exits()
        self.assertEqual(self.sh.deleted(), [])
        self.assertIn("no stale cli hook on o/demo to delete", self.log()[-1])
        self.tick()
        self.assertEqual(len(self.fakes.procs[svc.FORWARDER]), 1)
        self.tick(5)
        self.assertEqual(len(self.fakes.procs[svc.FORWARDER]), 2)

    def test_a_failed_list_or_delete_is_logged_and_retried_at_the_backoff(self):
        for failing in ("list", "delete"):
            self.sh.hooks, self.sh.fail = [hook(7)], {failing}
            self.exits()
            before = len(self.fakes.procs[svc.FORWARDER])
            self.assertIn("delete of the stale cli hook on o/demo failed, retried at the backoff: HTTP", self.log()[-1])
            self.tick()
            self.assertEqual(len(self.fakes.procs[svc.FORWARDER]), before)
            self.tick(300)
            self.assertEqual(len(self.fakes.procs[svc.FORWARDER]), before + 1)

    def test_another_exit_never_touches_a_hook(self):
        self.sh.hooks = [hook(7)]
        self.exits("error: HTTP 401\n")
        self.assertEqual(self.sh.calls, [])

    def test_a_stopped_write_switch_keeps_the_hook(self):
        self.sh.hooks = [hook(7)]
        with mock.patch.object(svc.stop_writes, "check", side_effect=svc.stop_writes.WritesStopped("stopped")):
            self.exits()
        self.assertEqual(self.sh.calls, [])
        self.assertIn("failed, retried at the backoff: stopped", self.log()[-1])

    def test_the_start_ends_each_forward_process_for_its_own_repo_and_no_other(self):
        self.sh.rows = "\n".join([
            "4100 C:/gh/gh-webhook.exe forward --events=push --repo=o/demo --url=http://127.0.0.1:8775/ --secret=zzz",
            "4101 gh webhook forward --events=push --repo=o/other --url=http://127.0.0.1:8776/",
            "4102 gh webhook forward --events=push --repo=o/demo-two --url=http://127.0.0.1:8777/",
            "4103 python run_tasks.py gh-webhook --project demo --port 8775",
            "4104 gh webhook forward --events=push --repo=O/Demo --url=http://127.0.0.1:8778/",
            f"{os.getpid()} gh webhook forward --repo=o/demo"])
        self.sup.run(sleep=mock.Mock(side_effect=KeyboardInterrupt))
        self.assertEqual(self.sh.ended(), ["4100", "4104"])
        self.assertEqual(len([x for x in self.log() if "orphan forwarder pid" in x]), 2)
        self.assertNotIn("zzz", "\n".join(self.log()))

    def test_the_delay_doubles_to_a_cap_and_a_steady_run_resets_it(self):
        delays = []
        self.tick()
        for _ in range(8):
            self.fakes.last(svc.FORWARDER).code = 1
            self.tick(1)
            delays.append(int(self.log()[-1].split("restart in ")[1].split("s")[0]))
            self.tick(delays[-1])
        self.assertEqual(delays, [5, 10, 20, 40, 80, 160, 300, 300])
        self.tick(svc.STEADY)
        self.fakes.last(svc.FORWARDER).code = 0
        self.tick()
        self.assertIn("restart in 5s", self.log()[-1])

    def test_a_program_that_cannot_start_is_logged_and_retried(self):
        self.fakes.fail[svc.FORWARDER] = True
        self.tick()
        self.assertIn("start forwarder failed: [Errno 2] no such file; restart in 5s", self.log()[-1])
        self.fakes.fail[svc.FORWARDER] = False
        self.tick(5)
        self.assertEqual(len(self.fakes.procs[svc.FORWARDER]), 1)

    def test_the_secret_never_reaches_the_log(self):
        self.fakes.said[svc.FORWARDER] = f"bad secret {self.key}\n"
        self.tick()
        self.fakes.last(svc.FORWARDER).code = 1
        self.tick(1)
        self.assertNotIn(self.key, "\n".join(self.log()))
        self.assertIn("bad secret [secret]", self.log()[-1])

    def test_a_clean_stop_ends_the_children_and_removes_the_state(self):
        self.tick()
        self.sup.run(sleep=mock.Mock(side_effect=KeyboardInterrupt))
        self.assertEqual([self.fakes.last(n).ended for n in (svc.LISTENER, svc.FORWARDER)], [["terminate"]] * 2)
        self.assertFalse(svc.state_path(self.board, "demo").exists())

    def test_each_started_child_is_assigned_to_the_job_including_a_restart(self):
        seen = []
        self.sup.job = seen.append
        self.tick()
        self.fakes.last(svc.FORWARDER).code = 1
        self.tick(1)
        self.tick(5)
        self.assertEqual(seen, [self.fakes.procs[svc.LISTENER][0], self.fakes.procs[svc.FORWARDER][0],
                                self.fakes.procs[svc.FORWARDER][1]])

    def test_a_failed_assign_is_logged_and_the_child_still_runs(self):
        self.sup.job = mock.Mock(side_effect=OSError(5, "access denied"))
        self.tick()
        self.assertEqual({k: v["state"] for k, v in self.state()["children"].items()}, {"listener": "up", "forwarder": "up"})
        self.assertIn("job assign listener failed, it outlives a killed service", "\n".join(self.log()))
        self.assertIsNone(self.fakes.last(svc.LISTENER).poll())

    def test_the_job_is_made_only_on_windows_and_a_failure_to_make_it_leaves_none(self):
        with mock.patch.object(svc, "WINDOWS", False):
            self.assertIsNone(svc._job())
        with mock.patch.object(svc, "WINDOWS", True), mock.patch("tasks.job_object.KillOnClose", side_effect=OSError(5, "no")):
            self.assertIsNone(svc._job())

    def test_the_job_lets_a_breakaway_start_leave_so_a_restart_spares_the_dispatch_runners(self):
        with mock.patch.object(svc, "WINDOWS", True), mock.patch("tasks.job_object.KillOnClose") as job:
            self.assertIs(svc._job(), job.return_value.assign)
        job.assert_called_once_with(breakaway=True)


class RestartTests(ServiceCase):

    def setUp(self):
        super().setUp()
        self.repo = self.tmp / "r"
        (self.repo / "tasks").mkdir(parents=True)
        self.file = self.repo / "tasks" / "a.py"
        self.file.write_text("x", encoding="utf-8")
        self.touch(T0)
        self.busy = self.tmp / "busy"
        self.sup.repo, self.sup.busy = self.repo, self.busy
        self.sup.code = {"files": ["tasks/a.py"], "newest": T0.timestamp(), "path": "tasks/a.py"}

    def touch(self, when):
        os.utime(self.file, (when.timestamp(),) * 2)

    def stays_up(self, laps=3):
        sleep = mock.Mock(side_effect=[None] * (laps - 1) + [KeyboardInterrupt])
        self.sup.run(sleep=sleep)
        self.assertEqual(sleep.call_count, laps)
        self.assertNotIn("restart:", "\n".join(self.log()))

    def test_a_loaded_file_that_changed_and_settled_ends_the_run_cleanly_naming_it(self):
        self.touch(T0 + timedelta(seconds=10))
        self.fakes.now = T0 + timedelta(seconds=10 + svc.SETTLE)
        sleep = mock.Mock(side_effect=AssertionError("kept running on old code"))
        self.assertIs(self.sup.run(sleep=sleep), True)
        sleep.assert_not_called()
        self.assertEqual([x.split(" ", 1)[1][:30] for x in self.log()[-3:]],
                         ["restart: tasks/a.py changed on", "stop listener", "stop forwarder"])
        self.assertEqual([self.fakes.last(n).ended for n in (svc.LISTENER, svc.FORWARDER)], [["terminate"]] * 2)
        self.assertFalse(svc.state_path(self.board, "demo").exists())

    def test_nothing_changed_keeps_the_supervisor_up(self):
        self.fakes.now = T0 + timedelta(hours=5)
        self.stays_up()

    def test_a_file_changed_less_than_the_settle_time_ago_waits_and_one_edited_again_keeps_waiting(self):
        self.touch(T0 + timedelta(seconds=100))
        self.fakes.now = T0 + timedelta(seconds=100 + svc.SETTLE - 1)
        self.stays_up()
        for _ in range(5):
            self.fakes.now += timedelta(seconds=svc.SETTLE - 1)
            self.touch(self.fakes.now - timedelta(seconds=1))
            self.stays_up(1)
        self.fakes.now += timedelta(seconds=svc.SETTLE)
        self.assertEqual(self.sup.outdated(), "tasks/a.py")

    def test_a_delivery_in_hand_defers_the_restart_until_it_is_done(self):
        self.touch(T0 + timedelta(seconds=10))
        self.fakes.now = T0 + timedelta(hours=1)
        self.busy.write_text("{}", encoding="utf-8")
        self.sup.step()
        self.assertIsNone(self.sup.outdated())
        self.stays_up()
        self.busy.unlink()
        self.assertEqual(self.sup.outdated(), "tasks/a.py")


class HealthTests(ServiceCase):

    def problem(self, minutes):
        return svc.forwarder_problem(self.board, "demo", self.fakes.now + timedelta(minutes=minutes))

    def test_a_forwarder_down_more_than_15_minutes_is_a_problem_naming_the_log(self):
        self.tick()
        self.fakes.last(svc.FORWARDER).code = 1
        self.tick(1)
        self.sup._write(self.fakes.now + timedelta(minutes=14))
        self.assertIsNone(svc.forwarder_problem(self.board, "demo", self.fakes.now + timedelta(minutes=14)))
        got = svc.forwarder_problem(self.board, "demo", self.fakes.now + timedelta(minutes=16))
        self.assertIn("forwarder has been down 16 minutes", got)
        self.assertIn("last exit 1", got)
        self.assertIn("demo.webhook_service.log", got)

    def test_a_running_forwarder_and_a_project_with_no_supervisor_are_clean(self):
        self.assertIsNone(self.problem(60))
        self.tick()
        self.assertIsNone(self.problem(1))

    def test_a_supervisor_that_stopped_writing_means_a_down_forwarder(self):
        self.tick()
        got = self.problem(16)
        self.assertIn("supervisor wrote nothing for 16 minutes", got)
        self.assertIn("python -m tasks service-restart --project demo --service webhook", got)

    def flap(self, rounds):
        for _ in range(rounds):
            self.fakes.last(svc.FORWARDER).code = 1
            self.tick(1)
            self.tick(300)

    def told(self):
        with mock.patch.object(pr_notify, "send", side_effect=self.send):
            return svc.tell_outage(self.board, "demo", self.fakes.now)

    def test_a_forwarder_that_keeps_restarting_is_one_outage_and_the_alert_goes_once(self):
        self.tick()
        self.flap(2)
        began = self.state()["children"]["forwarder"]["outage"]
        self.assertEqual(self.told(), "")
        self.flap(2)
        self.assertEqual(self.state()["children"]["forwarder"]["outage"], began)
        self.assertIn("noted: gh webhook demo: the gh webhook forwarder has been down 20 minutes", self.told())
        self.flap(1)
        self.assertEqual(self.told(), "")
        self.assertEqual(len(self.sent), 1)
        self.tick(svc.STEADY)
        self.assertIsNone(self.state()["children"]["forwarder"]["outage"])
        self.assertEqual(self.told(), "")
        self.fakes.last(svc.FORWARDER).code = 1
        self.tick(1)
        self.tick(16 * 60)
        self.assertIn("noted: gh webhook demo", self.told())
        self.assertEqual(len(self.sent), 2)

    def test_a_supervisor_that_went_silent_is_one_outage_told_once(self):
        self.tick()
        self.fakes.now += timedelta(minutes=16)
        self.assertIn("supervisor wrote nothing for 16 minutes", self.told())
        self.fakes.now += timedelta(minutes=5)
        self.assertEqual(self.told(), "")
        self.assertEqual(len(self.sent), 1)

    def test_a_forwarder_that_exits_at_each_start_is_a_problem_even_while_it_reads_up_until_it_stays_up(self):
        self.tick()
        self.assertIsNone(svc.forwarder_flap(self.board, "demo", self.fakes.now))
        self.flap(1)
        self.assertIsNone(svc.forwarder_flap(self.board, "demo", self.fakes.now))
        self.flap(1)
        self.assertEqual(self.state()["children"]["forwarder"]["state"], "up")
        got = svc.forwarder_flap(self.board, "demo", self.fakes.now)
        self.assertIn("exited 2 times in 30 minutes without staying up 120s", got)
        self.assertIn("up 0s now", got)
        self.assertIn("demo.webhook_service.log", got)
        self.assertIn("Hook already exists", got)
        self.tick(svc.STEADY - 1)
        self.assertIn("exited 2 times", svc.forwarder_flap(self.board, "demo", self.fakes.now))
        self.tick(1)
        self.assertIsNone(svc.forwarder_flap(self.board, "demo", self.fakes.now))
        self.assertIsNone(svc.forwarder_flap(self.board, "demo", self.fakes.now + timedelta(minutes=31)))

    def test_exits_after_a_steady_run_are_not_a_flap(self):
        self.tick()
        for _ in range(3):
            self.tick(svc.STEADY)
            self.fakes.last(svc.FORWARDER).code = 1
            self.tick(1)
            self.tick(300)
        self.assertIsNone(svc.forwarder_flap(self.board, "demo", self.fakes.now))

    def test_the_state_records_when_the_supervisor_started(self):
        self.tick()
        self.assertEqual(self.state()["started"], svc._stamp(T0))

    def test_pr_watch_health_reports_it(self):
        self.tick()
        self.fakes.last(svc.FORWARDER).code = 1
        self.tick(1)
        out = io.StringIO()
        later = self.fakes.now + timedelta(minutes=20)
        self.sup._write(later)
        with mock.patch.object(cli, "Board", return_value=self.board), \
                mock.patch.object(cli, "datetime", wraps=datetime) as clock, contextlib.redirect_stdout(out):
            clock.now.return_value = later
            cli.main(["pr-watch-health", "--project", "demo"])
        self.assertTrue(any("forwarder has been down" in p for p in json.loads(out.getvalue())["problems"]))


class CodeStaleTests(ServiceCase):

    def started(self, when):
        self.tick()
        data = self.state()
        data["started"] = when.isoformat()
        svc.state_path(self.board, "demo").write_text(json.dumps(data), encoding="utf-8")

    def test_a_supervisor_that_started_before_the_webhook_code_changed_on_disk_is_told_the_restart_command(self):
        self.started(T0)
        with mock.patch.object(svc, "code_changed", return_value=(T0 + timedelta(hours=1), "gh_webhook_service.py")):
            got = svc.code_stale(self.board, "demo")
        self.assertIn("before gh_webhook_service.py changed on disk", got)
        self.assertIn("python -m tasks service-restart --project demo --service webhook", got)
        with mock.patch.object(svc, "code_changed", return_value=(T0 - timedelta(hours=1), "gh_webhook_service.py")):
            self.assertIsNone(svc.code_stale(self.board, "demo"))

    def test_a_state_from_before_the_start_stamp_takes_the_start_from_its_pid(self):
        self.tick()
        data = self.state()
        data.pop("started")
        data["pid"] = 4242
        svc.state_path(self.board, "demo").write_text(json.dumps(data), encoding="utf-8")
        asked = []

        def ps(argv, **kw):
            asked.append(argv)
            stamp = T0.isoformat() if svc.WINDOWS else T0.astimezone().strftime("%a %b %d %H:%M:%S %Y")
            return subprocess.CompletedProcess(argv, 0, stamp, "")
        with mock.patch.object(svc, "code_changed", return_value=(T0 + timedelta(hours=1), "gh_webhook_service.py")):
            self.assertIn("pid 4242", svc.code_stale(self.board, "demo", run=ps))
        self.assertIn("4242", " ".join(asked[0]))
        with mock.patch.object(svc, "code_changed", return_value=(T0 + timedelta(hours=1), "gh_webhook_service.py")):
            self.assertIsNone(svc.code_stale(self.board, "demo", run=lambda argv, **kw: subprocess.CompletedProcess(argv, 1, "", "no")))

    def test_the_code_change_is_the_newest_mtime_of_the_webhook_files_not_a_commit_date(self):
        repo = self.tmp / "r"
        (repo / "tasks").mkdir(parents=True)
        self.assertIsNone(svc.code_changed(repo))
        for name, at in (("gh_webhook.py", T0 - timedelta(hours=3)), ("gh_webhook_service.py", T0 + timedelta(hours=1)),
                         ("other.py", T0 + timedelta(hours=9))):
            path = repo / "tasks" / name
            path.write_text("x", encoding="utf-8")
            os.utime(path, (at.timestamp(), at.timestamp()))
        when, name = svc.code_changed(repo)
        self.assertEqual((name, when), ("gh_webhook_service.py", T0 + timedelta(hours=1)))

    def test_a_service_started_after_the_commit_but_before_the_file_changed_warns_and_one_started_after_does_not(self):
        repo = self.tmp / "r"
        (repo / "tasks").mkdir(parents=True)
        path = repo / "tasks" / "gh_webhook_service.py"
        path.write_text("x", encoding="utf-8")
        os.utime(path, ((T0 + timedelta(hours=2)).timestamp(),) * 2)
        self.started(T0 + timedelta(hours=1))
        got = svc.code_stale(self.board, "demo", repo)
        self.assertIn("before gh_webhook_service.py changed on disk", got)
        self.started(T0 + timedelta(hours=3))
        self.assertIsNone(svc.code_stale(self.board, "demo", repo))

    def loaded(self, repo, newest, at):
        for name, when in (("tasks/pr_notify.py", newest), ("tasks/ci_line.py", at)):
            path = repo / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text("x", encoding="utf-8")
            os.utime(path, (when.timestamp(),) * 2)
        self.started(T0 + timedelta(hours=3))
        data = self.state()
        data["code"] = {"files": ["tasks/pr_notify.py", "tasks/ci_line.py"], "newest": newest.timestamp(), "path": "tasks/pr_notify.py"}
        svc.state_path(self.board, "demo").write_text(json.dumps(data), encoding="utf-8")

    def test_a_loaded_module_outside_the_webhook_files_that_changed_after_the_start_warns_naming_it_and_the_restart(self):
        repo = self.tmp / "r"
        self.loaded(repo, T0 + timedelta(hours=1), T0 + timedelta(hours=2))
        got = svc.code_stale(self.board, "demo", repo)
        self.assertIn("tasks/ci_line.py", got)
        self.assertIn("python -m tasks service-restart --project demo --service webhook", got)
        self.loaded(repo, T0 + timedelta(hours=1), T0 + timedelta(hours=1))
        self.assertIsNone(svc.code_stale(self.board, "demo", repo))

    def test_the_supervisor_records_its_loaded_repo_modules_and_the_newest_one_in_its_state(self):
        repo = self.tmp / "r"
        (repo / "tasks").mkdir(parents=True)
        for name, at in (("old.py", T0), ("new.py", T0 + timedelta(hours=1))):
            path = repo / "tasks" / name
            path.write_text("x", encoding="utf-8")
            os.utime(path, (at.timestamp(),) * 2)
        stub = {f"m{i}": types.SimpleNamespace(__file__=str(repo / "tasks" / f"{n}.py")) for i, n in enumerate(("old", "new"))}
        stub["outside"] = types.SimpleNamespace(__file__=str(self.tmp / "elsewhere.py"))
        with mock.patch.dict(sys.modules, stub):
            got = svc.loaded_code(repo)
        self.assertEqual(got, {"files": ["tasks/new.py", "tasks/old.py"], "newest": (T0 + timedelta(hours=1)).timestamp(),
                               "path": "tasks/new.py"})
        self.tick()
        self.assertTrue(self.state()["code"]["files"])


class CoverTests(ServiceCase):

    def covered(self, minutes, last_minutes=1, beat=True):
        self.tick()
        now = T0 + timedelta(minutes=minutes)
        if beat:
            self.sup._write(now)
        return svc.covered(self.board, "demo", now, T0 + timedelta(minutes=last_minutes))

    def test_a_pass_waits_for_the_events_only_while_nothing_could_have_been_lost(self):
        waiters = pr_ci.waiters_path(self.board, "demo")
        waiters.parent.mkdir(parents=True, exist_ok=True)
        waiters.write_text("{}", encoding="utf-8")
        os.utime(waiters, (T0.timestamp(), T0.timestamp()))
        self.assertIsNone(self.covered(5, beat=False))
        self.assertIn("fallback pass is due by", self.covered(2))
        self.assertIsNone(svc.covered(self.board, "demo", T0 + timedelta(minutes=2), None))
        self.assertIsNone(self.covered(2, last_minutes=-1))
        self.assertIsNone(self.covered(17, last_minutes=1))
        os.utime(waiters, (T0.timestamp() + 90, T0.timestamp() + 90))
        self.assertIsNone(self.covered(2))

    def test_a_child_that_is_down_or_restarted_since_the_last_pass_forces_a_pass(self):
        self.tick()
        self.fakes.last(svc.FORWARDER).code = 1
        self.tick(30)
        now = self.fakes.now + timedelta(minutes=1)
        self.sup._write(now)
        self.assertIsNone(svc.covered(self.board, "demo", now, T0 + timedelta(seconds=10)))
        self.tick(10)
        self.assertEqual(self.state()["children"]["forwarder"]["state"], "up")
        self.sup._write(self.fakes.now)
        again = svc.covered(self.board, "demo", self.fakes.now, T0 + timedelta(seconds=10))
        self.assertIsNone(again)
        self.assertIn("due by", svc.covered(self.board, "demo", self.fakes.now, self.fakes.now))

    def test_ci_watch_runs_a_pass_unless_the_events_cover_it_and_records_a_complete_one(self):
        env = {"LLMORCH_RECORDS_DIR": str(self.tmp / "records"),
               "LLMORCH_PROJECTS_FILE": str(self.projects), "LLMORC_GH_TOKEN": "tok"}
        self.gh.runs = [run_green(11)]
        self.fakes.now = datetime.now().astimezone() - timedelta(minutes=5)
        self.tick()
        self.sup._write(datetime.now().astimezone())

        def watch():
            out = io.StringIO()
            with mock.patch.dict(os.environ, env), contextlib.redirect_stdout(out),                     mock.patch.object(cli, "GitHub", lambda repo, tok, host="github.com": GitHub(repo, tok, run=self.gh, host=host)),                     mock.patch.object(pr_notify, "send", side_effect=self.send):
                code = cli.main(["ci-watch", "--project", "demo"])
            return code, json.loads(out.getvalue()), len(self.gh.calls)

        first = watch()
        self.assertEqual((first[0], len(first[1]["lines"])), (0, 1))
        second = watch()
        self.assertEqual((second[0], second[1]["lines"], second[2]), (0, [], first[2]))
        self.assertIn("webhook events cover this pass", second[1]["skipped"][0])
        self.fakes.last(svc.FORWARDER).code = 1
        self.tick(60)
        third = watch()
        self.assertGreater(third[2], first[2])
        self.assertNotIn("skipped", third[1])


    def test_ci_watch_tells_the_inbox_of_an_outage_once_while_the_fallback_runs(self):
        env = {"LLMORCH_RECORDS_DIR": str(self.tmp / "records"),
               "LLMORCH_PROJECTS_FILE": str(self.projects), "LLMORC_GH_TOKEN": "tok"}
        self.tick()
        self.fakes.last(svc.FORWARDER).code = 1
        self.tick(1)
        later = self.fakes.now + timedelta(minutes=20)
        self.sup._write(later)
        lines = []
        for _ in range(2):
            out = io.StringIO()
            with mock.patch.dict(os.environ, env), contextlib.redirect_stdout(out), \
                    mock.patch.object(cli, "datetime", wraps=datetime) as clock, \
                    mock.patch.object(cli, "GitHub", lambda repo, tok, host="github.com": GitHub(repo, tok, run=self.gh, host=host)), \
                    mock.patch.object(pr_notify, "send", side_effect=self.send):
                clock.now.return_value = later
                cli.main(["ci-watch", "--project", "demo"])
            lines.append(json.loads(out.getvalue())["lines"])
        self.assertIn("noted: gh webhook demo: the gh webhook forwarder has been down 20 minutes (since", lines[0][0])
        self.assertEqual([x for x in lines[1] if x.startswith("noted:")], [])
        self.assertEqual(len(self.sent), 1)


class InstallTests(unittest.TestCase):

    def xml(self, **kw):
        return ET.fromstring(svc.task_xml("demo", python="C:\\Python\\python.exe", **kw).replace('encoding="UTF-16"', ""))

    def test_one_task_has_a_logon_and_a_ten_minute_time_trigger_and_one_instance(self):
        create, delete, first = svc.install_commands("demo", "t.xml")
        self.assertEqual(create, ["schtasks", "/Create", "/F", "/TN", "llmorch gh-webhook demo", "/XML", "t.xml"])
        self.assertEqual(delete, ["schtasks", "/Delete", "/F", "/TN", "llmorch gh-webhook-repeat demo"])
        self.assertEqual(first, ["schtasks", "/Run", "/TN", "llmorch gh-webhook demo"])
        ns = {"t": "http://schemas.microsoft.com/windows/2004/02/mit/task"}
        root = self.xml()
        for trigger in ("t:Triggers/t:LogonTrigger", "t:Triggers/t:TimeTrigger"):
            rep = root.find(trigger + "/t:Repetition", ns)
            self.assertEqual((rep.find("t:Interval", ns).text, rep.find("t:StopAtDurationEnd", ns).text), ("PT10M", "false"))
        self.assertEqual(root.find("t:Settings/t:MultipleInstancesPolicy", ns).text, "IgnoreNew")
        args = root.find("t:Actions/t:Exec/t:Arguments", ns).text
        self.assertTrue(args.startswith("--headless C:\\Python\\python.exe "))
        self.assertTrue(args.endswith("gh-webhook-service --project demo"))

    def test_a_port_other_than_the_default_is_carried_into_the_task(self):
        self.assertTrue(svc.task_xml("demo", 9001).count("--port 9001"))

    def test_without_apply_nothing_runs_and_with_it_each_does(self):
        run = mock.Mock(return_value=subprocess.CompletedProcess([], 0, "SUCCESS: created\n", ""))
        with mock.patch.object(svc, "WINDOWS", True):
            lines = svc.install("demo", 8775, False, run, os_name="windows")
            self.assertEqual(sum(x.startswith("schtasks") for x in lines), 3)
            run.assert_not_called()
            lines = svc.install("demo", 8775, True, run, os_name="windows")
        self.assertEqual((run.call_count, lines.count("SUCCESS: created")), (3, 3))

    def test_a_missing_old_repeat_task_is_not_a_failure_but_a_failed_create_is(self):
        run = mock.Mock(side_effect=[subprocess.CompletedProcess([], 0, "ok", ""),
                                     subprocess.CompletedProcess([], 1, "", "ERROR: The system cannot find the file specified."),
                                     subprocess.CompletedProcess([], 0, "ok", "")])
        with mock.patch.object(svc, "WINDOWS", True):
            svc.install("demo", 8775, True, run, os_name="windows")
        run = mock.Mock(side_effect=[subprocess.CompletedProcess([], 1, "", "ERROR: Access is denied."),
                                     subprocess.CompletedProcess([], 0, "ok", ""),
                                     subprocess.CompletedProcess([], 0, "ok", "")])
        with mock.patch.object(svc, "WINDOWS", True), self.assertRaises(TaskError) as got:
            svc.install("demo", 8775, True, run, os_name="windows")
        self.assertEqual(run.call_count, 2)
        self.assertIn("llmorch gh-webhook demo: ERROR: Access is denied.", str(got.exception))

    def test_an_access_denied_delete_is_named_in_the_error(self):
        run = mock.Mock(side_effect=[subprocess.CompletedProcess([], 0, "ok", ""),
                                     subprocess.CompletedProcess([], 1, "", "ERROR: Access is denied."),
                                     subprocess.CompletedProcess([], 0, "ok", "")])
        with mock.patch.object(svc, "WINDOWS", True), self.assertRaises(TaskError) as got:
            svc.install("demo", 8775, True, run, os_name="windows")
        self.assertEqual(run.call_count, 3)
        self.assertIn("llmorch gh-webhook-repeat demo: ERROR: Access is denied.", str(got.exception))

    def test_apply_is_windows_only(self):
        with mock.patch.object(svc, "WINDOWS", False), self.assertRaises(TaskError):
            svc.install("demo", 8775, True, mock.Mock(), os_name="windows")

    def test_each_os_plan_repeats_every_10_minutes_from_logon_and_registers_only_with_apply(self):
        table = {
            "windows": ("llmorch_gh-webhook_demo.xml", "<Interval>PT10M</Interval>"),
            "linux": ("llmorch-gh-webhook-demo.timer", "OnUnitActiveSec=10min"),
            "macos": ("com.llmorch.llmorch-gh-webhook-demo.plist", "<integer>600</integer>"),
        }
        for os_name, (file, trigger) in table.items():
            with self.subTest(os_name):
                run = mock.Mock()
                text = "\n".join(svc.install("demo", 8775, False, run, os_name=os_name))
                run.assert_not_called()
                self.assertIn(trigger, text)
                self.assertIn("gh-webhook-service", text)
                self.assertIn("llmorch gh-webhook demo", text)
                if os_name != "windows":
                    self.assertIn(f"--- {file}", text)
        cron = "\n".join(svc.install("demo", 8775, False, mock.Mock(), os_name="linux"))
        self.assertIn("*/10 * * * * set -a; ", cron)
        self.assertIn("set +a; cd ", cron)
        self.assertIn("flock -n /tmp/llmorch-gh-webhook-demo.lock", cron)


class CommandTests(ServiceCase):

    def test_the_command_runs_the_service_for_the_project(self):
        with mock.patch.object(svc, "serve", return_value=0) as serve, mock.patch.object(cli, "Board", return_value=self.board):
            self.assertEqual(cli.main(["gh-webhook-service", "--project", "demo", "--port", "9001"]), 0)
        self.assertEqual(serve.call_args.args[1:], ("demo", 9001))

    def test_install_prints_the_commands_and_apply_alone_is_an_error(self):
        out = io.StringIO()
        with mock.patch.object(cli, "Board", return_value=self.board), contextlib.redirect_stdout(out):
            self.assertEqual(cli.main(["gh-webhook-service", "--project", "demo", "--install", "--os", "windows"]), 0)
            self.assertEqual(cli.main(["gh-webhook-service", "--project", "demo", "--apply"]), 1)
        self.assertIn("schtasks /Create", out.getvalue())
        self.assertIn("--apply and --os go with --install", out.getvalue())


if __name__ == "__main__":
    unittest.main()
