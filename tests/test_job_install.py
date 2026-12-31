"""Every timed command's job pinned on Windows, Linux and macOS, and --apply through fake schedulers (ADR-0174)."""

import clean_env  # noqa: F401  # isort: skip
import contextlib
import io
import os
import plistlib
import shlex
import subprocess
import sys
import tempfile
import unittest
import xml.etree.ElementTree as ET
from pathlib import Path
from unittest import mock

TESTS = Path(__file__).resolve().parent
for p in (TESTS.parent, TESTS):
    if str(p) not in sys.path:
        sys.path.insert(0, str(p))

from agent_tools import prune_install, schedule_os  # noqa: E402
from schedule_fakes import FakeOS  # noqa: E402
from tasks import __main__ as cli  # noqa: E402
from tasks import job_install  # noqa: E402

NS = {"t": "http://schemas.microsoft.com/windows/2004/02/mit/task"}
PY = "py"
DAILY = "<ScheduleByDay><DaysInterval>1</DaysInterval></ScheduleByDay>"


def every(n):
    return (f"<Interval>PT{n}M</Interval>", f"OnUnitActiveSec={n}min", f"*/{n} * * * * ",
            {"RunAtLoad": True, "StartInterval": n * 60})


def daily(hour, minute):
    at = f"{hour:02d}:{minute:02d}"
    return (f"T{at}:00", f"OnCalendar=*-*-* {at}:00", f"{minute} {hour} * * * ",
            {"StartCalendarInterval": {"Hour": hour, "Minute": minute}})


def run(*args):
    return ["scripts/run_tasks.py", *args]


TABLE = {
    "pr-watch-service": ("llmorch pr-watch demo", run("pr-watch-service", "--project", "demo", "--drafts"), *every(5)),
    "pr-watch-health": ("llmorch pr-watch-health demo", run("pr-watch-health", "--project", "demo"), *every(15)),
    "worker-pool": ("llmorch worker-pool demo", run("worker-pool", "--project", "demo"), *every(2)),
    "worker-pool-health": ("llmorch worker-pool-health demo", run("worker-pool-health", "--project", "demo"), *every(15)),
    "tribunal-worker": ("llmorch tribunal-worker demo", run("tribunal-worker", "--project", "demo"), *every(30)),
    "merge-review": ("llmorch merge-review demo", run("merge-review", "--project", "demo"), *daily(2, 30)),
    "ci-watch": ("llmorch ci-watch demo", run("ci-watch", "--project", "demo"), *every(1)),
    "escape-loop nightly": ("llmorch escape-loop nightly demo", run("escape-loop", "nightly", "--project", "demo"),
                            *daily(3, 30)),
    "escape-loop weekly": ("llmorch escape-loop weekly demo", run("escape-loop", "weekly", "--project", "demo"),
                           "<DaysOfWeek><Sunday /></DaysOfWeek>", "OnCalendar=Sun *-*-* 04:00:00", "0 4 * * 0 ",
                           {"StartCalendarInterval": {"Weekday": 0, "Hour": 4, "Minute": 0}}),
    "dispatch resume-lost": ("llmorch dispatch-resume demo", run("dispatch", "resume-lost", "--project", "demo"),
                             "<Delay>PT2M</Delay>", "OnStartupSec=2min", "@reboot sleep 120 && ", {"RunAtLoad": True}),
    "weekly-cleanup": ("llmorch drift-prs demo", ["-m", "agent_tools", "weekly-cleanup", "demo", "--days", "1", "--pr"],
                       *daily(2, 0)),
    "state-backup": ("llmorch state-backup demo", ["-m", "agent_tools", "state-backup", "--project", "demo", "--apply"],
                     *daily(1, 15)),
    "coord restart": ("llmorch coord-restart demo", ["-m", "agent_tools", "coord", "restart", "--project", "demo"],
                      *every(10)),
    "prune": ("llmorch prune demo", ["-m", "agent_tools", "tidy", "--scheduled", "--project", "demo", "--apply"],
              *daily(5, 15)),
}
WINDOWS_TAIL = {"pr-watch-health": ["scripts/pr_watch_alert.ps1", "-Project", "demo", "-Python", PY]}
POSIX_TAIL = {"pr-watch-health": ["scripts/pr_watch_alert.py", "--project", "demo", "--python", PY]}
SCHEDULE_KEYS = ("RunAtLoad", "StartInterval", "StartCalendarInterval")


