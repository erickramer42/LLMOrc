"""The MCP HTTP server's pid file, `stop` and `restart`: a stale server that `schtasks /End` leaves running is ended by its pid; no process is killed and no schtasks runs."""

import test_00_clean_env  # noqa: F401  # isort: skip
import contextlib
import io
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from mcp_server import __main__ as entry  # noqa: E402
from mcp_server import lifecycle  # noqa: E402

LINE = "C:\\Python\\python.exe -m mcp_server --http"


def done(code=0, out="", err=""):
    return subprocess.CompletedProcess([], code, out, err)


class Lifecycle(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.path = Path(tmp.name) / "sub" / "mcp_http.pid"
        self.ended = []

    def end(self, pid):
        self.ended.append(pid)
        return True

    def test_the_pid_file_is_written_read_and_cleared_only_by_its_own_process(self):
        self.assertTrue(lifecycle.write(self.path, 8765, pid=4242, cmdline=lambda pid: None))
        self.assertEqual(lifecycle.read(self.path), 4242)
        lifecycle.clear(self.path, pid=99)
        self.assertTrue(self.path.exists())
        lifecycle.clear(self.path, pid=4242)
        self.assertFalse(self.path.exists())

    def test_a_second_server_does_not_displace_the_running_one_but_replaces_a_dead_pid(self):
        lifecycle.write(self.path, 8765, pid=4242, cmdline=lambda pid: None)
        self.assertFalse(lifecycle.write(self.path, 8765, pid=7, cmdline=lambda pid: LINE))
        self.assertEqual(lifecycle.read(self.path), 4242)
        self.assertTrue(lifecycle.write(self.path, 8765, pid=7, cmdline=lambda pid: "notepad.exe"))
        self.assertEqual(lifecycle.read(self.path), 7)

    def test_an_unreadable_or_bad_pid_file_reads_as_none(self):
        self.assertIsNone(lifecycle.read(self.path))
        self.path.parent.mkdir(parents=True)
        for text in ("not json", "[]", '{"pid": "x"}', '{"pid": -1}', '{"port": 1}'):
            self.path.write_text(text, encoding="utf-8")
            self.assertIsNone(lifecycle.read(self.path), text)

    def test_stop_ends_the_server_the_file_names_and_removes_the_file(self):
        lifecycle.write(self.path, 8765, pid=4242, cmdline=lambda pid: None)
        code, said = lifecycle.stop(self.path, cmdline=lambda pid: LINE, end=self.end)
        self.assertEqual((code, self.ended, self.path.exists()), (0, [4242], False))
        self.assertIn("4242", said)

    def test_stop_leaves_a_pid_that_is_gone_or_another_program_alone_and_clears_the_file(self):
        for line in (None, "C:\\Windows\\notepad.exe"):
            lifecycle.write(self.path, 8765, pid=4242, cmdline=lambda pid: None)
            code, said = lifecycle.stop(self.path, cmdline=lambda pid, line=line: line, end=self.end)
            self.assertEqual((code, self.ended, self.path.exists()), (0, [], False))
            self.assertIn("stale", said)

    def test_stop_with_no_file_and_a_server_running_names_it_and_fails_so_restart_does_not_start_a_second(self):
        run = mock.Mock()
        self.assertEqual(lifecycle.stop(self.path, end=self.end, scan=lambda: [41236])[0], 1)
        with mock.patch.object(lifecycle, "WINDOWS", True):
            code, said = lifecycle.restart(self.path, run=run, end=self.end, scan=lambda: [41236])
        self.assertEqual((code, self.ended), (1, []))
        self.assertIn("41236", said)
        run.assert_not_called()

    def test_stop_with_no_file_and_an_unreadable_process_list_fails(self):
        def unreadable():
            raise lifecycle.Unreadable("powershell exit 1")

        code, said = lifecycle.stop(self.path, end=self.end, scan=unreadable)
        self.assertEqual(code, 1)
        self.assertIn("powershell exit 1", said)

    def test_the_process_list_names_http_servers_only_and_not_this_process(self):
        listing = f"41236 {LINE}\n77 C:\\Python\\python.exe -m mcp_server\n88 C:\\Windows\\notepad.exe\n{os.getpid()} {LINE}\n"
        with mock.patch.object(lifecycle, "WINDOWS", True), \
                mock.patch.object(lifecycle.subprocess, "run", return_value=done(0, listing)):
            self.assertEqual(lifecycle.servers(), [41236])
        with mock.patch.object(lifecycle, "WINDOWS", True), \
                mock.patch.object(lifecycle.subprocess, "run", return_value=done(1, err="denied")):
            self.assertRaises(lifecycle.Unreadable, lifecycle.servers)

    def test_a_command_line_windows_withholds_is_unreadable_not_a_missing_process(self):
        with mock.patch.object(lifecycle, "WINDOWS", True):
            with mock.patch.object(lifecycle.subprocess, "run", return_value=done(3)) as run:
                self.assertRaises(lifecycle.Unreadable, lifecycle.command_line, 4)
        self.assertIn("exit 3", run.call_args.args[0][-1])

    def test_a_serve_that_cannot_write_its_pid_file_says_so(self):
        err = io.StringIO()
        with mock.patch.dict("os.environ", {lifecycle.ENV: str(self.path)}), \
                mock.patch.object(lifecycle, "write", return_value=False), \
                mock.patch("mcp_server.http_server.serve", lambda options: None), contextlib.redirect_stderr(err):
            self.assertEqual(entry.main(["--http", "--port", "9"]), 0)
        self.assertIn("no pid file was written", err.getvalue())

    def test_stop_with_no_file_is_a_no_op_and_a_failed_kill_keeps_the_file_and_fails(self):
        self.assertEqual(lifecycle.stop(self.path, cmdline=lambda pid: LINE, end=self.end, scan=lambda: [])[0], 0)
        self.assertEqual(self.ended, [])
        lifecycle.write(self.path, 8765, pid=4242, cmdline=lambda pid: None)
        code, said = lifecycle.stop(self.path, cmdline=lambda pid: LINE, end=lambda pid: False)
        self.assertEqual((code, self.path.exists()), (1, True))
        self.assertIn("could not end", said)

    def test_only_an_http_server_command_line_counts_as_the_server(self):
        stdio = "C:\\Python\\python.exe ../LLMOrchestrator/mcp_server"
        rows = [(LINE, True), (stdio, False), (stdio + " --stdio", False), ("C:\\Windows\\notepad.exe", False), (None, False),
                (stdio + " --ht", True), (stdio + " --htt", True), (stdio + ' "--http"', True), (stdio + " --h", False),
                (stdio + " --host 127.0.0.1", False)]
        for line, server in rows:
            with self.subTest(line=line):
                self.assertEqual(lifecycle.is_server(line), server)
                lifecycle.write(self.path, 8765, pid=4242, cmdline=lambda pid: None)
                code, said = lifecycle.stop(self.path, cmdline=lambda pid, line=line: line, end=self.end)
                self.assertEqual((code, self.ended, self.path.exists()), (0, [4242] if server else [], False))
                self.ended.clear()
                lifecycle.write(self.path, 8765, pid=4242, cmdline=lambda pid: None)
                self.assertEqual(lifecycle.write(self.path, 8765, pid=7, cmdline=lambda pid, line=line: line), not server)
                self.path.unlink(missing_ok=True)

    def test_an_unreadable_command_line_is_not_a_missing_process(self):
        def unreadable(pid):
            raise lifecycle.Unreadable("powershell exit 1")

        lifecycle.write(self.path, 8765, pid=4242, cmdline=lambda pid: None)
        code, said = lifecycle.stop(self.path, cmdline=unreadable, end=self.end)
        self.assertEqual((code, self.ended, self.path.exists()), (1, [], True))
        self.assertIn("powershell exit 1", said)
        run = mock.Mock()
        with mock.patch.object(lifecycle, "WINDOWS", True):
            self.assertEqual(lifecycle.restart(self.path, run=run, cmdline=unreadable, end=self.end)[0], 1)
        run.assert_not_called()
        self.assertFalse(lifecycle.write(self.path, 8765, pid=7, cmdline=unreadable))
        self.assertEqual(lifecycle.read(self.path), 4242)

    def test_command_line_raises_on_a_failed_read_and_returns_none_for_no_process(self):
        with mock.patch.object(lifecycle, "WINDOWS", True):
            with mock.patch.object(lifecycle.subprocess, "run", return_value=done(1, err="denied")):
                self.assertRaises(lifecycle.Unreadable, lifecycle.command_line, 4242)
            with mock.patch.object(lifecycle.subprocess, "run", side_effect=subprocess.TimeoutExpired("p", 30)):
                self.assertRaises(lifecycle.Unreadable, lifecycle.command_line, 4242)
            with mock.patch.object(lifecycle.subprocess, "run", side_effect=FileNotFoundError("powershell.exe")):
                self.assertRaises(lifecycle.Unreadable, lifecycle.command_line, 4242)
            with mock.patch.object(lifecycle.subprocess, "run", return_value=done(0, "")):
                self.assertIsNone(lifecycle.command_line(4242))
            with mock.patch.object(lifecycle.subprocess, "run", return_value=done(0, LINE + "\n")):
                self.assertEqual(lifecycle.command_line(4242), LINE)
        with mock.patch.object(lifecycle, "WINDOWS", False), mock.patch.object(lifecycle, "PROC", Path(tempfile.gettempdir())):
            with mock.patch.object(Path, "read_text", side_effect=FileNotFoundError()):
                self.assertIsNone(lifecycle.command_line(4242))
            with mock.patch.object(Path, "read_text", side_effect=PermissionError()):
                self.assertRaises(lifecycle.Unreadable, lifecycle.command_line, 4242)

    def test_restart_stops_then_runs_the_task_and_reports_each_failure(self):
        lifecycle.write(self.path, 8765, pid=4242, cmdline=lambda pid: None)
        run = mock.Mock(return_value=done(0, "SUCCESS"))
        with mock.patch.object(lifecycle, "WINDOWS", True):
            code, said = lifecycle.restart(self.path, run=run, cmdline=lambda pid: LINE, end=self.end)
        self.assertEqual((code, self.ended), (0, [4242]))
        run.assert_called_once_with(["schtasks", "/Run", "/TN", "llmorch mcp-http"], capture_output=True, text=True)
        self.assertIn("started the task", said)
        run = mock.Mock(return_value=done(1, err="ERROR: denied"))
        with mock.patch.object(lifecycle, "WINDOWS", True):
            code, said = lifecycle.restart(self.path, run=run, cmdline=lambda pid: LINE, end=self.end, scan=lambda: [])
        self.assertEqual(code, 1)
        self.assertIn("denied", said)
        lifecycle.write(self.path, 8765, pid=4242, cmdline=lambda pid: None)
        run = mock.Mock()
        with mock.patch.object(lifecycle, "WINDOWS", True):
            self.assertEqual(lifecycle.restart(self.path, run=run, cmdline=lambda pid: LINE, end=lambda pid: False)[0], 1)
        run.assert_not_called()

    def test_the_stop_and_restart_commands_read_the_file_named_by_the_environment(self):
        lifecycle.write(self.path, 8765, pid=4242, cmdline=lambda pid: None)
        out = io.StringIO()
        with mock.patch.dict("os.environ", {lifecycle.ENV: str(self.path)}), \
                mock.patch.object(lifecycle, "command_line", return_value=LINE), \
                mock.patch.object(lifecycle, "kill", return_value=True) as kill, contextlib.redirect_stdout(out):
            self.assertEqual(entry.main(["stop"]), 0)
        kill.assert_called_once_with(4242)
        self.assertIn("ended the server", out.getvalue())

    def test_serving_writes_the_pid_and_removes_it_when_the_server_exits(self):
        seen = []

        def fake_serve(options):
            seen.append(lifecycle.read(self.path))

        with mock.patch.dict("os.environ", {lifecycle.ENV: str(self.path)}), \
                mock.patch("mcp_server.http_server.serve", fake_serve):
            self.assertEqual(entry.main(["--http", "--port", "9"]), 0)
        self.assertEqual(len(seen), 1)
        self.assertIsInstance(seen[0], int)
        self.assertFalse(self.path.exists())


if __name__ == "__main__":
    unittest.main()
