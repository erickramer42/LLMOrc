"""The gh-webhook supervisor (ADR-0085): one locked instance, a secret kept across restarts, backoff and a log line per start and exit, the schtasks commands, and the health problem for a forwarder down more than 15 minutes; processes are fakes."""

import contextlib
import io
import json
import os
import subprocess
import sys
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest import mock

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


class ServiceCase(MainCiTestCase):

    def setUp(self):
        super().setUp()
        self.fakes = Fakes()
        self.key = "k" * 64
        kids = svc.children(self.board, "demo", "o/demo", 8775, self.key, "gh")
        self.sup = svc.Supervisor(kids, svc.state_path(self.board, "demo"), svc.log_path(self.board, "demo"),
                                  [self.key], self.fakes.popen, self.fakes.clock)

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
        self.assertIn("restart in 5s: Error: error creating webhook: HTTP 422: Validation Failed "
                      "(https://api.github.com/repos/o/demo/hooks) | Hook already exists on this repository (a stale cli hook",
                      self.log()[-1])
        self.assertIn("gh api -X DELETE repos/o/demo/hooks/<id>", self.log()[-1])
        self.assertNotIn("--url string", self.log()[-1])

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
        self.assertIn("python -m tasks gh-webhook-service --project demo", got)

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
            with mock.patch.dict(os.environ, env), contextlib.redirect_stdout(out),                     mock.patch.object(cli, "GitHub", lambda repo, tok: GitHub(repo, tok, run=self.gh)),                     mock.patch.object(pr_notify, "send", side_effect=self.send):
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


class InstallTests(unittest.TestCase):

    def commands(self, **kw):
        return svc.install_commands("demo", python="C:\\Python\\python.exe", **kw)

    def test_a_logon_task_and_a_ten_minute_repeat_start_the_same_command(self):
        logon, repeat, first = self.commands()
        self.assertEqual((logon[logon.index("/SC") + 1], repeat[repeat.index("/SC") + 1:repeat.index("/SC") + 4]),
                         ("ONLOGON", ["MINUTE", "/MO", "10"]))
        self.assertEqual(logon[logon.index("/TR") + 1], repeat[repeat.index("/TR") + 1])
        self.assertTrue(logon[logon.index("/TR") + 1].startswith("conhost.exe --headless C:\\Python\\python.exe "))
        self.assertTrue(logon[logon.index("/TR") + 1].endswith("gh-webhook-service --project demo"))
        self.assertEqual(first, ["schtasks", "/Run", "/TN", "llmorch gh-webhook-repeat demo"])

    def test_a_port_other_than_the_default_is_carried_into_the_task(self):
        self.assertTrue(self.commands(port=9001)[0][self.commands(port=9001)[0].index("/TR") + 1].endswith("--port 9001"))

    def test_a_command_schtasks_would_cut_is_refused(self):
        with self.assertRaises(TaskError) as got:
            svc.install_commands("demo", python="C:\\" + "p" * 300 + "\\python.exe")
        self.assertIn("shorter path", str(got.exception))

    def test_without_apply_nothing_runs_and_with_it_each_does(self):
        run = mock.Mock(return_value=subprocess.CompletedProcess([], 0, "SUCCESS: created\n", ""))
        with mock.patch.object(svc, "WINDOWS", True):
            self.assertEqual(len(svc.install("demo", 8775, False, run)), 3)
            run.assert_not_called()
            lines = svc.install("demo", 8775, True, run)
        self.assertEqual((run.call_count, lines.count("SUCCESS: created")), (3, 3))

    def test_a_failed_task_is_named_after_the_others_ran(self):
        run = mock.Mock(side_effect=[subprocess.CompletedProcess([], 1, "", "ERROR: Access is denied."),
                                     subprocess.CompletedProcess([], 0, "ok", ""),
                                     subprocess.CompletedProcess([], 0, "ok", "")])
        with mock.patch.object(svc, "WINDOWS", True), self.assertRaises(TaskError) as got:
            svc.install("demo", 8775, True, run)
        self.assertEqual(run.call_count, 3)
        self.assertIn("llmorch gh-webhook demo: ERROR: Access is denied.", str(got.exception))
        self.assertIn("elevated", str(got.exception))

    def test_apply_is_windows_only(self):
        with mock.patch.object(svc, "WINDOWS", False), self.assertRaises(TaskError):
            svc.install("demo", 8775, True, mock.Mock())


class CommandTests(ServiceCase):

    def test_the_command_runs_the_service_for_the_project(self):
        with mock.patch.object(svc, "serve", return_value=0) as serve, mock.patch.object(cli, "Board", return_value=self.board):
            self.assertEqual(cli.main(["gh-webhook-service", "--project", "demo", "--port", "9001"]), 0)
        self.assertEqual(serve.call_args.args[1:], ("demo", 9001))

    def test_install_prints_the_commands_and_apply_alone_is_an_error(self):
        out = io.StringIO()
        with mock.patch.object(cli, "Board", return_value=self.board), contextlib.redirect_stdout(out):
            self.assertEqual(cli.main(["gh-webhook-service", "--project", "demo", "--install"]), 0)
            self.assertEqual(cli.main(["gh-webhook-service", "--project", "demo", "--apply"]), 1)
        self.assertIn("schtasks /Create", out.getvalue())
        self.assertIn("--apply goes with --install", out.getvalue())


if __name__ == "__main__":
    unittest.main()