def plan_of(key, os_name):
    if key == "prune":
        return prune_install.plans("demo", python=PY, os_name=os_name)
    return job_install.plans(key, "demo", os_name, python=PY)


def tail_of(argv, n):
    return [a.replace(chr(92), "/").replace(str(job_install.REPO.as_posix()) + "/", "") for a in argv[-n:]]


class EveryInstall(unittest.TestCase):
    def test_the_table_names_every_job(self):
        self.assertEqual(set(TABLE) - {"prune"}, set(job_install.JOBS))

    def test_each_job_on_windows(self):
        for key, (name, tail, xml_text, _, _, _) in TABLE.items():
            with self.subTest(key):
                [plan] = plan_of(key, "windows")
                (file, xml), = plan.files
                self.assertEqual((plan.job, file), (name, name.replace(" ", "_") + ".xml"))
                self.assertEqual(plan.commands, [subprocess.list2cmdline(["schtasks", "/Create", "/F", "/TN", name,
                                                                          "/XML", file])])
                self.assertIn(xml_text, xml)
                task = ET.fromstring(xml.split(chr(10), 1)[1])
                self.assertEqual(task.find(".//t:Command", NS).text, "conhost.exe")
                args = task.find(".//t:Arguments", NS).text
                want = WINDOWS_TAIL.get(key, tail)
                self.assertEqual(tail_of(args.split(" "), len(want)), want)

    def test_each_job_on_linux(self):
        for key, (name, tail, _, timer_line, cron_when, _) in TABLE.items():
            with self.subTest(key):
                tail = POSIX_TAIL.get(key, tail)
                [plan] = plan_of(key, "linux")
                unit = schedule_os.slug(name)
                files = dict(plan.files)
                self.assertEqual((plan.job, sorted(files)), (name, [unit + ".service", unit + ".timer"]))
                self.assertIn(timer_line, files[unit + ".timer"].splitlines())
                self.assertIn(f"X-Llmorch-Name={name}", files[unit + ".timer"])
                self.assertIn("Type=oneshot", files[unit + ".service"])
                self.assertNotIn("Restart=", files[unit + ".service"])
                exec_line = next(x for x in files[unit + ".service"].splitlines() if x.startswith("ExecStart="))
                self.assertEqual(tail_of(shlex.split(exec_line[len("ExecStart="):]), len(tail)), tail)
                self.assertTrue(plan.cron.startswith(cron_when), plan.cron)
                self.assertTrue(plan.cron.endswith(" ".join(tail[-3:]) + " # llmorch-job: " + name), plan.cron)
                self.assertEqual(plan.commands[-1], f"systemctl --user enable --now {unit}.timer")

    def test_each_job_on_macos(self):
        for key, (name, tail, _, _, _, when) in TABLE.items():
            with self.subTest(key):
                tail = POSIX_TAIL.get(key, tail)
                [plan] = plan_of(key, "macos")
                (file, text), = plan.files
                body = plistlib.loads(text.encode("utf-8"))
                self.assertEqual((body["ServiceDescription"], file), (name, f"com.llmorch.{schedule_os.slug(name)}.plist"))
                self.assertEqual(tail_of(body["ProgramArguments"], len(tail)), tail)
                self.assertEqual({k: body[k] for k in SCHEDULE_KEYS if k in body}, when)

    def test_a_repeating_job_takes_one_lock_under_cron(self):
        [plan] = plan_of("ci-watch", "linux")
        self.assertIn("flock -n /tmp/llmorch-ci-watch-demo.lock", plan.cron)

    def test_pr_watch_names_the_logged_off_step(self):
        [plan] = plan_of("pr-watch-service", "windows")
        self.assertIn('schtasks /Change /TN "llmorch pr-watch demo" /RU <user> /RP *', plan.notes[-1])


