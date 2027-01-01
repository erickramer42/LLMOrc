"""lane open and lane close on real git repositories: the start gate, the row, the launcher and the recorded pid."""

import clean_env  # noqa: F401  # isort: skip
import contextlib
import io
import json
import os
import sys
import time
import unittest
from argparse import Namespace
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from agent_tools import lane_config, lane_open, lane_session, lane_status, lane_tab  # noqa: E402
from tests.test_agent_prune import Case, git  # noqa: E402

HEAD = ["## Sessions", "", "| Session | Model | Task | Status |", "|---|---|---|---|"]
START = "You are lane3. Read the board, then do this one task: fix the parser\nMore lines."


class OpenCase(Case):

    def setUp(self):
        super().setUp()
        patch = mock.patch.dict(os.environ, {"LLMORCH_RECORDS_DIR": str(self.dir / "records")})
        patch.start()
        self.addCleanup(patch.stop)
        self.start_file = self.dir / "start.txt"
        self.start_file.write_text(START, encoding="utf-8")
        self.gate_calls, self.launched = [], []

    @property
    def board(self):
        return (self.root / "state" / "coordination.md").read_text(encoding="utf-8")

    def rows(self, *rows, head=HEAD):
        self.write_board(head + [f"| {lane} | {rest} |" for lane, rest in rows])

    def gate(self, code=0, err=""):
        def run(argv, **kw):
            self.gate_calls.append((argv, json.loads(kw["input"])))
            return SimpleNamespace(returncode=code, stderr=err)
        return run

    def popen(self, pid=None, fail=False):
        """A launcher that records its argv and, like the session, writes its pid into the record it names."""
        def start(argv, **kw):
            if fail:
                raise OSError("no such program")
            self.launched.append(argv)
            record = Path(argv[argv.index("--record") + 1])
            data = json.loads(record.read_text(encoding="utf-8"))
            if pid is not None:
                record.write_text(json.dumps({**data, "pid": pid}), encoding="utf-8")
        return start

    def open(self, code=0, err="", pid=None, fail=False, **kw):
        return lane_open.open_lane(self.proj, "lane3", "sonnet", "high", str(self.start_file),
                                   run=self.gate(code, err), popen=self.popen(pid, fail), wait=0.5, **kw)

    @property
    def record(self):
        return lane_open.record_path(self.proj, "lane3")


