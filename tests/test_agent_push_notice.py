"""The inbox line a lane gets when its push command was gone before the pre-push precheck ended."""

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
from agent_tools import precheck_hook, push_notice  # noqa: E402
from tasks import pipe_inbox, pr_notify  # noqa: E402
from tasks.board import Board  # noqa: E402

SHA = "a" * 40
ENV = {push_notice.CLIENT_ENV: "4242"}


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

    def after(self, status=0, lines=(), env=ENV, alive=lambda pid: False, run=None):
        def send(address, data):
            self.sent.append((address, json.loads(data.splitlines()[1])["message"]["content"]))

        with mock.patch.object(pr_notify, "send", send), \
                mock.patch.object(pr_notify, "inbox_file", lambda board, project: inbox):
            return push_notice.after("llmorch", str(self.repo), status, list(lines), env=env, alive=alive,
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

    def test_a_running_client_and_a_hook_that_passed_no_pid_send_nothing(self):
        self.lane_file()
        for name, env, alive in (("running", ENV, lambda pid: True), ("no pid", {}, lambda pid: False),
                                 ("not a number", {push_notice.CLIENT_ENV: "x"}, lambda pid: False)):
            with self.subTest(name):
                self.assertEqual(self.after(env=env, alive=alive), "")
        self.assertEqual(self.sent, [])

    def test_the_client_pid_checked_is_the_one_the_hook_passed(self):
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


class Wiring(Case):
    def run_main(self, status=0, write=None):
        out = mock.Mock()
        if write:
            out.write.side_effect = write
        with mock.patch.object(cli.precheck, "checkout_here", return_value=str(self.repo)), \
                mock.patch.object(precheck_hook, "pre_push", lambda *a, **k: (status, ["docs-lint: fail"])), \
                mock.patch.object(precheck_hook, "main_stdin", lambda: []), \
                mock.patch.object(cli.push_notice, "after") as after, \
                mock.patch.object(cli, "_precheck_project", return_value=SimpleNamespace(root=self.repo, github="", name="llmorch")), \
                mock.patch.object(cli.lane_config, "precheck", return_value={}), \
                contextlib.redirect_stdout(out if write else io.StringIO()):
            return cli.main(["precheck", "--pre-push", "--project", "llmorch"]), after

    def test_the_pre_push_run_tells_the_notice_its_result(self):
        status, after = self.run_main(1)
        self.assertEqual(status, 1)
        after.assert_called_once_with("llmorch", str(self.repo), 1, ["docs-lint: fail"])

    def test_a_closed_output_does_not_change_the_exit_status(self):
        def closed(text):
            raise BrokenPipeError

        status, after = self.run_main(1, write=closed)
        self.assertEqual((status, after.call_count), (1, 1))


class HookText(unittest.TestCase):
    def test_the_hook_passes_the_push_commands_pid_to_the_precheck(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            tool = root / "tool" / "agent_tools"
            tool.mkdir(parents=True)
            for name in ("__init__", "precheck", "precheck_hook"):
                (tool / f"{name}.py").write_text("", encoding="utf-8")
            (tool / "__main__.py").write_text(
                f"import os, sys\nopen(sys.argv[0] + '.pid', 'w').write(os.environ.get({push_notice.CLIENT_ENV!r}, 'unset'))\n",
                encoding="utf-8")
            (root / "pre-push").write_text(precheck_hook.hook_text("havne", (root / "tool").as_posix()),
                                           encoding="utf-8", newline="\n")
            env = {k: v for k, v in os.environ.items() if k != "LLMORC_DIR"}
            done = subprocess.run(["sh", str(root / "pre-push"), "origin", "url"], input="", text=True,
                                  capture_output=True, env=env, cwd=tmp, check=False)
            self.assertEqual(done.returncode, 0, done.stderr)
            self.assertRegex((tool / "__main__.py.pid").read_text(encoding="utf-8"), r"^\d+$")


if __name__ == "__main__":
    unittest.main()
