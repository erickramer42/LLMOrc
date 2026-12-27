"""The services that run with no session: the scheduled-task definitions for the keeper and the MCP server, the tribunal task held off during a live-model run and restored on any exit, and the keeper's shortcut (ADR-0088, ADR-0089); no schtasks, PowerShell or Lumo runs."""

import clean_env  # noqa: F401  # isort: skip
import contextlib
import io
import json
import plistlib
import subprocess
import sys
import tempfile
import unittest
import xml.etree.ElementTree as ET
from datetime import datetime
from pathlib import Path
from unittest import mock

TESTS = Path(__file__).resolve().parent
for p in (TESTS.parent, TESTS):
    if str(p) not in sys.path:
        sys.path.insert(0, str(p))

from agent_tools import schedule_os  # noqa: E402
from llmorch import gpu_run, gpu_task  # noqa: E402
from schedule_fakes import FakeOS  # noqa: E402
from tasks import __main__ as cli  # noqa: E402
from tasks import keeper, keeper_shortcut, services_install  # noqa: E402
from tasks.board import TaskError  # noqa: E402

NS = {"t": "http://schemas.microsoft.com/windows/2004/02/mit/task"}
PY = "C:\\Python\\python.exe"


def done(code=0, out="", err=""):
    return subprocess.CompletedProcess([], code, out, err)


class Scheduler:
    """A schtasks stand-in: records every call, answers a query with the listing, fails the verbs named."""

    def __init__(self, status="Ready", fail=()):
        self.calls, self.status, self.fail = [], status, set(fail)

    def __call__(self, argv, **kw):
        self.calls.append(argv)
        verb = argv[1]
        if verb in self.fail:
            return done(1, err="ERROR: denied")
        return done(0, f'"\\llmorch tribunal-worker havne","N/A","{self.status}"\n' if verb == "/Query" else "SUCCESS")

    def verbs(self):
        return [c[1] + (c[4] if c[1] == "/Change" else "") for c in self.calls]