class OpenTests(OpenCase):

    def test_open_runs_the_gate_on_the_start_sets_the_row_launches_and_records_the_pid(self):
        self.rows(("lane2", "opus medium | feat/a | running"), ("lane3", "- | old | cleared"))
        past = self.record.with_name(self.record.stem + ".session.json")
        past.parent.mkdir(parents=True, exist_ok=True)
        past.write_text('{"session_id": "a past session"}', encoding="utf-8")
        lines = self.open(pid=os.getpid())
        self.assertFalse(past.exists())
        argv, call = self.gate_calls[0]
        self.assertEqual(call, {"tool_name": "SendMessage", "tool_input": {"to": "lane3", "message": START}})
        self.assertEqual(argv[1:4], [str(lane_open.GATE), "--project", "havne"])
        self.assertIn("| lane3 | sonnet high | fix the parser | running |", self.board)
        self.assertIn("| lane2 | opus medium | feat/a | running |", self.board)
        record = json.loads(self.record.read_text(encoding="utf-8"))
        self.assertEqual((record["pid"], record["model"], record["effort"]), (os.getpid(), "sonnet", "high"))
        self.assertIsNotNone(record["start"])
        self.assertEqual(Path(record["start_file"]).read_text(encoding="utf-8"), START)
        command = self.launched[0][self.launched[0].index(str(lane_open.SESSION)):]
        self.assertEqual((command[3], command[5:]), ("--", ["-n", "lane3", "--model", "sonnet", "--effort", "high"]))
        self.assertIn(f"session pid {os.getpid()}", lines[-1])

    def test_a_gate_refusal_writes_launches_and_records_nothing(self):
        self.rows(("lane3", "- | old | done"))
        before = self.board
        with self.assertRaises(lane_open.LaneOpenError) as caught:
            self.open(code=2, err="denied: lane3 is not marked cleared")
        self.assertIn("not marked cleared", str(caught.exception))
        self.assertEqual((self.board, self.launched, self.record.exists()), (before, [], False))

    def test_a_start_that_does_not_open_with_the_lane_is_refused_before_the_gate(self):
        self.rows(("lane3", "- | old | cleared"))
        self.start_file.write_text("Do the parser.", encoding="utf-8")
        with self.assertRaises(lane_open.LaneOpenError) as caught:
            self.open()
        self.assertIn("'You are lane3'", str(caught.exception))
        self.assertEqual(self.gate_calls, [])

    def test_a_launcher_that_fails_puts_the_row_back_and_drops_the_record(self):
        self.rows(("lane3", "- | old | cleared"))
        before = self.board
        with self.assertRaises(lane_open.LaneOpenError) as caught:
            self.open(fail=True)
        self.assertIn("row is back as it was", str(caught.exception))
        self.assertEqual((self.board, self.record.exists()), (before, False))

    def test_a_session_that_writes_no_pid_is_reported_and_the_dry_run_touches_nothing(self):
        self.rows(("lane3", "- | old | cleared"))
        before = self.board
        lines = self.open(dry_run=True)
        self.assertEqual((self.board, self.launched, self.record.exists()), (before, [], False))
        self.assertIn("+| lane3 | sonnet high | fix the parser | running |", lines)
        self.assertIn("no pid", self.open()[-1])

    def test_a_second_open_while_the_recorded_session_runs_is_refused(self):
        self.rows(("lane3", "- | old | cleared"))
        self.open(pid=os.getpid())
        with self.assertRaises(lane_open.LaneOpenError) as caught:
            self.open(pid=os.getpid())
        self.assertIn("already has an open session", str(caught.exception))

    def test_a_board_with_no_status_column_carries_the_state_in_the_last_cell(self):
        head = ["## Sessions", "", "| Session | Model | Task |", "|---|---|---|"]
        self.rows(("lane3", "- | cleared"), head=head)
        self.open(pid=os.getpid())
        self.assertIn("| lane3 | sonnet high | running: fix the parser |", self.board)

    def test_a_long_task_is_cut_to_the_line_cap(self):
        self.rows(("lane3", "- | old | cleared"))
        lane_open.open_lane(self.proj, "lane3", "sonnet", "high", str(self.start_file), task="word " * 200,
                            run=self.gate(), popen=self.popen(os.getpid()), wait=0.5)
        row = next(x for x in self.board.splitlines() if x.startswith("| lane3"))
        self.assertLessEqual(len(row), 400)
        self.assertTrue(row.endswith("... | running |"))


class LaunchTests(OpenCase):

    def launch(self, section=None, os_name="windows"):
        if section is not None:
            config = json.loads((self.profile / "lanes.json").read_text(encoding="utf-8"))
            (self.profile / "lanes.json").write_text(json.dumps({**config, "launch": section}), encoding="utf-8")
        return lane_open.launch_argv(self.proj, "lane3", Path("C:/w"), ["py", "s"], os_name, which=lambda name: None, environ={})

    def test_windows_opens_a_tab_in_one_named_window_per_project_and_pos_is_optional(self):
        self.assertEqual(self.launch(), ["wt.exe", "-w", "havne-lanes", "new-tab", "--title", "lane3", "-d",
                                         str(Path("C:/w")), "py", "s"])
        self.assertEqual(self.launch({"pos": "10,-20"})[3:5], ["--pos", "10,-20"])

    def test_a_configured_launcher_replaces_the_default_and_an_os_with_none_is_refused(self):
        self.assertEqual(self.launch({"linux": ["term", "--name", "{project}/{lane}", "{command}"]}, "linux"),
                         ["term", "--name", "havne/lane3", "py", "s"])
        defaults = {k: v for k, v in lane_open.DEFAULTS.items() if k != "macos"}
        with mock.patch.dict(lane_open.DEFAULTS, defaults, clear=True), \
                self.assertRaises(lane_open.LaneOpenError) as caught:
            self.launch({}, "macos")
        self.assertIn("add launch.macos", str(caught.exception))

    def test_each_os_has_a_default_launcher_that_runs_the_command_as_separate_words(self):
        for os_name, head, tail in (
                ("windows", ["wt.exe", "-w", "havne-lanes", "new-tab"], [str(Path("C:/w")), "py", "s"]),
                ("linux", ["x-terminal-emulator", "-e"], ["py", "s"]),
                ("macos", ["osascript", "-e", "on run argv"], ["end run", str(Path("C:/w")), "py", "s"])):
            with self.subTest(os_name):
                argv = self.launch(os_name=os_name)
                self.assertEqual((argv[:len(head)], argv[-len(tail):]), (head, tail))
        script = self.launch(os_name="macos")
        self.assertIn('set custom title of (do script cmd) to "lane3"', script)
        self.assertIn('tell application "Terminal"', script)

    def test_the_launch_section_is_checked(self):
        for section, words in (({"pos": "10x20"}, "launch.pos is x,y"),
                               ({"windows": ["wt.exe"]}, "launch.windows names {command} once"),
                               ({"tab": "x"}, "launch has tab")):
            with self.subTest(section), self.assertRaises(lane_config.LaneConfigError) as caught:
                self.launch(section)
            self.assertIn(words, str(caught.exception))

    def test_a_configured_client_takes_the_lane_model_and_effort(self):
        self.launch({"client": ["agent", "-m", "{lane}/{model}/{effort}"]})
        argv = lane_open.session_argv(self.proj, "lane3", Path("r.json"), "opus", "max")
        self.assertEqual(argv[-4:], ["--", "agent", "-m", "lane3/opus/max"])


