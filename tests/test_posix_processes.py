"""Process groups, detach, kill and the ps-based readers on a machine with no /proc: each read goes through a fake."""

import clean_env  # noqa: F401  # isort: skip
import json
import os
import signal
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

from agent_tools import build_home, build_lock, capacity, posix_ps, push_notice  # noqa: E402
from mcp_server import lifecycle  # noqa: E402
from tasks import dispatch_budget, dispatch_detach, dispatch_job, dispatch_run, dispatch_stop, gh_webhook_service  # noqa: E402
from tests.dispatch_fakes import make_config  # noqa: E402

VM_STAT = """Mach Virtual Memory Statistics: (page size of 16384 bytes)
Pages free:                               1000.
Pages active:                             5000.
Pages inactive:                           2000.
Pages speculative:                         500.
Pages purgeable:                           100.
Pages stored in compressor:               9999.
"""
SERVER = "/usr/bin/python3 -m mcp_server --http --port 8765"


def ps(stdout="", code=0, stderr="", seen=None):
    def run(argv, **kw):
        if seen is not None:
            seen.append((argv, kw))
        return subprocess.CompletedProcess(argv, code, stdout, stderr)
    return run


def by_tool(table):
    def run(argv, **kw):
        out = table.get(argv[0], "")
        return subprocess.CompletedProcess(argv, 0 if out is not None else 1, out or "", "")
    return run


