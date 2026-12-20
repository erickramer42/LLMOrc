"""The inbox line a lane gets when its push command was gone before the pre-push precheck ended."""

import clean_env  # noqa: F401  # isort: skip
import contextlib
import io
import json
import os
import subprocess
import sys
import tempfile
import unittest
from datetime import datetime
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from agent_tools import __main__ as cli  # noqa: E402
from agent_tools import (  # noqa: E402
    cli_precheck,  # noqa: E402
    lane_config,
    precheck_hook,
    push_notice,
)
from tasks import pipe_inbox, pr_notify  # noqa: E402
from tasks.board import Board  # noqa: E402

SHA = "a" * 40


def git_says(code=0, out=f"feat/x\n{SHA}\n"):
    return lambda argv, cwd, env: (code, out)


class Case(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.TemporaryDirectory()
        self.addCleanup(self.dir.cleanup)
        self.root = Path(self.dir.name)
        self.home = self.root / "home"
        self.repo = self.root / "wt"
        (self.repo / ".git").mkdir(parents=True)
        (self.repo / ".git" / pipe_inbox.LANE_FILE).write_text("llmorc2\n", encoding="utf-8")
        self.shared = self.root / "project-inbox.json"
        projects = self.root / "projects.json"
        projects.write_text(json.dumps({"projects": {"llmorch": {"root": str(self.repo), "notify": {
            "inbox_file": str(self.shared)}}}}), encoding="utf-8")
        self.board = Board(self.root / "tasks", projects)
        self.sent = []

    def lane_file(self, lane="llmorc2"):
        pipe_inbox.write_inbox(pipe_inbox.lane_inbox("llmorch", lane, self.home),
                               {pipe_inbox.SOCKET_VAR: "pipe-lane", pipe_inbox.TOKEN_VAR: "tok"}, datetime.now())

    def project_file(self):
        pipe_inbox.write_inbox(self.shared, {pipe_inbox.SOCKET_VAR: "pipe-project", pipe_inbox.TOKEN_VAR: "tok2"},
                               datetime.now())

    def after(self, status=0, lines=(), client=4242, alive=lambda pid: False, run=None):
        def send(address, data):
            self.sent.append((address, json.loads(data.splitlines()[1])["message"]["content"]))

        with mock.patch.object(pr_notify, "send", send):
            return push_notice.after("llmorch", str(self.repo), status, list(lines), client, alive=alive,
                                     home=self.home, board=self.board, run=run or git_says())


class After(Case):
    def test_a_gone_client_gets_the_verdict_in_the_lanes_inbox_once(self):
        self.lane_file()
        said = self.after()
        self.assertEqual([a for a, _ in self.sent], ["pipe-lane"])
        text = self.sent[0][1]
        self.assertIn(f"pre-push feat/x@{'a' * 12}: precheck passed", text)
        self.assertIn("nothing was pushed", text)
        self.assertTrue(said.startswith("noted:"))
        self.after()
        self.assertEqual(len(self.sent), 1)

    def test_a_refusal_names_the_failed_checks(self):
        self.lane_file()
        self.after(1, ["repo: x", "docs-lint: fail", "  bad link", "tidy: pass", "diff-coverage: fail"])
        self.assertIn("precheck refused (docs-lint, diff-coverage)", self.sent[0][1])

    def test_a_running_client_and_no_pid_send_nothing(self):
        self.lane_file()
        for name, client, alive in (("running", 4242, lambda pid: True), ("no pid", 0, lambda pid: False)):
            with self.subTest(name):
                self.assertEqual(self.after(client=client, alive=alive), "")
        self.assertEqual(self.sent, [])

    def test_the_pid_checked_is_the_one_found(self):
        seen = []
        self.lane_file()
        self.after(alive=lambda pid: seen.append(pid) or True)
        self.assertEqual(seen, [4242])

    def test_a_lane_whose_inbox_is_gone_reaches_the_project_inbox_with_its_name(self):
        self.project_file()
        said = self.after()
        self.assertEqual([a for a, _ in self.sent], ["pipe-project"])
        self.assertTrue(self.sent[0][1].startswith("for llmorc2 (its inbox is gone): pre-push feat/x@"))
        self.assertTrue(said.startswith("noted:"))

    def test_a_worktree_with_no_lane_mark_goes_to_the_project_inbox_alone(self):
        (self.repo / ".git" / pipe_inbox.LANE_FILE).unlink()
        self.lane_file()
        self.project_file()
        self.after()
        self.assertEqual([a for a, _ in self.sent], ["pipe-project"])
        self.assertTrue(self.sent[0][1].startswith("pre-push feat/x@"))

    def test_no_inbox_anywhere_or_an_unreadable_head_sends_nothing(self):
        self.assertTrue(self.after().startswith("notify:"))
        self.assertEqual(self.sent, [])
        self.lane_file()
        self.assertEqual(self.after(run=git_says(128, "fatal")), "")
        self.assertEqual(self.sent, [])


class Client(unittest.TestCase):
    TABLE = {10: (1, "shell-host.exe"), 20: (10, "bash.exe"), 30: (20, "C:\\Program Files\\Git\\cmd\\git.exe"),
             40: (30, "git.exe"), 50: (40, "sh.exe"), 60: (50, "python.exe")}

    def test_the_nearest_git_above_the_precheck_is_the_push_command(self):
        self.assertEqual(push_notice.client_pid(self.TABLE, 60), 40)
        self.assertEqual(push_notice.client_pid({**self.TABLE, 40: (30, "GIT")}, 60), 40)

    def test_no_git_above_it_a_cycle_and_an_unknown_start_give_no_pid(self):
        for name, table, start in (("none", {k: v for k, v in self.TABLE.items() if k not in (30, 40)}, 60),
                                   ("only a helper", {1: (0, "init"), 2: (1, "git-remote-https.exe"), 3: (2, "python")}, 3),
                                   ("cycle", {1: (2, "a"), 2: (1, "b")}, 1), ("unknown", self.TABLE, 999),
                                   ("empty", {}, 5)):
            with self.subTest(name):
                self.assertEqual(push_notice.client_pid(table, start), 0)

    def test_the_process_table_holds_this_process_under_its_parent(self):
        table = push_notice.process_table()
        if not table:
            self.skipTest("no process reader on this platform")
        self.assertEqual(table[os.getpid()][0], os.getppid())
        self.assertIn("python", table[os.getpid()][1].lower())

    def test_a_hook_run_by_a_real_git_push_finds_the_live_push_and_sends_nothing(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            remote, work, out = root / "remote.git", root / "work", root / "out.txt"
            subprocess.run(["git", "init", "-q", "--bare", str(remote)], check=True)
            subprocess.run(["git", "init", "-q", str(work)], check=True)
            script = root / "probe.py"
            script.write_text(
                "import sys\n"
                f"sys.path.insert(0, {REPO_ROOT.as_posix()!r})\n"
                "from agent_tools import lane_status, push_notice\n"
                "pid = push_notice.client_pid()\n"
                "sent = push_notice.after('p', '.', 0, [], pid, send=lambda *a, **k: 'SENT')\n"
                f"open({out.as_posix()!r}, 'w').write(f'{{pid}} {{lane_status.alive(pid)}} {{sent!r}}')\n",
                encoding="utf-8")
            hook = work / ".git" / "hooks" / "pre-push"
            hook.write_text(f'#!/bin/sh\n"{Path(sys.executable).as_posix()}" "{script.as_posix()}"\n',
                            encoding="utf-8", newline="\n")
            hook.chmod(0o755)
            env = {**os.environ, "GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@t", "GIT_COMMITTER_NAME": "t",
                   "GIT_COMMITTER_EMAIL": "t@t"}
            for argv in (["git", "commit", "-q", "--allow-empty", "-m", "x"],
                         ["git", "push", "-q", str(remote), "HEAD:refs/heads/x"]):
                done = subprocess.run(argv, cwd=work, env=env, capture_output=True, text=True, check=False)
                self.assertEqual(done.returncode, 0, done.stderr)
            pid, alive, sent = out.read_text(encoding="utf-8").split(" ", 2)
            self.assertGreater(int(pid), 1)
            self.assertEqual((alive, sent), ("True", "''"))


class Wiring(Case):
    def run_main(self, status=0, write=None):
        out = mock.Mock()
        if write:
            out.write.side_effect = write
        with mock.patch.object(cli_precheck.precheck, "checkout_here", return_value=str(self.repo)), \
                mock.patch.object(precheck_hook, "pre_push", lambda *a, **k: (status, ["docs-lint: fail"])), \
                mock.patch.object(precheck_hook, "main_stdin", lambda: []), \
                mock.patch.object(cli_precheck.push_notice, "client_pid", return_value=77), \
                mock.patch.object(cli_precheck.push_notice, "after") as after, \
                mock.patch.object(cli_precheck, "_precheck_project", return_value=SimpleNamespace(root=self.repo, github="", name="llmorch", profile=None)), \
                mock.patch.object(lane_config, "precheck", return_value={}), \
                contextlib.redirect_stdout(out if write else io.StringIO()):
            return cli.main(["precheck", "--pre-push", "--project", "llmorch"]), after

    def test_the_pre_push_run_tells_the_notice_its_result_and_the_pid_found_first(self):
        status, after = self.run_main(1)
        self.assertEqual(status, 1)
        after.assert_called_once_with("llmorch", str(self.repo), 1, ["docs-lint: fail"], 77)

    def test_a_closed_output_does_not_change_the_exit_status(self):
        def closed(text):
            raise BrokenPipeError

        status, after = self.run_main(1, write=closed)
        self.assertEqual((status, after.call_count), (1, 1))


if __name__ == "__main__":
    unittest.main()