class CloseTests(OpenCase):

    def opened(self, status="done"):
        folder, _ = self.branch("feat/c")
        self.rows(("lane3", f"opus high | feat/c | {status}"))
        lane_open.write_record(self.record, {"pid": 4321, "start": 7, "start_file": str(self.dir / "s.txt")})
        return folder

    def close(self, alive=True, start=7, dry_run=False, table=()):
        self.killed = []
        with mock.patch.object(lane_open.lane_config, "launch", return_value={"client": ["aclient", "-n", "{lane}"]}):
            return lane_open.close_lane(self.proj, "lane3", dry_run=dry_run, kill=self.killed.append,
                                        is_alive=lambda pid: alive, start_of=lambda pid: start, read=lambda: list(table))

    def refused(self, **kw):
        with self.assertRaises(lane_open.LaneOpenError) as caught:
            self.close(**kw)
        return str(caught.exception)

    def test_close_stops_only_the_recorded_pid_marks_the_row_cleared_and_drops_the_record(self):
        self.opened()
        self.assertEqual(self.close(), ["lane3: stopped pid 4321, row cleared"])
        self.assertEqual(self.killed, [4321])
        self.assertIn("| lane3 | opus high | feat/c | cleared |", self.board)
        self.assertFalse(self.record.exists())

    def test_close_refuses_a_row_that_does_not_read_idle(self):
        for status in ("running", "reading the diff"):
            with self.subTest(status):
                self.opened(status) if status == "running" else self.rows(("lane3", f"opus high | feat/c | {status}"))
                self.assertIn("is not idle", self.refused())
                self.assertEqual(self.killed, [])

    def test_close_refuses_unpushed_or_uncommitted_work_and_stops_nothing(self):
        folder = self.opened()
        (folder / "scratch.txt").write_text("x", encoding="utf-8")
        self.assertIn("1 uncommitted file", self.refused())
        git(folder, "add", "-A")
        git(folder, "commit", "-qm", "more")
        self.assertIn("1 unpushed commit", self.refused())
        self.assertEqual((self.killed, self.record.exists()), ([], True))

    def test_a_reused_pid_or_no_record_stops_nothing(self):
        self.opened()
        self.assertIn("is not the session lane3 recorded", self.refused(start=8))
        self.assertEqual(self.killed, [])
        self.record.unlink()
        self.assertIn("no session pid recorded", self.refused())

    def test_a_lane_with_no_recorded_pid_is_closed_through_its_one_live_client_named_for_it(self):
        def proc(pid, parent, command):
            return {"ProcessId": pid, "ParentProcessId": parent, "CommandLine": command}

        client = 'C:\\tools\\aclient.exe -n lane3 --model opus --effort high "You are lane3. Read it"'
        cases = {
            "one client": ([proc(10, 1, client)], "lane3: stopped pid 10 (found by the lane's name), row cleared", [10]),
            "a wrapper and its client are one session": (
                [proc(10, 1, "aclient -n lane3 --model x"), proc(11, 10, "aclient --name=lane3")],
                "lane3: stopped pid 10 (found by the lane's name), row cleared", [10]),
            "another lane, another program, a name only in the text": (
                [proc(10, 1, "aclient -n lane30"), proc(11, 1, "python lane_session.py -- aclient -n lane3"),
                 proc(12, 1, 'aclient -n lane2 "You are lane3 -n lane3"')], None, []),
            "two clients": ([proc(10, 1, "aclient -n lane3"), proc(11, 1, "aclient -n lane3")], "2 aclient processes", []),
            "none": ([], "no live aclient process is named lane3", []),
        }
        self.opened()
        for name, (table, expect, stopped) in cases.items():
            with self.subTest(name):
                self.rows(("lane3", "opus high | feat/c | done"))
                lane_open.write_record(self.record, {"start_file": str(self.dir / "s.txt")})
                if expect and expect.startswith("lane3:"):
                    self.assertEqual(self.close(table=table), [expect])
                else:
                    self.assertIn(expect or "no live aclient process", self.refused(table=table))
                self.assertEqual(self.killed, stopped)
                self.assertIn("| lane3 | opus high | feat/c | cleared |" if stopped else "| done |", self.board)

    def test_a_lane_found_by_name_keeps_every_refusal_and_never_stops_this_session(self):
        folder = self.opened()
        self.record.unlink()
        table = [{"ProcessId": 10, "ParentProcessId": 1, "CommandLine": "aclient -n lane3"},
                 {"ProcessId": os.getpid(), "ParentProcessId": 10, "CommandLine": "python"}]
        self.assertIn("no live aclient process", self.refused(table=table))
        table = [{"ProcessId": 10, "ParentProcessId": 1, "CommandLine": "aclient -n lane3"}]
        self.rows(("lane3", "opus high | feat/c | running"))
        self.assertIn("is not idle", self.refused(table=table))
        self.rows(("lane3", "opus high | feat/c | done"))
        (folder / "scratch.txt").write_text("x", encoding="utf-8")
        self.assertIn("1 uncommitted file", self.refused(table=table))
        self.assertEqual(self.killed, [])

    def test_a_session_that_already_ended_is_cleared_without_a_stop_and_the_dry_run_changes_nothing(self):
        self.opened()
        before = self.board
        self.assertIn("dry run: nothing stopped or written", self.close(dry_run=True))
        self.assertEqual((self.board, self.killed, self.record.exists()), (before, [], True))
        self.assertEqual(self.close(alive=False), ["lane3: pid 4321 had already ended, row cleared"])
        self.assertEqual(self.killed, [])