class ServiceTasks(unittest.TestCase):
    def parse(self, name, **kw):
        return ET.fromstring(services_install.definitions(PY, **{"projects": ["havne"], **kw})[name].replace('encoding="UTF-16"', ""))

    def test_each_task_is_logon_repeating_one_instance_restarted_and_hidden(self):
        for name in ("llmorch lumo-keeper", "llmorch mcp-http"):
            root = self.parse(name)
            self.assertEqual(root.find("t:Triggers/t:LogonTrigger/t:Enabled", NS).text, "true")
            self.assertEqual(root.find("t:Triggers/t:LogonTrigger/t:Repetition/t:Interval", NS).text, "PT5M")
            self.assertEqual(root.find("t:Settings/t:MultipleInstancesPolicy", NS).text, "IgnoreNew")
            self.assertEqual(root.find("t:Settings/t:RestartOnFailure/t:Count", NS).text, "999")
            self.assertEqual(root.find("t:Settings/t:ExecutionTimeLimit", NS).text, "PT0S")
            self.assertEqual(root.find("t:Actions/t:Exec/t:Command", NS).text, "conhost.exe")
            self.assertTrue(root.find("t:Actions/t:Exec/t:Arguments", NS).text.startswith("--headless "))
            self.assertEqual(root.find("t:Actions/t:Exec/t:WorkingDirectory", NS).text, str(services_install.REPO))

    def test_each_repeating_task_also_has_a_time_trigger_from_install_that_repeats_with_no_end(self):
        names = ("llmorch lumo-keeper", "llmorch mcp-http", "llmorch dispatch-fill havne")
        for name, interval in zip(names, ("PT5M", "PT5M", "PT10M")):
            root = self.parse(name, start="2026-12-23T10:05:00")
            for kind in ("LogonTrigger", "TimeTrigger"):
                self.assertEqual(root.find(f"t:Triggers/t:{kind}/t:Repetition/t:Interval", NS).text, interval)
                self.assertIsNone(root.find(f"t:Triggers/t:{kind}/t:Repetition/t:Duration", NS))
                self.assertEqual(root.find(f"t:Triggers/t:{kind}/t:Repetition/t:StopAtDurationEnd", NS).text, "false")
                self.assertEqual(root.find(f"t:Triggers/t:{kind}/t:Enabled", NS).text, "true")
            self.assertEqual(root.find("t:Triggers/t:TimeTrigger/t:StartBoundary", NS).text, "2026-12-23T10:05:00")
            self.assertIsNone(root.find("t:Triggers/t:TimeTrigger/t:EndBoundary", NS))

    def test_the_nightly_task_has_no_time_trigger_and_the_default_start_is_install_time(self):
        self.assertIsNone(self.parse("llmorch dispatch-nightly havne").find("t:Triggers/t:TimeTrigger", NS))
        self.assertEqual(services_install.start_boundary(datetime(2026, 12, 23, 10, 5, 7, 999)), "2026-12-23T10:05:07")
        root = self.parse("llmorch lumo-keeper")
        self.assertRegex(root.find("t:Triggers/t:TimeTrigger/t:StartBoundary", NS).text, r"^\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d$")

    def test_each_task_names_its_user_so_no_administrator_is_needed(self):
        for name in ("llmorch lumo-keeper", "llmorch mcp-http"):
            root = self.parse(name, user="HOST/me")
            self.assertEqual(root.find("t:Triggers/t:LogonTrigger/t:UserId", NS).text, "HOST/me")
            self.assertEqual(root.find("t:Principals/t:Principal/t:UserId", NS).text, "HOST/me")

    def test_the_commands_run_the_services_and_a_config_reaches_the_keeper(self):
        keeper_args = self.parse("llmorch lumo-keeper", config="C:\\a b\\k.json").find("t:Actions/t:Exec/t:Arguments", NS).text
        self.assertIn('run_tasks.py lumo-keeper watch --config "C:\\a b\\k.json"', keeper_args)
        self.assertIn(f"{PY} ", keeper_args)
        self.assertTrue(self.parse("llmorch mcp-http").find("t:Actions/t:Exec/t:Arguments", NS).text.endswith("-m mcp_server --http"))

    def test_a_dispatch_project_gets_one_fill_task_every_ten_minutes_one_instance_and_no_window(self):
        defs = services_install.definitions(PY, projects=["havne", "other"])
        self.assertEqual(list(defs), ["llmorch lumo-keeper", "llmorch mcp-http", "llmorch dispatch-fill havne", "llmorch dispatch-nightly havne",
                                      "llmorch dispatch-fill other", "llmorch dispatch-nightly other"])
        root = self.parse("llmorch dispatch-fill havne", projects=["havne"])
        self.assertEqual(root.find("t:Triggers/t:LogonTrigger/t:Repetition/t:Interval", NS).text, "PT10M")
        self.assertEqual(root.find("t:Settings/t:MultipleInstancesPolicy", NS).text, "IgnoreNew")
        self.assertEqual(root.find("t:Actions/t:Exec/t:Command", NS).text, "conhost.exe")
        self.assertTrue(root.find("t:Actions/t:Exec/t:Arguments", NS).text.endswith("run_tasks.py dispatch fill --project havne --scheduled"))

    def test_a_dispatch_project_gets_a_daily_nightly_report_task_restarted_three_times_at_most(self):
        root = self.parse("llmorch dispatch-nightly havne")
        self.assertIsNone(root.find("t:Triggers/t:LogonTrigger", NS))
        self.assertEqual(root.find("t:Triggers/t:CalendarTrigger/t:StartBoundary", NS).text, "2026-01-01T06:00:00")
        self.assertEqual(root.find("t:Triggers/t:CalendarTrigger/t:ScheduleByDay/t:DaysInterval", NS).text, "1")
        self.assertEqual(root.find("t:Settings/t:MultipleInstancesPolicy", NS).text, "IgnoreNew")
        self.assertEqual(root.find("t:Settings/t:RestartOnFailure/t:Count", NS).text, "3")
        self.assertTrue(root.find("t:Actions/t:Exec/t:Arguments", NS).text.endswith("run_tasks.py dispatch nightly --project havne --send"))

    def test_the_projects_with_a_dispatch_block_are_read_from_the_projects_file(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "projects.json"
            path.write_text(json.dumps({"projects": {"a": {"dispatch": {"worktree_root": "w"}}, "b": {}, "c": {"dispatch": {}}}}), encoding="utf-8")
            self.assertEqual(services_install.dispatch_projects(path), ["a", "c"])
            path.write_text("not json", encoding="utf-8")
            self.assertEqual(services_install.dispatch_projects(path), [])
            self.assertEqual(services_install.dispatch_projects(Path(tmp) / "none.json"), [])

    def test_dry_run_prints_and_apply_writes_utf16_xml_and_registers_each_task(self):
        run = mock.Mock(return_value=done(0, "SUCCESS: created"))
        lines = services_install.install(False, PY, run=run, projects=["havne"], os_name="windows")
        run.assert_not_called()
        self.assertEqual(len([line for line in lines if line.startswith("schtasks /Create /F /TN")]), 4)
        written = {}

        def read_xml(argv, **kw):
            written[argv[argv.index("/TN") + 1]] = Path(argv[argv.index("/XML") + 1]).read_text(encoding="utf-16")
            return done(0, "SUCCESS")

        with mock.patch.object(services_install, "WINDOWS", True):
            services_install.install(True, PY, run=read_xml, projects=["havne"], os_name="windows")
        self.assertEqual(set(written), {"llmorch lumo-keeper", "llmorch mcp-http", "llmorch dispatch-fill havne",
                                   "llmorch dispatch-nightly havne"})
        self.assertIn("RestartOnFailure", written["llmorch mcp-http"])

    def test_a_failed_task_is_raised_after_the_other_ran_and_apply_is_windows_only(self):
        run = mock.Mock(side_effect=[done(1, err="Access is denied"), done(0, "ok")])
        with mock.patch.object(services_install, "WINDOWS", True), self.assertRaisesRegex(TaskError, "lumo-keeper: Access is denied"):
            services_install.install(True, PY, run=run, projects=[], os_name="windows")
        self.assertEqual(run.call_count, 2)
        with mock.patch.object(services_install, "WINDOWS", False), self.assertRaisesRegex(TaskError, "Windows only"):
            services_install.install(True, PY, projects=[], os_name="windows")

    def test_the_cli_prints_the_definitions_and_reports_an_apply_error_as_json(self):
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            self.assertEqual(cli.main(["services-install", "--os", "windows"]), 0)
        self.assertIn("llmorch mcp-http", out.getvalue())
        out = io.StringIO()
        with mock.patch.object(services_install, "WINDOWS", False), contextlib.redirect_stdout(out):
            self.assertEqual(cli.main(["services-install", "--apply", "--os", "windows"]), 1)
        self.assertIn("Windows only", json.loads(out.getvalue())["error"])

    def test_each_os_plan_of_each_job_pins_its_trigger_and_nothing_registers_without_apply(self):
        """Table: per OS, the file of each job and the line that makes it daily or repeating from logon."""
        table = {
            "windows": {"llmorch lumo-keeper": ("llmorch_lumo-keeper.xml", "<Interval>PT5M</Interval>"),
                        "llmorch mcp-http": ("llmorch_mcp-http.xml", "<Interval>PT5M</Interval>"),
                        "llmorch dispatch-fill havne": ("llmorch_dispatch-fill_havne.xml", "<Interval>PT10M</Interval>"),
                        "llmorch dispatch-nightly havne": ("llmorch_dispatch-nightly_havne.xml", "T06:00:00</StartBoundary>")},
            "linux": {"llmorch lumo-keeper": ("llmorch-lumo-keeper.timer", "OnUnitActiveSec=5min"),
                      "llmorch mcp-http": ("llmorch-mcp-http.timer", "OnUnitInactiveSec=5min"),
                      "llmorch dispatch-fill havne": ("llmorch-dispatch-fill-havne.timer", "OnUnitActiveSec=10min"),
                      "llmorch dispatch-nightly havne": ("llmorch-dispatch-nightly-havne.timer", "OnCalendar=*-*-* 06:00:00")},
            "macos": {"llmorch lumo-keeper": ("com.llmorch.llmorch-lumo-keeper.plist", "<integer>300</integer>"),
                      "llmorch mcp-http": ("com.llmorch.llmorch-mcp-http.plist", "<integer>300</integer>"),
                      "llmorch dispatch-fill havne": ("com.llmorch.llmorch-dispatch-fill-havne.plist", "<integer>600</integer>"),
                      "llmorch dispatch-nightly havne": ("com.llmorch.llmorch-dispatch-nightly-havne.plist", "<key>StartCalendarInterval</key>")},
        }
        jobs = services_install.jobs(PY, projects=["havne"])
        for os_name, expected in table.items():
            for name, argv, every, at in jobs:
                with self.subTest(os=os_name, job=name):
                    plan = schedule_os.plan(os_name, name, argv, at, services_install.REPO, every=every)
                    files = dict(plan.files)
                    file, trigger = expected[name]
                    self.assertIn(file, files)
                    self.assertIn(trigger, "".join(files.values()))
                    self.assertEqual(plan.job, name)
            run = mock.Mock()
            with self.subTest(os=os_name, step="install prints"):
                text = "\n".join(services_install.install(False, PY, run=run, projects=["havne"], os_name=os_name))
                run.assert_not_called()
                self.assertTrue(all(name in text for name in expected if name != "llmorch lumo-keeper"))
                self.assertEqual(services_install.NO_KEEPER in text, os_name != "windows")
        linux = schedule_os.plan("linux", "llmorch dispatch-fill havne", ["py", "fill"], None, Path("/r"), every=10)
        self.assertEqual(linux.cron, f"*/10 * * * * {schedule_os.CRON_ENV}cd /r && flock -n /tmp/llmorch-dispatch-fill-havne.lock py fill "
                                     "# llmorch-job: llmorch dispatch-fill havne")
        self.assertIn("X-Llmorch-Name=llmorch dispatch-fill havne", dict(linux.files)["llmorch-dispatch-fill-havne.timer"])
        mac = plistlib.loads(dict(schedule_os.plan("macos", "llmorch mcp-http", ["py"], None, Path("/r"), every=5).files)[
            "com.llmorch.llmorch-mcp-http.plist"].encode("utf-8"))
        self.assertEqual((mac["RunAtLoad"], mac["StartInterval"], mac["ServiceDescription"]), (True, 300, "llmorch mcp-http"))

    def test_apply_registers_here_only_and_writes_units_cron_or_agents(self):
        with mock.patch.object(schedule_os, "current_os", return_value="windows"), \
                self.assertRaisesRegex(TaskError, "on this machine \\(windows\\) only"):
            services_install.install(True, PY, projects=[], os_name="linux")
        fake = FakeOS()
        with tempfile.TemporaryDirectory() as tmp, mock.patch.object(schedule_os, "current_os", return_value="linux"):
            home = Path(tmp)
            services_install.install(True, PY, run=fake, projects=["havne"], os_name="linux", home=home, which=fake.which)
            self.assertEqual(sorted(p.name for p in (home / ".config/systemd/user").glob("*.timer")),
                             ["llmorch-dispatch-fill-havne.timer", "llmorch-dispatch-nightly-havne.timer",
                              "llmorch-mcp-http.timer"])
            self.assertEqual(set(fake.units.values()), {"enabled"})
            fake.have = {"crontab", "flock"}
            fake.cron = "MAILTO=me\n"
            services_install.install(True, PY, run=fake, projects=["havne"], os_name="linux", home=home, which=fake.which)
            services_install.install(True, PY, run=fake, projects=["havne"], os_name="linux", home=home, which=fake.which)
            self.assertEqual(fake.cron.count("# llmorch-job: "), 3)
            self.assertTrue(fake.cron.startswith("MAILTO=me\n"))
        fake = FakeOS()
        with tempfile.TemporaryDirectory() as tmp, mock.patch.object(schedule_os, "current_os", return_value="macos"):
            services_install.install(True, PY, run=fake, projects=[], os_name="macos", home=Path(tmp), which=fake.which)
            self.assertEqual(fake.loaded, {"com.llmorch.llmorch-mcp-http"})


class GpuHold(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.projects = Path(tmp.name) / "projects.json"
        self.write({"havne": {"tribunal_task": "llmorch tribunal-worker havne"}, "bare": {}})
        patch = mock.patch.object(gpu_task, "WINDOWS", True)
        patch.start()
        self.addCleanup(patch.stop)
        self.said = io.StringIO()

    def write(self, projects):
        self.projects.write_text(json.dumps({"projects": projects}), encoding="utf-8")

    def hold(self, sched, project="havne", body=lambda: None):
        with contextlib.redirect_stderr(self.said), gpu_task.hold(project, sched, self.projects):
            body()

    def test_the_task_is_disabled_for_the_block_then_enabled_and_started_with_one_line(self):
        sched = Scheduler()
        self.hold(sched, body=lambda: self.assertEqual(sched.verbs(), ["/Query", "/Change/DISABLE"]))
        self.assertEqual(sched.verbs(), ["/Query", "/Change/DISABLE", "/Change/ENABLE", "/Run"])
        self.assertEqual({c[c.index("/TN") + 1] for c in sched.calls}, {"llmorch tribunal-worker havne"})
        self.assertEqual(self.said.getvalue().splitlines(), ["gpu-hold: scheduled task 'llmorch tribunal-worker havne' enabled and started"])

    def test_an_error_and_ctrl_c_restore_it_too(self):
        for exc in (KeyError("run failed"), KeyboardInterrupt()):
            sched = Scheduler()
            with self.subTest(exc=type(exc).__name__), self.assertRaises(type(exc)):
                self.hold(sched, body=lambda e=exc: (_ for _ in ()).throw(e))
            self.assertEqual(sched.verbs()[-2:], ["/Change/ENABLE", "/Run"])

    def test_a_task_that_cannot_be_held_is_never_enabled_and_says_why(self):
        cases = [("already disabled", Scheduler("Disabled"), "already disabled"),
                 ("query fails", Scheduler(fail=["/Query"]), "cannot read"),
                 ("disable fails", Scheduler(fail=["/Change"]), "could not disable")]
        for label, sched, said in cases:
            self.said = io.StringIO()
            with self.subTest(label):
                self.hold(sched)
                self.assertNotIn("/ENABLE", [c[-1] for c in sched.calls])
                self.assertNotIn("/Run", [c[1] for c in sched.calls])
                self.assertEqual(len(self.said.getvalue().splitlines()), 1)
                self.assertIn(said, self.said.getvalue())

    def test_a_failed_restore_is_loud(self):
        self.hold(Scheduler(fail=["/Run"]))
        self.assertIn("NOT restored (ERROR: denied); enable it and run it by hand", self.said.getvalue())

    def test_no_project_runs_nothing_and_a_project_without_the_key_says_so(self):
        sched = Scheduler()
        self.hold(sched, project=None)
        self.hold(sched, project="bare")
        self.hold(sched, project="missing")
        self.assertEqual(sched.calls, [])
        self.assertEqual(len(self.said.getvalue().splitlines()), 2)

    def test_live_run_holds_through_the_run_and_restores_after_the_unload(self):
        sched = Scheduler()
        order = []

        def record(argv, **kw):
            order.append(argv[1])
            return sched(argv, **kw)

        env = {gpu_task.ENV: "havne", "LLMORCH_PROJECTS_FILE": str(self.projects)}
        with mock.patch.dict("os.environ", env), mock.patch("llmorch.gpu_task.subprocess.run", record), \
                mock.patch("llmorch.gpu_run.gpu_guard.load", return_value=None), contextlib.redirect_stderr(self.said), \
                mock.patch("llmorch.gpu_run.agent_client.unload_models", side_effect=lambda: order.append("unload")), \
                mock.patch("llmorch.gpu_run.raw_call.unload"):
            with gpu_run.live_run():
                order.append("run")
        self.assertEqual(order, ["/Query", "/Change", "run", "unload", "/Change", "/Run"])

    def test_live_run_without_the_variable_touches_no_task(self):
        sched = Scheduler()
        with mock.patch.dict("os.environ", {}, clear=False) as env, mock.patch("llmorch.gpu_task.subprocess.run", sched), \
                mock.patch("llmorch.gpu_run.gpu_guard.load", return_value=None), \
                mock.patch("llmorch.gpu_run.agent_client.unload_models"), mock.patch("llmorch.gpu_run.raw_call.unload"):
            env.pop(gpu_task.ENV, None)
            with gpu_run.live_run():
                pass
        self.assertEqual(sched.calls, [])


class KeeperShortcut(unittest.TestCase):
    EXE = "C:/Apps/o'brien/Lumo/lumo-desktop.exe"

    def test_the_shortcut_starts_launch_headless_and_sets_no_environment(self):
        text = keeper_shortcut.script(Path("C:/Menu/Lumo (keeper).lnk"), PY, "C:/k.json", self.EXE)
        self.assertIn("TargetPath = 'conhost.exe'", text)
        self.assertIn("--headless", text)
        self.assertIn("lumo-keeper launch --config C:/k.json", text)
        self.assertIn("o''brien", text)
        self.assertNotIn("WEBVIEW2", text)
        self.assertNotIn("SetEnvironmentVariable", text)

    def test_dry_run_only_reports_and_a_real_run_calls_powershell_once(self):
        run = mock.Mock(return_value=done(0))
        with tempfile.TemporaryDirectory() as tmp:
            link = str(Path(tmp) / "menu" / "Lumo (keeper).lnk")
            got = keeper_shortcut.create(link, self.EXE, None, True, PY, run)
            self.assertEqual((got["created"], run.call_count), (False, 0))
            with mock.patch.object(keeper_shortcut, "WINDOWS", True):
                got = keeper_shortcut.create(link, self.EXE, None, False, PY, run)
            self.assertTrue(got["created"])
            self.assertTrue(Path(link).parent.is_dir())
        argv = run.call_args[0][0]
        self.assertEqual(argv[0], "powershell.exe")
        self.assertEqual(argv[-1], got["script"])

    def test_a_failed_shell_is_returned_not_raised(self):
        with mock.patch.object(keeper_shortcut, "WINDOWS", True), tempfile.TemporaryDirectory() as tmp:
            got = keeper_shortcut.create(str(Path(tmp) / "a.lnk"), self.EXE, None, False, PY, mock.Mock(return_value=done(1, err="no COM")))
        self.assertEqual((got["created"], got["why"]), (False, "no COM"))

    def test_the_keeper_command_has_a_shortcut_mode_and_the_config_names_it(self):
        self.assertTrue(keeper.Config().shortcut.endswith("Lumo (keeper).lnk"))
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            self.assertEqual(cli.main(["lumo-keeper", "shortcut", "--dry-run"]), 0)
        self.assertFalse(json.loads(out.getvalue())["created"])


if __name__ == "__main__":
    unittest.main()