class Apply(unittest.TestCase):
    def install(self, key, os_name, fake, tmp, *more):
        with mock.patch.object(schedule_os, "current_os", return_value=os_name):
            return job_install.install(key, "demo", True, os_name, run=fake, home=Path(tmp), which=fake.which)

    def test_linux_enables_the_timer(self):
        fake = FakeOS()
        with tempfile.TemporaryDirectory() as tmp:
            self.install("ci-watch", "linux", fake, tmp)
            self.assertTrue((Path(tmp) / ".config/systemd/user/llmorch-ci-watch-demo.timer").is_file())
        self.assertEqual(fake.units, {"llmorch-ci-watch-demo": "enabled"})

    def test_linux_without_systemctl_writes_the_crontab_line(self):
        fake = FakeOS(have=("crontab",))
        with tempfile.TemporaryDirectory() as tmp:
            self.install("dispatch resume-lost", "linux", fake, tmp)
        self.assertTrue(fake.cron.startswith("@reboot sleep 120 && "), fake.cron)
        self.assertTrue(fake.cron.rstrip().endswith("# llmorch-job: llmorch dispatch-resume demo"))

    def test_macos_bootstraps_the_agent(self):
        fake = FakeOS()
        with tempfile.TemporaryDirectory() as tmp:
            self.install("escape-loop weekly", "macos", fake, tmp)
        self.assertEqual(fake.loaded, {"com.llmorch.llmorch-escape-loop-weekly-demo"})

    def test_prune_registers_through_the_same_backends(self):
        fake = FakeOS()
        with tempfile.TemporaryDirectory() as tmp, mock.patch.object(schedule_os, "current_os", return_value="linux"):
            prune_install.register("demo", "linux", run=fake, home=Path(tmp), which=fake.which)
        self.assertEqual(fake.units, {"llmorch-prune-demo": "enabled"})

    def test_apply_for_another_os_is_refused(self):
        with mock.patch.object(schedule_os, "current_os", return_value="windows"):
            with self.assertRaises(schedule_os.ScheduleError):
                job_install.install("worker-pool", "demo", True, "linux", run=FakeOS())