class SessionAndCommandTests(OpenCase):

    def test_the_session_writes_its_pid_then_runs_the_client_with_the_start_text(self):
        record = self.dir / "rec.json"
        record.write_text(json.dumps({"start_file": str(self.start_file)}), encoding="utf-8")
        argv = ["--record", str(record), "--", "agent", "--model", "x"]
        with mock.patch.object(lane_session, "WINDOWS", True), \
                mock.patch.object(lane_session.subprocess, "call", return_value=0) as call:
            self.assertEqual(lane_session.main(argv), 0)
        call.assert_called_once_with(["agent", "--model", "x", START])
        self.assertEqual(json.loads(record.read_text(encoding="utf-8"))["pid"], os.getpid())
        with mock.patch.object(lane_session, "WINDOWS", False), \
                mock.patch.object(lane_session.os, "execvp", create=True) as execvp:
            lane_session.main(argv)
        execvp.assert_called_once_with("agent", ["agent", "--model", "x", START])
        with mock.patch.object(lane_session, "WINDOWS", False), contextlib.redirect_stderr(io.StringIO()) as err, \
                mock.patch.object(lane_session.os, "execvp", create=True, side_effect=FileNotFoundError("agent")):
            self.assertEqual(lane_session.main(argv), 127)
        self.assertIn("cannot start agent", err.getvalue())
        with contextlib.redirect_stderr(io.StringIO()) as err:
            self.assertEqual(lane_session.main(["--record", str(record)]), 2)
        self.assertIn("usage:", err.getvalue())

    def test_coord_names_the_record_to_the_client_and_a_lane_opened_under_the_variable_drops_it(self):
        record = self.dir / "rec.json"
        record.write_text(json.dumps({"start_file": str(self.start_file)}), encoding="utf-8")
        for words, named in ((["--coord"], str(record.resolve())), ([], None)):
            with self.subTest(words=words), mock.patch.dict(os.environ, {}, clear=False), \
                    mock.patch.object(lane_session, "WINDOWS", True), \
                    mock.patch.object(lane_session.subprocess, "call", return_value=0) as call:
                os.environ[lane_session.COORD_ENV] = "the coordinator's record"
                self.assertEqual(lane_session.main(["--record", str(record), *words, "--", "agent"]), 0)
                self.assertEqual(os.environ.get(lane_session.COORD_ENV), named)
            call.assert_called_once_with(["agent", START])
        self.assertIn("--coord", lane_open.session_argv(self.proj, "l", record, "m", "e", coord=True))
        self.assertNotIn("--coord", lane_open.session_argv(self.proj, "l", record, "m", "e"))

    def test_a_stopped_sessions_tab_ends_with_0_and_a_coordinators_waits_for_the_next_pid(self):
        record = self.dir / "rec.json"
        for name, words, code, ran, after, want, waits in (
                ("a stopped coordinator", ["--coord"], 1, 60, {"pid": 8}, 0, 2),
                ("a restart that never opens", ["--coord"], 1, 60, None, 0, lane_tab.NEXT_S),
                ("a stopped lane", [], 1, 60, None, 0, 0),
                ("a client that fails to start", ["--coord"], 1, 5, None, 1, 0),
                ("a missing client", ["--coord"], 127, 60, None, 127, 0),
                ("a session that ends", ["--coord"], 0, 60, None, 0, 0)):
            with self.subTest(name):
                record.write_text(json.dumps({"pid": 7}), encoding="utf-8")
                clock, slept, ran_argv = [0], [], []

                def start(argv, clock=clock, ran_argv=ran_argv, ran=ran, code=code):
                    ran_argv.append(argv)
                    clock[0] += ran
                    return SimpleNamespace(pid=7, wait=lambda: code)

                def sleep(secs, clock=clock, slept=slept, after=after):
                    slept.append(secs)
                    clock[0] += secs
                    if after and len(slept) == 2:
                        record.write_text(json.dumps(after), encoding="utf-8")
                    elif after:
                        record.write_text("{}", encoding="utf-8")

                argv = ["s.py", "--record", str(record), *words, "--", "agent"]
                self.assertEqual(lane_tab.main(argv, start, sleep, lambda clock=clock: clock[0]), want)
                self.assertEqual((ran_argv, len(slept)), ([[sys.executable, *argv]], waits))

    def test_the_start_time_reads_proc_on_linux_and_ps_where_there_is_no_proc(self):
        proc = self.dir / "proc"
        (proc / "42").mkdir(parents=True)
        (proc / "42" / "stat").write_text("42 (a b) S " + " ".join(str(n) for n in range(1, 30)), encoding="utf-8")
        self.assertEqual(lane_status.posix_start_time(42, proc=proc), 19)
        calls = []

        def ps(argv, **kw):
            calls.append((argv, kw["env"]["LC_ALL"]))
            return SimpleNamespace(stdout="Sat Dec 26  9:05:01 2026\n")
        none = self.dir / "none"
        stamp = lane_status.posix_start_time(42, run=ps, proc=none)
        self.assertEqual(calls, [(["ps", "-o", "lstart=", "-p", "42"], "C")])
        self.assertEqual(time.localtime(stamp)[:6], (2026, 12, 26, 9, 5, 1))
        empty = lane_status.posix_start_time(42, run=lambda argv, **kw: SimpleNamespace(stdout=""), proc=none)
        self.assertIsNone(empty)

    def test_open_without_model_effort_or_start_file_is_refused(self):
        err = io.StringIO()
        args = Namespace(action="open", lane="lane3", project="havne", model=None, effort="high", start_file=None,
                         task=None, cwd=None, dry_run=False)
        with contextlib.redirect_stderr(err):
            self.assertEqual(lane_open.main(args, load=lambda name: self.proj), 2)
        self.assertIn("--model, --start-file", err.getvalue())


if __name__ == "__main__":
    unittest.main()
