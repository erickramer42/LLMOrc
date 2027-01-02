"""agent_tools turn: the per-machine queue, test lock and build slots, and a project's verify commands run through them."""

import clean_env  # noqa: F401  # isort: skip
import json
import os
import shutil
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from agent_tools import test_lock, turn  # noqa: E402
from tests.test_agent_lanes import LANES, ProjectCase, call, git  # noqa: E402

DEAD, LIVE = 999001, 999002


def alive(pid: int) -> bool:
    return pid != DEAD


class Child:
    def __init__(self, rc: int, marks: list, lock: Path):
        self.pid, self.rc, self.marks, self.lock = 4242, rc, marks, lock

    def wait(self):
        winpid = self.lock / "winpid"
        self.marks.append(winpid.read_text(encoding="utf-8").strip() if winpid.exists() else "")
        return self.rc


class LockCase(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.said = []

    def queue(self, windows=False, sleep=None, tree="/w/a") -> test_lock.Queue:
        me = test_lock.Who(LIVE, LIVE, tree, 3600.0)
        return test_lock.Queue(self.root, "verify", me, is_alive=alive, sleep=sleep or self.fail_sleep,
                               windows=windows)

    def fail_sleep(self, _):
        raise AssertionError("waited")

    def holder(self, name="verify.lock", pid=None, winpid=None, age=0.0):
        folder = self.root / name
        folder.mkdir(parents=True)
        for key, value in (("pid", pid), ("winpid", winpid)):
            if value is not None:
                (folder / key).write_text(f"{value}\n", encoding="utf-8")
        (folder / "tree").write_text("/w/other\n", encoding="utf-8")
        stamp = time.time() - age
        os.utime(folder, (stamp, stamp))
        return folder


class LockTests(LockCase):
    def test_a_free_lock_is_taken_with_the_pid_the_shell_scripts_check_and_the_tree(self):
        q = self.queue()
        q.take_lock(False, " (run)", self.said.append)
        self.assertEqual((self.root / "verify.lock" / "pid").read_text(encoding="utf-8"), f"{LIVE}\n")
        self.assertEqual((self.root / "verify.lock" / "tree").read_text(encoding="utf-8"), "/w/a (run)\n")
        self.assertEqual(list((self.root / "verify.queue").iterdir()), [])
        q.release()
        self.assertFalse((self.root / "verify.lock").exists())

    def test_whose_holder_counts_as_alive(self):
        msys = {LIVE: 4242}
        cases = [("this tool's dead winpid", dict(winpid=DEAD, pid=LIVE), False, True, msys),
                 ("this tool's live winpid", dict(winpid=LIVE), True, True, msys),
                 ("the winpid file beats the pid, live winpid and a pid not in the table", dict(winpid=LIVE, pid=DEAD), True, True, msys),
                 ("the winpid file beats the pid, dead winpid and a pid in the table", dict(winpid=DEAD, pid=LIVE), False, True, msys),
                 ("a shell holder off Windows, dead", dict(pid=DEAD), False, False, msys),
                 ("a shell holder on Windows, in the MSYS table", dict(pid=LIVE, age=7200.0), True, True, msys),
                 ("a shell holder on Windows, not in the MSYS table", dict(pid=DEAD), False, True, msys),
                 ("a shell holder on Windows, no MSYS ps, young", dict(pid=DEAD), True, True, None),
                 ("a shell holder on Windows, no MSYS ps, past stale", dict(pid=DEAD, age=7200.0), False, True, None)]
        for name, files, want, windows, table in cases:
            with self.subTest(name):
                folder = self.holder(f"{name}.lock", **files)
                me = test_lock.Who(LIVE, LIVE, "/w/a", 3600.0)
                self.assertEqual(test_lock.holder_alive(folder, me, time.time(), alive, windows, lambda table=table: table), want)

    def test_a_shell_ticket_on_windows_is_alive_by_the_msys_table_the_shells_kill_checks(self):
        path = self.root / f"100-{LIVE}"
        path.write_text("/w/x\n", encoding="utf-8")
        me = test_lock.Who(LIVE, LIVE, "/w/a", 3600.0)
        for table, want in (({LIVE: 1}, True), ({DEAD: 1}, False)):
            self.assertEqual(test_lock.ticket_alive(path, me, time.time(), alive, True, lambda table=table: table), want)
        for name, want in ((f"100-w{LIVE}-{DEAD}", True), (f"100-w{DEAD}-{LIVE}", False)):
            path = self.root / name
            path.write_text("/w/x\n", encoding="utf-8")
            self.assertEqual(test_lock.ticket_alive(path, me, time.time(), alive, True, lambda: {LIVE: 1}), want, name)

    def test_the_msys_table_is_read_again_before_a_holder_is_called_dead_and_a_missing_ps_is_looked_for_once(self):
        shown = [{}, {LIVE: 1}]
        reads = []

        def table():
            reads.append(1)
            return shown[min(len(reads) - 1, 1)]

        folder = self.holder("late.lock", pid=LIVE)
        me = test_lock.Who(LIVE, LIVE, "/w/a", 3600.0)
        self.assertTrue(test_lock.holder_alive(folder, me, time.time(), alive, True, table))
        self.assertEqual(len(reads), 2)
        saved = test_lock._program[:]
        self.addCleanup(lambda: test_lock._program.__setitem__(slice(None), saved))
        test_lock._program[:] = []
        with mock.patch.object(test_lock.shutil, "which", return_value=None) as which:
            self.assertIsNone(test_lock._ps_output())
            self.assertIsNone(test_lock._ps_output())
        self.assertEqual(which.call_count, len(test_lock.PS_PROGRAMS))

    def test_the_pid_this_tool_writes_is_the_one_the_shells_kill_0_can_check(self):
        table = {7001: os.getpid(), 7002: 55}
        cases = [("an MSYS process: its MSYS pid", {}, True, table, 7001),
                 ("the wrapper's shell pid wins", {"AGENT_TOOLS_TURN_SHELL_PID": "88"}, True, table, 88),
                 ("a native process no MSYS table lists: its own pid", {}, True, {7002: 55}, os.getpid()),
                 ("no MSYS ps: its own pid", {}, True, None, os.getpid()),
                 ("off Windows: its own pid", {}, False, table, os.getpid())]
        for name, env, windows, known, want in cases:
            with self.subTest(name):
                me = test_lock.who("/w/a", env=env, windows=windows, table=lambda known=known: known)
                self.assertEqual((me.pid, me.winpid), (want, os.getpid()))
        queue = test_lock.Queue(self.root, "verify", test_lock.who("/w/a", env={}, windows=True, table=lambda: table),
                                is_alive=alive, sleep=self.fail_sleep)
        queue.take_lock(False, "", self.said.append)
        self.assertEqual((self.root / "verify.lock" / "pid").read_text(encoding="utf-8"), "7001\n")
        self.assertTrue(queue.ticket is None and queue.held is not None)

    def test_the_msys_ps_listing_is_read_by_pid_and_windows_pid(self):
        listing = ("      PID    PPID    PGID     WINPID   TTY         UID    STIME COMMAND\n"
                   "   290396       1  290395      26616  ?         197609 00:49:54 /c/Python313/python\n"
                   "I    5    1    1     77  ?  1 00:00:01 /usr/bin/bash\n")
        self.assertEqual(test_lock.parse_table(listing), {290396: 26616, 5: 77})
        self.assertIsNone(test_lock.parse_table(""))

    def test_a_listing_no_row_of_which_parses_keeps_a_young_shell_script_holder_alive(self):
        folder = self.holder(pid=4242)
        me = test_lock.who("/w/a", env={}, windows=False)
        for listing in ("garbage", "PID PPID\nnot a row\n"):
            with self.subTest(listing):
                self.assertIsNone(test_lock.parse_table(listing))
                table = test_lock.parse_table(listing)
                self.assertTrue(test_lock.holder_alive(folder, me, time.time(), lambda pid: False, True, lambda table=table: table))

    def test_a_holder_or_ticket_whose_pid_started_after_its_file_was_written_is_gone(self):
        written = time.time()
        later, earlier = (lambda pid: written + 600), (lambda pid: written - 600)
        me = test_lock.Who(0, 0, "", 3600.0)
        folder = self.holder(winpid=4242)
        ticket = self.root / f"{time.time_ns()}-5"
        ticket.write_text("/w/x\n", encoding="utf-8")
        cases = (("winpid with no winstart", lambda s, w: test_lock.holder_alive(folder, me, written, alive, w, start_of=s)),
                 ("a shell script's pid", lambda s, w: test_lock.holder_alive(
                     self.shell_holder(), me, written, alive, w, lambda: {5: 77}, s)),
                 ("a turnpid with no start", lambda s, w: test_lock.holder_alive(
                     self.turn_holder(), me, written, alive, w, start_of=s)),
                 ("a shell script's ticket", lambda s, w: test_lock.ticket_alive(
                     ticket, me, written, alive, w, lambda: {5: 77}, s)))
        with mock.patch.object(test_lock, "start_epoch", lambda began: began):
            for name, judge in cases:
                for windows in (False, True):
                    with self.subTest(name, windows=windows):
                        self.assertEqual((judge(later, windows), judge(earlier, windows), judge(lambda pid: None, windows)),
                                         (False, True, True))

    def shell_holder(self) -> Path:
        folder = self.root / "shell.lock"
        if not folder.is_dir():
            folder.mkdir()
            (folder / "pid").write_text("5\n", encoding="utf-8")
        return folder

    def turn_holder(self) -> Path:
        folder = self.root / "turn.lock"
        if not folder.is_dir():
            folder.mkdir()
            (folder / "turnpid").write_text("4242\n", encoding="utf-8")
        return folder

    def test_a_start_reads_as_epoch_seconds_from_linux_boot_ticks(self):
        with tempfile.TemporaryDirectory() as tmp:
            proc, none = Path(tmp), Path(tmp) / "none"
            (proc / "stat").write_text("cpu 1 2\nbtime 1000\n", encoding="utf-8")
            with mock.patch.object(test_lock.os, "name", "posix"), \
                    mock.patch.object(test_lock.os, "sysconf", lambda name: 100, create=True):
                found = (test_lock.start_epoch(500, proc), test_lock.start_epoch(None, proc),
                         test_lock.start_epoch(7, none))
            self.assertEqual(found, (1005.0, None, 7.0))
            with mock.patch.object(test_lock.os, "name", "nt"):
                self.assertEqual(test_lock.start_epoch(test_lock.FILETIME_EPOCH + 3 * 10 ** 7), 3.0)

    def test_a_live_holder_makes_a_run_wait_and_it_takes_the_lock_once_released(self):
        held = self.holder(winpid=LIVE)
        waits = []

        def sleep(_):
            waits.append(1)
            shutil.rmtree(held)

        q = self.queue(sleep=sleep)
        q.take_lock(False, "", self.said.append)
        self.assertEqual(len(waits), 1)
        self.assertEqual(self.said, ["turn: waiting for the test lock (1 in line, held by /w/other)"])
        self.assertTrue((self.root / "verify.lock" / "winpid").is_file())

    def test_a_dead_holders_lock_is_taken_at_once(self):
        self.holder(winpid=DEAD)
        self.queue().take_lock(False, "", self.said.append)
        self.assertEqual((self.root / "verify.lock" / "tree").read_text(encoding="utf-8"), "/w/a\n")

    def test_the_oldest_live_ticket_goes_first_a_priority_one_ahead_and_a_dead_one_is_dropped(self):
        queue = self.root / "verify.queue"
        queue.mkdir()
        for name in (f"100-w{DEAD}-{LIVE}", f"150-{DEAD}", f"200-w{LIVE}-{DEAD}"):
            (queue / name).write_text("/w/x\n", encoding="utf-8")
        q = self.queue()
        self.assertEqual(q.first_ticket().name, f"200-w{LIVE}-{DEAD}")
        self.assertEqual(sorted(p.name for p in queue.iterdir()), [f"200-w{LIVE}-{DEAD}"])
        (queue / f"0300-{LIVE}").write_text("/w/x\n", encoding="utf-8")
        self.assertEqual(q.first_ticket().name, f"0300-{LIVE}")

    def test_a_ticket_ahead_whose_pid_is_another_process_now_is_taken_over_once_past_the_grace(self):
        """A run killed while it waited leaves its ticket, and Windows gives its pid to another process: the waiter
        behind it takes the free lock and says so, while a pid that started before the ticket (or within the grace)
        is the run that wrote it."""
        cases = [("started a minute after the ticket", 60.0, True), ("within the grace", 1.0, False),
                 ("before the ticket", -60.0, False)]
        for label, after_s, taken in cases:
            with self.subTest(label):
                self.ghost_ticket(after_s, taken)

    def ghost_ticket(self, after_s: float, taken: bool) -> None:
        shutil.rmtree(self.root / "verify.queue", ignore_errors=True)
        queue = self.root / "verify.queue"
        queue.mkdir()
        stamp = time.time_ns() - 600 * 10 ** 9
        (queue / f"{stamp}-w{LIVE + 1}-{LIVE + 1}").write_text("/w/killed\n", encoding="utf-8")
        began = stamp // 100 + test_lock.FILETIME_EPOCH + int(after_s * 10 ** 7)
        said = []
        q = test_lock.Queue(self.root, "verify", test_lock.Who(LIVE, LIVE, "/w/a", 3600.0), is_alive=alive,
                            sleep=self.fail_sleep, windows=True, table=lambda: None,
                            start_of=lambda pid: began if pid == LIVE + 1 else None)
        if not taken:
            with self.assertRaisesRegex(AssertionError, "waited"):
                q.take_lock(False, "", said.append)
            q.release()
            return
        q.take_lock(False, "", said.append)
        self.assertEqual(said, [f"turn: took the verify line over from /w/killed: its ticket names pid {LIVE + 1}, "
                                f"another process since, so the run that wrote it is gone"])
        self.assertEqual(test_lock.Queue.listed(queue), [])
        q.release()

    def test_a_ticket_ends_in_the_shell_pid_so_the_shell_scripts_see_it_alive(self):
        me = test_lock.who("/w/a", env={"AGENT_TOOLS_TURN_SHELL_PID": "77"})
        self.assertEqual((me.pid, me.winpid), (77, os.getpid()))
        q = test_lock.Queue(self.root, "verify", me, is_alive=alive, sleep=self.fail_sleep)
        q.take_lock(False, "", self.said.append)
        self.assertEqual((self.root / "verify.lock" / "pid").read_text(encoding="utf-8"), "77\n")

    def test_a_hold_file_stops_a_plain_run_and_not_a_priority_one(self):
        (self.root / "verify.hold").write_text("release\n", encoding="utf-8")
        first = self.queue()
        first.take_lock(True, "", self.said.append)
        first.release()
        with self.assertRaises(AssertionError):
            self.queue().take_lock(False, "", self.said.append)
        self.assertEqual(self.said, ["turn: held for a priority run (release)"])

    def test_a_priority_run_goes_ahead_of_a_waiting_plain_ticket(self):
        queue = self.root / "verify.queue"
        queue.mkdir()
        (queue / f"{time.time_ns()}-w{LIVE}-{LIVE}").write_text("/w/x\n", encoding="utf-8")
        self.queue().take_lock(True, "", self.said.append)
        self.assertTrue((self.root / "verify.lock").is_dir())


class TurnTests(LockCase):
    def plan(self, **commands) -> turn.Plan:
        return turn.Plan("verify", commands or {"build": ["b"], "test": ["t"], "before_test": ["seed"]})

    def run_turn(self, mode, plan, extra=(), rcs=None, branch="feat/x", env=None):
        seen, marks = [], []
        rcs = dict(rcs or {})

        def popen(argv, cwd, env):
            seen.append((argv, (self.root / "verify.lock").exists(), (self.root / "build.lock").exists()))
            return Child(rcs.get(argv[0], 0), marks, self.root / "verify.lock")

        q = self.queue()
        done = turn.turn(q, plan, mode, list(extra), ".", branch, env or {}, popen, self.said.append)
        q.release()
        self.marks = marks
        return done, seen

    def test_split_builds_in_the_build_slot_unlocked_then_seeds_and_tests_under_the_lock(self):
        done, seen = self.run_turn("split", self.plan(), ["--no-devices", "--suite", "x"])
        self.assertEqual(done.rc, 0)
        self.assertEqual(seen, [(["b", "--no-devices", "--suite", "x"], False, True),
                                (["seed"], True, False),
                                (["t", "--no-devices", "--suite", "x"], True, False)])
        self.assertEqual(self.marks, ["", "4242", "4242"])
        self.assertEqual(done.steps, ["b --no-devices --suite x rc=0", "seed rc=0", "t --no-devices --suite x rc=0"])

    def test_build_passes_keep_only_the_named_arguments_for_the_build(self):
        plan = self.plan()
        plan.build_passes = ("--no-devices",)
        _, seen = self.run_turn("split", plan, ["--no-devices", "--suite", "x"])
        self.assertEqual(seen[0][0], ["b", "--no-devices"])

    def test_a_failed_build_or_seed_skips_the_tests_and_its_exit_is_the_turns(self):
        for mode, failing, rc in (("split", "b", 3), ("tests", "seed", 4)):
            with self.subTest(mode):
                done, seen = self.run_turn(mode, self.plan(), rcs={failing: rc})
                self.assertEqual((done.rc, [s[0] for s in seen]), (rc, [[failing]]))

    def test_each_mode_runs_its_commands(self):
        cases = [("whole", self.plan(test=["t"], whole=["w"]), [], [["w"]]),
                 ("whole", self.plan(test=["t"]), ["-R", "x"], [["t", "-R", "x"]]),
                 ("build", self.plan(build=["b"], test=["t"]), [], [["b"]]),
                 ("tests", self.plan(build=["b"], test=["t"]), [], [["t"]]),
                 ("run", self.plan(test=["t"], before_test=["seed"]), ["python", "m.py"], [["python", "m.py"]]),
                 ("split", self.plan(test=["t"]), [], [["t"]])]
        for mode, plan, extra, want in cases:
            with self.subTest(mode=mode, commands=plan.commands):
                done, seen = self.run_turn(mode, plan, extra)
                self.assertEqual(([s[0] for s in seen], done.rc), (want, 0))

    def test_build_only_with_no_build_command_fails_and_says_so(self):
        done, seen = self.run_turn("build", self.plan(test=["t"]))
        self.assertEqual((done.rc, seen, done.steps), (2, [], ["no build command in the queue"]))

    def test_a_branch_matching_the_priority_rule_queues_first(self):
        (self.root / "verify.priority").write_text("^release/\n", encoding="utf-8")
        q = self.queue()
        self.assertTrue(turn._priority(q, "release/v1", {}))
        self.assertFalse(turn._priority(q, "feat/x", {}))
        self.assertFalse(turn._priority(q, "release/v1", {"AGENT_TOOLS_TURN_PRIORITY": "0"}))


class ConfigTests(ProjectCase):
    def setUp(self):
        super().setUp()
        self.state = self.dir / "state-dir"

    def lanes(self, turn_section, status=True):
        self.write_lanes(LANES | {"turn": turn_section} | (
            {"status": {"verify_dir": str(self.state)}} if status else {}))

    def test_each_bad_config_is_refused_with_the_fix(self):
        good = {"queues": {"verify": {"test": ["t"]}}}
        cases = [({}, "has no turn.queues"),
                 ({"queues": {"verify": {"build": ["b"]}}}, "test is a non-empty list"),
                 ({"queues": {"verify": {"test": ["t"], "whole": []}}}, "whole is a non-empty list"),
                 ({"queues": {"verify": {"test": ["{lane}"]}}}, r"names \{lane\}"),
                 ({"queues": {"verify": {"test": ["t"], "env": {"A": 1}}}}, "env is an object of strings"),
                 (good | {"stale_hours": 0}, "stale_hours is a number above 0"),
                 (good | {"min_free_gb": -1}, "min_free_gb is a number of GB"),
                 (good | {"min_free_gb": True}, "min_free_gb is a number of GB"),
                 (good | {"min_free_wait_s": -5}, "min_free_wait_s is a number of seconds"),
                 (good | {"min_free_wait_s": "10"}, "min_free_wait_s is a number of seconds"),
                 (good | {"per_build_gb": -1}, "per_build_gb is a number of GB"),
                 (good | {"per_build_gb": True}, "per_build_gb is a number of GB"),
                 (good | {"ramp_min": -5}, "ramp_min is a number of minutes"),
                 (good | {"ramp_min": "10"}, "ramp_min is a number of minutes")]
        entry = {"tests": "^A[.]", "target": "cli", "sources": ["cli"], "files": ["build/cli.exe"]}
        for programs, says in (({"build": ["cmake"], "list": [entry]}, r"naming \{target\}"),
                               ({"build": ["{target}", "{tree}"], "list": [entry]}, r"naming \{target\}"),
                               ({"build": ["{target}"], "list": []}, r"programs.list is a non-empty list"),
                               ({"build": ["{target}"], "list": [entry | {"sources": []}]}, r"list\[0\] holds tests"),
                               ({"build": ["{target}"], "list": [entry | {"tests": "("}]}, r"list\[0\].tests is not a regex")):
            cases.append(({"queues": {"verify": {"test": ["t"], "programs": programs}}}, says))
        for section, says in cases:
            with self.subTest(says):
                self.lanes(section)
                status, _, err = call("turn")
                self.assertEqual(status, 2)
                self.assertRegex(err, says)
        self.lanes(good, status=False)
        self.assertIn("no status.verify_dir", call("turn")[2])
        self.lanes(good)
        self.assertIn("no queue 'linux'", call("turn", "--queue", "linux")[2])


class CommandTests(ConfigTests):
    def test_a_turn_runs_the_commands_in_the_checkout_with_placeholders_and_env_and_writes_the_result(self):
        self.track()
        probe = ("import json,os,sys,pathlib; pathlib.Path(sys.argv[1]).write_text(json.dumps("
                 "[sys.argv[2:], os.getcwd(), os.environ.get('SRC'), "
                 "os.path.isdir(sys.argv[3])]), encoding='utf-8')")
        out = self.dir / "seen.json"
        self.lanes({"queues": {"verify": {"test": [sys.executable, "-c", probe, str(out), "{tree}",
                                                    str(self.state / "verify.lock")],
                                           "env": {"SRC": "$HOME/src/{tree}"}}}})
        result = self.dir / "r" / "verify-result"
        with mock.patch("os.getcwd", return_value=str(self.root)):
            status, printed, _ = call("turn", "--repo", str(self.root), "--result", str(result), "--", "-R", "x")
        self.assertEqual((status, printed.strip()), (0, "turn: verify split, exit 0"))
        args, cwd, src, locked = json.loads(out.read_text(encoding="utf-8"))
        self.assertEqual((args, Path(cwd), src, locked), (["proj", str(self.state / "verify.lock"), "-R", "x"],
                                                          self.root.resolve(), "$HOME/src/proj", True))
        lines = result.read_text(encoding="utf-8").splitlines()
        self.assertEqual(lines[0], f"sha={git(self.root, 'rev-parse', 'HEAD')}")
        self.assertEqual(lines[2:6], ["dirty=0", "mode=split", "status=ok", "rc=0"])
        self.assertTrue(lines[6].startswith("step="))
        self.assertFalse((self.state / "verify.lock").exists())

    def test_an_interrupt_while_waiting_drops_the_ticket_and_exits_130(self):
        self.track()
        self.lanes({"queues": {"verify": {"test": ["t"]}}})
        (self.state / "verify.lock").mkdir(parents=True)
        (self.state / "verify.lock" / "winpid").write_text(f"{os.getpid()}\n", encoding="utf-8")
        with mock.patch.object(test_lock.time, "sleep", side_effect=KeyboardInterrupt):
            status, printed, _ = call("turn", "--repo", str(self.root))
        self.assertEqual((status, printed.strip()), (130, "turn: verify split, exit 130"))
        self.assertEqual(list((self.state / "verify.queue").iterdir()), [])

    def test_run_needs_a_command_and_a_failing_one_writes_a_failed_result(self):
        self.track()
        self.lanes({"queues": {"verify": {"test": ["t"]}}})
        self.assertIn("--run needs a command", call("turn", "--repo", str(self.root), "--run")[2])
        result = self.dir / "result"
        status, _, _ = call("turn", "--repo", str(self.root), "--run", "--result", str(result), "--",
                            sys.executable, "-c", "raise SystemExit(5)")
        self.assertEqual(status, 5)
        self.assertIn("status=fail", result.read_text(encoding="utf-8"))

    def test_a_status_git_cannot_read_is_dirty_unknown_not_clean(self):
        self.track()
        result = self.dir / "result"
        real = turn._try_git
        status_failed = lambda cwd, *args: None if args[:1] == ("status",) else real(cwd, *args)
        with mock.patch.object(turn, "_try_git", status_failed):
            turn.write_result(str(result), str(self.root), turn.Run("split"))
        text = result.read_text(encoding="utf-8")
        self.assertIn("dirty=unknown", text)
        self.assertNotIn("dirty=0", text)

    def test_havnes_lanes_json_turn_section_loads(self):
        config = json.loads((REPO_ROOT / "profiles" / "havne" / "lanes.json").read_text(encoding="utf-8"))
        self.write_lanes(config)
        root, plan = turn.load(_Proj(self.dir), "linux")
        self.assertEqual(plan.queue, "linux")
        self.assertTrue(str(root).endswith("verify-turn"))
        verify = turn.load(_Proj(self.dir), "verify")[1]
        env = verify.env
        self.assertIn("bash scripts/msvc_env.sh x64", " ".join(verify.programs.build))
        self.assertIn("CMakeLists.txt", verify.programs.programs[0].sources)
        where = turn.places("t", "m", "x")
        with mock.patch.dict(os.environ, {"HAVNE_VS_DIR": "", "HAVNE_WSL_SRC": "mine"}):
            self.assertEqual(turn.expand(env["HAVNE_VS_DIR"], where)[:2], "C:")
        with mock.patch.dict(os.environ, {"HAVNE_VS_DIR": "D:/vs"}):
            self.assertEqual(turn.expand(env["HAVNE_VS_DIR"], where), "D:/vs")

    def test_a_plain_env_value_still_overrides_the_environment(self):
        config = json.loads((REPO_ROOT / "profiles" / "havne" / "lanes.json").read_text(encoding="utf-8"))
        self.write_lanes(config)
        env = turn.load(_Proj(self.dir), "linux")[1].env
        with mock.patch.dict(os.environ, {"HAVNE_WSL_SRC": "mine"}):
            merged = {**os.environ, **{k: turn.expand(v, turn.places("/a/tree", "/m", "/t"))
                                       for k, v in env.items()}}
        self.assertEqual(merged["HAVNE_WSL_SRC"], "$HOME/src/tree")


class _Proj:
    def __init__(self, folder: Path):
        self.profile = folder / "profile"
        self.root = folder / "proj"
        self.name = "havne"


if __name__ == "__main__":
    unittest.main()
