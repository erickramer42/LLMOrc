"""Services off Windows: the process table from ps, the landing restart, the GPU hold, cron's run now, notices and launchers, each through a fake."""

import clean_env  # noqa: F401  # isort: skip
import contextlib
import io
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from agent_tools import land, lane_config, lane_open, posix_ps, reap_table, schedule_os, tidy_copies, ui_run  # noqa: E402
from llmorch import gpu_task  # noqa: E402
from mcp_server import lifecycle  # noqa: E402
from plugin.hooks import common, notice_cmd  # noqa: E402
from scripts import aag_launch  # noqa: E402
from tasks import services_install  # noqa: E402

PS = """    1     0     1 Sat Dec 26 21:17:18 2026  2048 /sbin/launchd
  412     1   412 Sun Dec 27 08:05:01 2026 10240 /usr/bin/python3 -m tasks worker-pool --project x
  413   412   412 Sun Dec 27 08:05:02 2026   512 sleep 5
garbage line
"""
CRON = ("*/5 * * * * set -a; cd /r && flock -n /tmp/u.lock python w x # llmorch-job: llmorch worker-pool\n"
        "@reboot sleep 120 && set -a; cd /r && python z # llmorch-job: llmorch dispatch-resume\n")


def ran(stdout="", code=0, seen=None):
    def run(argv, **kw):
        if seen is not None:
            seen.append(argv)
        return subprocess.CompletedProcess(argv, code, stdout, "")
    return run


class ProcessTable(unittest.TestCase):
    def test_ps_rows_become_the_reap_table_with_started_and_megabytes(self):
        with mock.patch.object(reap_table, "WINDOWS", False):
            procs = reap_table.parse(reap_table.read_table(ran(PS)))
        self.assertEqual([(p.pid, p.ppid, p.name) for p in procs], [(1, 0, "launchd"), (412, 1, "python3"), (413, 412, "sleep")])
        self.assertEqual(procs[1].command, "/usr/bin/python3 -m tasks worker-pool --project x")
        self.assertEqual(procs[1].mb, 10.0)
        self.assertLess(procs[0].started, procs[1].started)

    def test_an_unreadable_ps_names_the_fix_and_matching_skips_this_process(self):
        with mock.patch.object(reap_table, "WINDOWS", False), self.assertRaisesRegex(reap_table.ReapError, "install ps"):
            reap_table.read_table(ran("", 1))
        self.assertIsNone(posix_ps.pids_matching("x", ran("", 1)))
        self.assertEqual(posix_ps.pids_matching("worker-pool", ran(PS)), [412])


class Landing(unittest.TestCase):
    def lander(self, ps, kill, scheduler, calls):
        def run(argv, cwd, env=None):
            calls.append(argv)
            return 0, "HEAD\n" if argv[:2] == ["git", "rev-parse"] else ""
        proj = SimpleNamespace(name="llmorch", root=Path("m"), github="o/r")
        cfg = land.Config("t", (("worker", "worker-pool", "llmorch worker-pool"),), ("tasks/",))
        out = []
        item = land.Lander(proj, cfg, "feat/x", "", True, run, lambda *a: None, out.append, lambda: "health", ps=ps,
                           kill=kill, scheduler=lambda: scheduler)
        item.changed, item.sha = ["tasks/a.py"], "HEAD"
        return item, out

    def test_off_windows_the_service_is_found_by_ps_ended_by_signal_and_started_by_the_scheduler(self):
        killed, calls, sched = [], [], mock.Mock()
        item, out = self.lander(lambda match: [412], killed.append, sched, calls)
        with mock.patch.object(land, "WINDOWS", False):
            item.restart()
        self.assertEqual(killed, [412])
        sched.rerun.assert_called_once_with("llmorch worker-pool")
        self.assertIn("worker: stopped 1, started", out[0])
        self.assertFalse([c for c in calls if c[0] in ("taskkill", "schtasks", "powershell")])

    def test_a_refused_signal_or_a_scheduler_without_the_job_says_what_to_do(self):
        def refuse(pid):
            raise PermissionError(pid)
        item, out = self.lander(lambda match: [7], refuse, mock.Mock(), [])
        with mock.patch.object(land, "WINDOWS", False):
            item.restart()
        self.assertIn("the stop refused for 1 of 1 processes: restart it by hand", out[0])
        sched = mock.Mock()
        sched.rerun.side_effect = schedule_os.ScheduleError("no such job")
        item, out = self.lander(lambda match: [], lambda pid: None, sched, [])
        with mock.patch.object(land, "WINDOWS", False):
            item.restart()
        self.assertIn("did not start (no such job)", out[0])