class EnvFile(unittest.TestCase):
    """Off Windows a scheduled job gets PATH and the llmorch variables from the env file register writes."""

    ENV = {"PATH": "/opt/bin:/usr/bin", "LLMORC_GH_TOKEN": "ghp_x", "LLMORCH_PROJECTS_FILE": "/p/projects.json",
           "LLMORCH_RECORDS_DIR": "/r", "HOME": "/home/u", "LLMORCH_OTHER": "no"}

    def register(self, os_name, fake, tmp, environ=None):
        plans = job_install.plans("worker-pool", "demo", os_name, python=PY)
        return schedule_os.register(plans, os_name, fake, Path(tmp), fake.which, uid=501,
                                    environ=self.ENV if environ is None else environ)

    def test_linux_units_read_the_env_file_register_writes_with_path_and_the_three_variables(self):
        fake = FakeOS()
        with tempfile.TemporaryDirectory() as tmp:
            self.register("linux", fake, tmp)
            unit = (Path(tmp) / ".config/systemd/user/llmorch-worker-pool-demo.service").read_text(encoding="utf-8")
            self.assertIn("EnvironmentFile=-%h/.config/llmorch/env\n", unit)
            self.assertEqual(schedule_os.read_env(Path(tmp)), {k: v for k, v in self.ENV.items()
                                                               if k in ("PATH", *schedule_os.ENV_VARS)})
            if os.name != "nt":
                self.assertEqual(schedule_os.env_path(Path(tmp)).stat().st_mode & 0o777, 0o600)

    def test_crontab_lines_source_the_env_file_before_the_command(self):
        fake = FakeOS(have=("crontab", "flock"))
        with tempfile.TemporaryDirectory() as tmp:
            self.register("linux", fake, tmp)
            self.assertTrue(schedule_os.env_path(Path(tmp)).is_file())
        self.assertIn('*/2 * * * * set -a; [ -r "$HOME/.config/llmorch/env" ] && . "$HOME/.config/llmorch/env"; set +a; cd ',
                      fake.cron)

    def test_a_macos_plist_carries_path_and_the_files_but_never_the_token(self):
        fake = FakeOS()
        with tempfile.TemporaryDirectory() as tmp:
            self.register("macos", fake, tmp)
            [path] = (Path(tmp) / "Library/LaunchAgents").glob("*.plist")
            body = plistlib.loads(path.read_bytes())
            self.assertEqual(schedule_os.read_env(Path(tmp))["LLMORC_GH_TOKEN"], "ghp_x")
        self.assertEqual(body["EnvironmentVariables"], {"PATH": "/opt/bin:/usr/bin", "LLMORCH_PROJECTS_FILE": "/p/projects.json",
                                                        "LLMORCH_RECORDS_DIR": "/r"})

    def test_a_rerun_without_the_token_keeps_the_stored_one_and_a_quote_is_refused(self):
        fake = FakeOS()
        with tempfile.TemporaryDirectory() as tmp:
            self.register("linux", fake, tmp)
            self.register("linux", fake, tmp, {"PATH": "/new"})
            self.assertEqual(schedule_os.read_env(Path(tmp))["LLMORC_GH_TOKEN"], "ghp_x")
            self.assertEqual(schedule_os.read_env(Path(tmp))["PATH"], "/new")
            with self.assertRaisesRegex(schedule_os.ScheduleError, "PATH holds a single quote"):
                self.register("linux", fake, tmp, {"PATH": "/it's"})

    def test_windows_writes_no_env_file(self):
        fake = mock.Mock(return_value=subprocess.CompletedProcess([], 0, "", ""))
        with tempfile.TemporaryDirectory() as tmp:
            self.register("windows", fake, tmp)
            self.assertFalse(schedule_os.env_path(Path(tmp)).exists())

    def test_off_windows_the_token_falls_back_to_the_env_file_and_on_windows_it_does_not(self):
        from tasks import dispatch_env, pr_service
        with tempfile.TemporaryDirectory() as tmp:
            schedule_os.write_env(Path(tmp), {"LLMORC_GH_TOKEN": "ghp_s"})
            with mock.patch.object(schedule_os, "env_path", return_value=schedule_os.env_path(Path(tmp))), \
                    mock.patch.dict(os.environ, {}, clear=False):
                os.environ.pop("LLMORC_GH_TOKEN", None)
                with mock.patch.object(os, "name", "posix"):
                    self.assertEqual((pr_service.token(), dispatch_env.stored_review_token()), ("ghp_s", "ghp_s"))
                with mock.patch.object(os, "name", "nt"):
                    self.assertEqual(schedule_os.stored_token(), "")


class Cli(unittest.TestCase):
    def main(self, *argv):
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            code = cli.main(list(argv))
        return code, out.getvalue()

    def test_each_command_prints_its_job(self):
        for argv, unit in ((["worker-pool"], "llmorch-worker-pool-demo"), (["escape-loop", "weekly"], "llmorch-escape-loop-weekly-demo"),
                           (["pr-watch-service"], "llmorch-pr-watch-demo"), (["merge-review"], "llmorch-merge-review-demo")):
            with self.subTest(argv[0]):
                code, out = self.main(*argv, "--project", "demo", "--install", "--os", "linux")
                self.assertEqual(code, 0)
                self.assertIn(f"--- {unit}.timer", out)

    def test_a_refused_apply_exits_one_with_the_reason(self):
        other = "linux" if schedule_os.current_os() != "linux" else "macos"
        code, out = self.main("ci-watch", "--project", "demo", "--install", "--os", other, "--apply")
        self.assertEqual(code, 1)
        self.assertIn("registers on this machine", out)


if __name__ == "__main__":
    unittest.main()