class NoProc(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.gone = Path(tmp.name) / "proc"


class PosixReaders(NoProc):
    def test_ps_is_read_in_the_c_locale_and_a_missing_tool_gives_nothing(self):
        seen = []
        self.assertEqual(posix_ps.parent_of(7, ps(" 41\n", seen=seen)), 41)
        self.assertEqual(seen[0][0], ["ps", "-o", "ppid=", "-p", "7"])
        self.assertEqual(seen[0][1]["env"]["LC_ALL"], "C")
        for name, run in (("no such process", ps("", 1)), ("no ps", mock.Mock(side_effect=FileNotFoundError())),
                          ("timeout", mock.Mock(side_effect=subprocess.TimeoutExpired("ps", 10))), ("junk", ps("x\n"))):
            with self.subTest(name):
                self.assertIsNone(posix_ps.parent_of(7, run))

    def test_the_command_line_of_a_process_is_read_with_ps(self):
        seen = []
        self.assertEqual(posix_ps.args_of(9, ps(SERVER + "\n", seen=seen)), SERVER)
        self.assertEqual(seen[0][0], ["ps", "-o", "args=", "-p", "9"])
        self.assertIsNone(posix_ps.args_of(9, ps("", 1)))

    def test_the_process_table_holds_each_pid_under_its_parent_and_skips_junk_rows(self):
        text = "    1     0 /sbin/launchd\n 4242     1 /usr/bin/git\n  77  4242 /Applications/My App/prog\nbad row\n"
        self.assertEqual(posix_ps.table(ps(text)), {1: (0, "/sbin/launchd"), 4242: (1, "/usr/bin/git"), 77: (4242, "/Applications/My App/prog")})
        self.assertEqual(posix_ps.table(ps("", 1)), {})

    def test_a_working_directory_at_or_below_the_path_counts_and_a_sibling_does_not(self):
        with tempfile.TemporaryDirectory() as tmp:
            home = os.path.realpath(tmp)
            for name, listing, want in (("inside", f"p5\nfcwd\nn{home}{os.sep}sub\n", True), ("at it", f"p5\nfcwd\nn{home}\n", True),
                                        ("sibling", f"p5\nfcwd\nn{home}x\n", False), ("none", "", False)):
                with self.subTest(name):
                    self.assertEqual(posix_ps.users(tmp, ps(listing)), want)

    def test_lsof_missing_timed_out_failed_or_silent_cannot_tell_and_exit_1_with_output_is_read(self):
        with tempfile.TemporaryDirectory() as tmp:
            home = os.path.realpath(tmp)
            for name, run in (("no lsof", mock.Mock(side_effect=FileNotFoundError())),
                              ("timeout", mock.Mock(side_effect=subprocess.TimeoutExpired("lsof", 10))),
                              ("exit 2", ps(f"p5\nfcwd\nn{home}\n", 2)), ("exit 1, no output", ps("", 1, "lsof: denied"))):
                with self.subTest(name):
                    self.assertIsNone(posix_ps.users(tmp, run))
            self.assertTrue(posix_ps.users(tmp, ps(f"p5\nfcwd\nn{home}\n", 1, "lsof: some processes not read")))
            self.assertFalse(posix_ps.users(tmp, ps("p5\nfcwd\nn/elsewhere\n", 1)))

    def test_free_memory_adds_the_reclaimable_pages_and_never_passes_the_machine_total(self):
        got = posix_ps.free_gb(by_tool({"vm_stat": VM_STAT, "sysctl": str(2 ** 33) + "\n"}))
        self.assertEqual(got, (1000 + 2000 + 500 + 100) * 16384 / 2 ** 30)
        self.assertEqual(posix_ps.free_gb(by_tool({"vm_stat": VM_STAT, "sysctl": "16384\n"})), 16384 / 2 ** 30)
        self.assertGreater(posix_ps.free_gb(by_tool({"vm_stat": VM_STAT})), 0)
        self.assertIsNone(posix_ps.free_gb(by_tool({"vm_stat": None})))
        self.assertIsNone(posix_ps.free_gb(by_tool({"vm_stat": "no pages here\n"})))

    def test_cpu_times_are_the_idle_and_the_total_ticks(self):
        self.assertEqual(posix_ps.cpu_times(lambda: (10, 20, 60, 10)), (60, 100))
        self.assertIsNone(posix_ps.cpu_times(lambda: None))


class FromPs(NoProc):
    def test_the_client_is_named_while_ps_says_the_runner_is_its_parent(self):
        rec = {"client_pid": 9, "runner_pid": 4242}
        with mock.patch.object(dispatch_stop, "sys", SimpleNamespace(platform="darwin")):
            self.assertEqual(dispatch_stop.client_of(rec, self.gone, ps("4242\n")), 9)
            self.assertIsNone(dispatch_stop.client_of(rec, self.gone, ps("1\n")))
            self.assertIsNone(dispatch_stop.client_of(rec, self.gone, ps("", 1)))
            self.assertIsNone(dispatch_stop.client_of({"runner_pid": 4242}, self.gone, ps("4242\n")))

    def test_the_client_is_named_from_proc_where_there_is_one(self):
        (self.gone / "9").mkdir(parents=True)
        (self.gone / "9" / "stat").write_text("9 (python) S 4242 1 1 0", encoding="utf-8")
        with mock.patch.object(dispatch_stop, "sys", SimpleNamespace(platform="linux")):
            self.assertEqual(dispatch_stop.client_of({"client_pid": 9, "runner_pid": 4242}, self.gone, ps("1\n")), 9)

    def test_the_command_line_and_the_server_list_come_from_ps(self):
        seen = []
        with mock.patch.object(lifecycle, "WINDOWS", False), mock.patch.object(lifecycle, "PROC", self.gone):
            with mock.patch.object(lifecycle.subprocess, "run", ps(SERVER + "\n", seen=seen)):
                self.assertEqual(lifecycle.command_line(4242), SERVER)
            self.assertEqual((seen[0][0], seen[0][1]["env"]["LC_ALL"]), (["ps", "-o", "args=", "-p", "4242"], "C"))
            with mock.patch.object(lifecycle.subprocess, "run", ps("", 1)):
                self.assertIsNone(lifecycle.command_line(4242))
            for name, run in (("failed", ps("", 2, "denied")), ("no ps", mock.Mock(side_effect=FileNotFoundError())),
                              ("timeout", mock.Mock(side_effect=subprocess.TimeoutExpired("ps", 30))),
                              ("exit 1 with a message", ps("", 1, "ps: illegal option"))):
                with self.subTest(name), mock.patch.object(lifecycle.subprocess, "run", run):
                    self.assertRaises(lifecycle.Unreadable, lifecycle.command_line, 4242)
            listing = f"  41236 {SERVER}\n   77 /usr/bin/python3 -m mcp_server\n   88 /bin/zsh\n{os.getpid()} {SERVER}\n"
            with mock.patch.object(lifecycle.subprocess, "run", ps(listing, seen=seen)):
                self.assertEqual(lifecycle.servers(), [41236])
            self.assertEqual(seen[-1][0], ["ps", "-eo", "pid=,args="])
            with mock.patch.object(lifecycle.subprocess, "run", ps("", 1, "denied")):
                self.assertRaises(lifecycle.Unreadable, lifecycle.servers)

    def test_a_server_that_leads_its_group_is_ended_with_its_children_and_any_other_alone(self):
        with mock.patch.object(lifecycle, "WINDOWS", False), mock.patch.object(lifecycle.os, "getpgrp", create=True, return_value=1), \
                mock.patch.object(lifecycle.os, "killpg", create=True) as killpg, mock.patch.object(lifecycle.os, "kill") as kill:
            with mock.patch.object(lifecycle.os, "getpgid", create=True, return_value=500):
                self.assertTrue(lifecycle.kill(500))
            killpg.assert_called_once_with(500, signal.SIGTERM)
            kill.assert_not_called()
            for name, group in (("another group", 7), ("this process's own group", 1)):
                with self.subTest(name), mock.patch.object(lifecycle.os, "getpgid", create=True, return_value=group):
                    killpg.reset_mock()
                    self.assertTrue(lifecycle.kill(500 if group == 7 else 1))
                    killpg.assert_not_called()
            with mock.patch.object(lifecycle.os, "getpgid", create=True, side_effect=ProcessLookupError()):
                self.assertFalse(lifecycle.kill(500))

    def test_the_process_table_comes_from_ps_when_there_is_no_proc(self):
        seen = []
        with mock.patch.object(push_notice.os, "name", "posix"):
            table = push_notice.process_table(self.gone, ps("  50 1 /usr/bin/git\n  60 50 /usr/bin/python3\n", seen=seen))
        self.assertEqual(seen[0][0], ["ps", "-axo", "pid=,ppid=,comm="])
        self.assertEqual(push_notice.client_pid(table, 60), 50)
        self.assertEqual(push_notice.client_pid(table, 50), 0)

    def test_the_process_table_comes_from_proc_where_there_is_one(self):
        (self.gone / "60").mkdir(parents=True)
        (self.gone / "60" / "stat").write_text("60 (python) S 50 1 1 0", encoding="utf-8")
        with mock.patch.object(push_notice.os, "name", "posix"):
            self.assertEqual(push_notice.process_table(self.gone, ps("", 1)), {60: (50, "python")})

    def test_a_build_home_is_in_use_by_a_working_directory_lsof_names(self):
        with tempfile.TemporaryDirectory() as tmp:
            listing = f"p5\nfcwd\nn{os.path.realpath(tmp)}\n"
            with mock.patch.object(build_home.os, "name", "posix"):
                self.assertTrue(build_home._users(Path(tmp), str(self.gone), ps(listing)))
                self.assertFalse(build_home._users(Path(tmp), str(self.gone), ps("p5\nfcwd\nn/elsewhere\n")))
                self.assertIsNone(build_home._users(Path(tmp), str(self.gone), mock.Mock(side_effect=FileNotFoundError())))

    def test_free_memory_comes_from_vm_stat_when_there_is_no_proc_and_from_proc_where_there_is_one(self):
        run = by_tool({"vm_stat": VM_STAT, "sysctl": str(2 ** 40) + "\n"})
        want = (1000 + 2000 + 500 + 100) * 16384 / 2 ** 30
        meminfo = self.gone / "meminfo"
        with mock.patch.object(dispatch_job, "sys", SimpleNamespace(platform="darwin")), \
                mock.patch.object(build_lock.os, "name", "posix"):
            self.assertEqual(dispatch_job.free_gb(meminfo, run), want)
            self.assertEqual(build_lock.system_free_gb(meminfo, run), want)
            self.assertIsNone(build_lock.system_free_gb(meminfo, by_tool({"vm_stat": None})))
            self.gone.mkdir()
            meminfo.write_text("MemTotal: 9 kB\nMemAvailable:    2097152 kB\n", encoding="utf-8")
            self.assertEqual(dispatch_job.free_gb(meminfo, run), 2.0)
            self.assertEqual(build_lock.system_free_gb(meminfo, run), 2.0)

    def test_cpu_times_on_macos_are_the_host_ticks(self):
        with mock.patch.object(capacity, "sys", SimpleNamespace(platform="darwin")), \
                mock.patch.object(posix_ps, "host_cpu_ticks", return_value=(10, 20, 60, 10)):
            self.assertEqual(capacity.cpu_times(), (60, 100))
            self.assertEqual(capacity.cpu_idle(capacity.cpu_times, lambda s: None), None)

    def test_the_start_time_is_asked_of_ps_in_the_c_locale_off_windows_only(self):
        seen = []
        out = ps("Mon Jun  1 10:00:00 2026\n", seen=seen)
        with mock.patch.object(gh_webhook_service, "WINDOWS", False):
            self.assertEqual(gh_webhook_service.process_started(7, out).year, 2026)
        self.assertEqual((seen[0][0], seen[0][1]["env"]["LC_ALL"]), (["ps", "-o", "lstart=", "-p", "7"], "C"))
        seen.clear()
        with mock.patch.object(gh_webhook_service, "WINDOWS", True):
            self.assertIsNone(gh_webhook_service.process_started(7, ps("not a time\n", seen=seen)))
        self.assertNotIn("env", seen[0][1])

    def test_the_start_time_on_windows_is_win32_process_creation_date_in_one_call(self):
        """Get-Process gives no StartTime for another session's process; Win32_Process gives its CreationDate."""
        want = ["powershell", "-NoProfile", "-Command",
                "(Get-CimInstance Win32_Process -Filter 'ProcessId=7').CreationDate.ToString('o')"]
        rows = [("a round-trip date", "2026-12-28T00:34:33.7431610-06:00\n", 0, (2026, 12, 28, 0, 34, 33)),
                ("a pid that does not exist", "", 1, None),
                ("a date that does not parse", "not a time\n", 0, None)]
        for label, stdout, code, when in rows:
            with self.subTest(label), mock.patch.object(gh_webhook_service, "WINDOWS", True):
                seen = []
                got = gh_webhook_service.process_started(7, ps(stdout, code, seen=seen))
                self.assertEqual([argv for argv, _ in seen], [want])
                self.assertEqual(got and got.timetuple()[:6], when)
                if got:
                    self.assertEqual(got.utcoffset().total_seconds(), -6 * 3600)


class OwnSession(unittest.TestCase):
    def test_a_start_off_windows_leads_its_own_session_and_a_start_on_windows_does_not(self):
        self.assertEqual(dispatch_detach.session_keywords("posix"), {"start_new_session": True})
        self.assertEqual(dispatch_detach.session_keywords("nt"), {})

    def test_the_detached_start_and_its_middle_process_pass_the_session_keywords(self):
        want = {} if os.name == "nt" else {"start_new_session": True}
        seen = []

        def popen(argv, **kw):
            seen.append(kw)
            return SimpleNamespace(pid=31)
        with tempfile.TemporaryDirectory() as tmp, mock.patch.object(dispatch_detach.subprocess, "Popen", popen):
            with mock.patch("builtins.print") as said:
                self.assertEqual(dispatch_detach.main([str(Path(tmp) / "x.log"), tmp, "0", "0", "echo"]), 0)
            self.assertEqual(json.loads(said.call_args.args[0]), {"pid": 31})
        self.assertEqual({k: v for k, v in seen[0].items() if k == "start_new_session"}, want)

    def test_the_runner_started_with_a_fake_popen_gets_the_session_keywords(self):
        seen = []

        def popen(argv, **kw):
            seen.append(kw)
            return SimpleNamespace(pid=32)
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            cfg = make_config(root)
            self.assertEqual(dispatch_run.detach(cfg, ["fill"], root / "log" / "x.log", popen), 32)
        self.assertEqual("start_new_session" in seen[0], os.name != "nt")

    def test_a_client_gets_its_own_session_and_on_linux_dies_with_its_runner(self):
        calls = []
        with mock.patch.object(dispatch_budget, "sys", SimpleNamespace(platform="linux")):
            keywords = dispatch_budget.own_session(lambda *a: calls.append(a))
            self.assertTrue(keywords["start_new_session"])
            keywords["preexec_fn"]()
            self.assertEqual(calls, [(dispatch_budget.PR_SET_PDEATHSIG, dispatch_budget.KILL)])
        for platform in ("darwin", "freebsd14"):
            with self.subTest(platform), mock.patch.object(dispatch_budget, "sys", SimpleNamespace(platform=platform)):
                self.assertEqual(dispatch_budget.own_session(), {"start_new_session": True})
        with mock.patch.object(dispatch_budget, "sys", SimpleNamespace(platform="win32")):
            self.assertEqual(dispatch_budget.own_session(), {})

    def test_a_trip_signals_the_clients_group_only_when_it_leads_one_other_than_the_runners(self):
        proc = mock.Mock(pid=500)
        with mock.patch.object(dispatch_budget, "sys", SimpleNamespace(platform="darwin")), \
                mock.patch.object(dispatch_budget.subprocess, "run") as run:
            for name, group, own, ended in (("leads its group", 500, 1, True), ("shares the runner's group", 1, 1, False),
                                            ("is the runner's group", 500, 500, False)):
                with self.subTest(name):
                    killpg, proc.kill = mock.Mock(), mock.Mock()
                    dispatch_budget.kill_tree(proc, killpg, mock.Mock(return_value=group), own)
                    self.assertEqual(killpg.call_args_list, [mock.call(500, dispatch_budget.KILL)] if ended else [])
                    proc.kill.assert_called_once_with()
            killpg = mock.Mock()
            dispatch_budget.kill_tree(proc, killpg, mock.Mock(side_effect=ProcessLookupError()), 1)
            killpg.assert_not_called()
            run.assert_not_called()

    def test_a_stop_ends_the_client_group_and_a_client_with_no_group_of_its_own_alone(self):
        with mock.patch.object(dispatch_stop, "sys", SimpleNamespace(platform="linux")), \
                mock.patch.object(dispatch_stop.os, "getpgrp", create=True, return_value=1), \
                mock.patch.object(dispatch_stop.os, "killpg", create=True) as killpg, mock.patch.object(dispatch_stop.os, "kill") as kill:
            with mock.patch.object(dispatch_stop.os, "getpgid", create=True, return_value=500):
                self.assertIsNone(dispatch_stop.end_group(500))
            killpg.assert_called_once_with(500, dispatch_budget.KILL)
            kill.assert_not_called()
            with mock.patch.object(dispatch_stop.os, "getpgid", create=True, return_value=1):
                self.assertIsNone(dispatch_stop.end_group(500))
            kill.assert_called_once_with(500, dispatch_budget.KILL)
            with mock.patch.object(dispatch_stop.os, "getpgid", create=True, side_effect=ProcessLookupError("no such process")):
                self.assertEqual(dispatch_stop.end_group(500), "no such process")


if __name__ == "__main__":
    unittest.main()