class GpuHold(unittest.TestCase):
    def hold(self, tasks, rerun_error=None):
        sched = mock.Mock()
        sched.tasks.return_value = tasks
        sched.rerun.side_effect = rerun_error
        with tempfile.TemporaryDirectory() as tmp, mock.patch.object(gpu_task, "WINDOWS", False), \
                mock.patch.object(gpu_task, "task_name", return_value="llmorch tribunal-worker"), \
                contextlib.redirect_stderr(io.StringIO()) as err:
            with gpu_task.hold("x", path=Path(tmp), scheduler=sched):
                inside = list(sched.set_enabled.call_args_list)
        return sched, inside, err.getvalue()

    def test_the_job_is_disabled_inside_the_block_and_enabled_and_run_after(self):
        sched, inside, said = self.hold({"llmorch tribunal-worker": True})
        self.assertEqual([c.args for c in inside], [("llmorch tribunal-worker", False)])
        self.assertEqual([c.args for c in sched.set_enabled.call_args_list][-1], ("llmorch tribunal-worker", True))
        sched.rerun.assert_called_once_with("llmorch tribunal-worker")
        self.assertIn("enabled and started", said)

    def test_a_disabled_job_is_left_alone_and_a_failed_restore_says_so(self):
        sched, inside, said = self.hold({"llmorch tribunal-worker": False})
        sched.set_enabled.assert_not_called()
        self.assertIn("left alone", said)
        sched, _, said = self.hold({"llmorch tribunal-worker": True}, schedule_os.ScheduleError("cron has none"))
        self.assertIn("NOT restored (cron has none)", said)


class CronRerun(unittest.TestCase):
    def test_the_crontab_line_command_runs_detached_without_its_schedule_or_sleep(self):
        spawned = []
        cron = schedule_os.Crontab(ran(CRON), lambda argv, **kw: spawned.append((argv, kw)))
        cron.rerun("llmorch worker-pool")
        cron.rerun("llmorch dispatch-resume")
        self.assertEqual([a[2] for a, _ in spawned], ["set -a; cd /r && flock -n /tmp/u.lock python w x", "set -a; cd /r && python z"])
        self.assertTrue(spawned[0][1]["start_new_session"])
        with self.assertRaisesRegex(schedule_os.ScheduleError, "no run now"):
            cron.rerun("other")

    def test_a_crontab_with_flock_lines_needs_flock_at_register(self):
        item = schedule_os.plan("linux", "llmorch worker-pool", ["python", "w"], None, Path("/r"), every=5)
        with tempfile.TemporaryDirectory() as tmp, self.assertRaisesRegex(schedule_os.ScheduleError, "flock"):
            schedule_os.register([item], "linux", ran(""), Path(tmp), which=lambda n: "/bin/crontab" if n == "crontab" else None)


class Lifecycle(unittest.TestCase):
    def test_off_windows_restart_runs_the_job_through_the_scheduler(self):
        sched = mock.Mock()
        with tempfile.TemporaryDirectory() as tmp, mock.patch.object(lifecycle, "WINDOWS", False):
            code, said = lifecycle.restart(Path(tmp) / "p.pid", scan=lambda: [], scheduler=sched)
            sched.rerun.assert_called_once_with(lifecycle.TASK)
            sched.rerun.side_effect = schedule_os.ScheduleError("none")
            bad = lifecycle.restart(Path(tmp) / "p.pid", scan=lambda: [], scheduler=sched)
        self.assertEqual(code, 0)
        self.assertIn("started the job", said)
        self.assertEqual(bad[0], 1)


class Installs(unittest.TestCase):
    def test_the_keeper_is_left_out_off_windows_and_says_so(self):
        lines = services_install.install(False, python="py", os_name="linux", projects=[])
        self.assertIn(services_install.NO_KEEPER, lines)
        self.assertNotIn("lumo-keeper", "\n".join(lines[1:]))
        self.assertIn("llmorch mcp-http", "\n".join(lines))
        self.assertIn("llmorch lumo-keeper", services_install.definitions("py", projects=[]))


class Notices(unittest.TestCase):
    def test_each_platform_names_its_tool_and_none_means_no_notice(self):
        have = lambda name: "/bin/" + name
        self.assertEqual(notice_cmd.argv("t", "m", "linux", have), ["notify-send", "--", "t", "m"])
        self.assertEqual(notice_cmd.argv("t", "m", "darwin", have)[:2], ["osascript", "-e"])
        self.assertIsNone(notice_cmd.argv("t", "m", "linux", lambda n: None))
        self.assertIsNone(notice_cmd.argv("t", "m", "win32", have))

    def test_the_hook_notice_runs_notify_send_on_linux_and_never_raises(self):
        with mock.patch.dict("os.environ", {}), mock.patch("sys.platform", "linux"), \
                mock.patch.object(notice_cmd, "argv", return_value=["notify-send", "--", "a", "b"]), \
                mock.patch("subprocess.run", return_value=mock.Mock(returncode=0)) as run:
            common.os.environ.pop("LLMORCH_NO_DESKTOP_NOTICE", None)
            common.desktop_notice("a", "b")
            self.assertEqual(run.call_args.args[0], ["notify-send", "--", "a", "b"])
            run.side_effect = OSError("gone")
            with contextlib.redirect_stderr(io.StringIO()) as err:
                common.desktop_notice("a", "b")
        self.assertIn("not shown: gone", err.getvalue())


class Launchers(unittest.TestCase):
    def test_the_first_installed_linux_terminal_wins_in_the_documented_order(self):
        chain = ["alacritty", "gnome-terminal", "konsole", "xterm", "tmux"]
        for at, name in enumerate(chain):
            with self.subTest(name):
                environ = {"TERMINAL": "alacritty"}
                got = lane_open.installed_terminal(lambda n, at=at: n if n in chain[at:] else None, environ)
                self.assertEqual(got[0], name)
        self.assertIsNone(lane_open.installed_terminal(lambda n: None, {}))

    def test_aag_launch_starts_the_script_detached_in_a_worktree_of_origin_main(self):
        calls, started = [], {}

        def run(argv, **kw):
            calls.append(argv[3:])
            return subprocess.CompletedProcess(argv, 0, "a" * 40 + "\n", "")

        def popen(argv, **kw):
            started.update(argv=argv, kw=kw)
            return SimpleNamespace(pid=77)
        with tempfile.TemporaryDirectory() as tmp:
            body = Path(tmp) / "body.md"
            body.write_text("x", encoding="utf-8")
            said = aag_launch.launch(5, "b" * 40, body, "inbox", "p", "py", Path(tmp), {"LLMORCH_RECORDS_DIR": tmp + "/r", "LLMORC_GH_TOKEN": "t"},
                                     run, popen, 1000.0, Path(tmp) / "trees")
            self.assertTrue((Path(tmp) / "r" / "approve_at_green").is_dir())
        self.assertIn("pid 77 at origin/main " + "a" * 12, said)
        self.assertEqual(calls[0][:3], ["fetch", "--quiet", "--no-tags"])
        self.assertEqual(started["argv"][:3], ["py", "scripts/approve_at_green.py", "5"])
        self.assertIn("--project", started["argv"])
        with self.assertRaisesRegex(aag_launch.LaunchError, "40-character"):
            aag_launch.launch(5, "abc", body, "i", None, "py")


class Config(unittest.TestCase):
    def proj(self, tmp, lanes):
        (Path(tmp) / "lanes.json").write_text(lanes, encoding="utf-8")
        return SimpleNamespace(profile=Path(tmp))

    def test_wsl_is_optional_and_without_it_only_the_host_is_tidied(self):
        with tempfile.TemporaryDirectory() as tmp:
            proj = self.proj(tmp, '{"copies": {"dir": "$HOME/src", "host_env": "H"}}')
            copies = tidy_copies.of(proj)
        self.assertEqual((copies.wsl, copies.targets), ((), (tidy_copies.HOST,)))
        self.assertIn("the host goes", tidy_copies.suffix(copies, "w/x"))
        self.assertEqual(tidy_copies.Copies("$HOME/s", ("w",)).targets, (tidy_copies.WSL, tidy_copies.HOST))

    def test_the_build_root_comes_from_the_named_variable_when_it_is_set(self):
        text = '{"build_home": {"root": "X:/b", "root_env": "BH_ROOT", "trees": ["build"]}}'
        with tempfile.TemporaryDirectory() as tmp:
            proj = self.proj(tmp, text)
            with mock.patch.dict("os.environ", {"BH_ROOT": "/data/b"}):
                self.assertEqual(lane_config.build_home(proj)["root"], "/data/b")
            with mock.patch.dict("os.environ", {"BH_ROOT": ""}):
                self.assertEqual(lane_config.build_home(proj)["root"], "X:/b")

    def test_the_font_folder_is_the_variable_then_the_windows_folder_then_none(self):
        self.assertEqual(ui_run.font_dir({"QT_QPA_FONTDIR": "/f"}, False), {"QT_QPA_FONTDIR": "/f"})
        self.assertEqual(ui_run.font_dir({}, True), {"QT_QPA_FONTDIR": "C:/Windows/Fonts"})
        self.assertEqual(ui_run.font_dir({}, False), {})


class Modes(unittest.TestCase):
    def test_every_script_with_a_shebang_is_executable(self):
        done = subprocess.run(["git", "ls-files", "-s", "scripts"], cwd=REPO_ROOT, capture_output=True, text=True, check=False)
        if done.returncode:
            self.skipTest("not a git checkout")
        loose = []
        for line in done.stdout.splitlines():
            mode, path = line.split()[0], line.split("\t", 1)[1]
            if mode != "100755" and (REPO_ROOT / path).read_bytes()[:2] == b"#!":
                loose.append(path)
        self.assertEqual(loose, [], "run git update-index --chmod=+x on each")


if __name__ == "__main__":
    unittest.main()
