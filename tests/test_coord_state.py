import clean_env  # noqa: F401  # isort: skip
import contextlib
import io
import json
import os
import stat
import subprocess
import sys
import unittest
from pathlib import Path
from unittest import mock

from plugin.hooks import ci_inbox, common, prompt_alert, state_check
from tasks import projects
from tests.coord_support import REAL_NOTICE, CoordCase, run_hook

BLOCK = {"lane_prefix": "lane", "coordinator": "lane1", "state_dir": "state", "board": {
    "allowed": ["coordination.md", "roadmap.md", "sweeps/test-metrics.csv", "sweeps/*-last.txt", "view-fixtures/*.py",
                "run-settings/conditions.json", "run-settings/Havne/*.ini", "run-settings/plugins/store.json"],
    "max_lines": {"coordination.md": 5}, "max_bytes": 100, "file_bytes": {"coordination.md": 30}}}


class StateCheckTests(CoordCase):

    def setUp(self):
        super().setUp()
        self.configure(BLOCK)

    def problems(self):
        rule = projects.load_project("demo", self.projects).coordination
        return state_check.problems(self.state, rule)

    def put(self, rel, text="x"):
        path = self.state / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")

    def test_a_tree_inside_its_globs_has_no_problems_nested_folders_included(self):
        for rel in ("coordination.md", "roadmap.md", "sweeps/test-metrics.csv", "sweeps/a-last.txt",
                    "view-fixtures/make_a.py", "run-settings/conditions.json", "run-settings/Havne/Havne.ini",
                    "run-settings/plugins/store.json"):
            self.put(rel)
        self.put(".git/config")
        self.assertEqual(self.problems(), [])

    def test_each_stray_file_or_folder_is_a_problem_that_names_the_fix(self):
        for rel, expect in [
            ("notes.md", "notes.md: not an allowed name"),
            ("a.log", "a.log: a log"),
            ("sweeps/a.log", "sweeps/a.log: a log"),
            ("sweeps/raw.txt", "sweeps/raw.txt: not an allowed name"),
            ("sweeps/deep/a-last.txt", "sweeps/deep/: not allowed here"),
            ("other/a.csv", "other/: not allowed here"),
            ("view-fixtures/a.md", "view-fixtures/a.md: not an allowed name"),
            ("run-settings/Havne/Havne.json", "run-settings/Havne/Havne.json: not an allowed name"),
            ("run-settings/plugins/other.json", "run-settings/plugins/other.json: not an allowed name"),
            ("run-settings/x/store.json", "run-settings/x/: not allowed here"),
        ]:
            with self.subTest(rel):
                self.put(rel)
                found = self.problems()
                self.assertTrue(any(p.startswith(expect) and "raw output and logs go outside" in p for p in found), found)
                (self.state / rel).unlink()
                for d in sorted((p for p in self.state.rglob("*") if p.is_dir()), reverse=True):
                    if not any(d.iterdir()):
                        d.rmdir()

    def test_a_file_has_its_own_byte_cap_else_the_default_and_a_board_its_line_cap(self):
        self.put("roadmap.md", "x" * 101)
        self.assertIn("roadmap.md: over 100 bytes", self.problems()[0])
        self.put("roadmap.md", "x" * 100)
        self.assertEqual(self.problems(), [])
        self.put("coordination.md", "x" * 31)
        self.assertIn("coordination.md: over 30 bytes", self.problems()[0])
        self.put("coordination.md", "a\n" * 6)
        self.assertIn("coordination.md: over 5 lines (replace, never append)", self.problems()[0])
        self.put("coordination.md", "a\n" * 5)
        self.assertEqual(self.problems(), [])

    def run_mode(self, *flags, data=None):
        return run_hook(state_check, self.argv() + list(flags), data)

    def test_the_modes_report_the_same_problems_with_their_own_exit_codes(self):
        self.put("notes.md")
        inside = {"tool_input": {"file_path": str(self.state / "notes.md")}}
        outside = {"tool_input": {"file_path": str(self.tmp / "src.py")}}
        self.assertEqual(self.run_mode()[0], 1)
        self.assertIn("over its allowlist", self.run_mode()[2])
        code, out, _ = self.run_mode("--session")
        self.assertEqual(code, 0)
        self.assertIn("notes.md: not an allowed name", out)
        self.assertEqual(self.run_mode("--hook", data=inside)[0], 2)
        self.assertEqual(self.run_mode("--hook", data=outside)[0], 0)
        self.assertEqual(self.run_mode("--hook", data={})[0], 0)
        self.assertEqual(self.run_mode("--hook", data={"tool_input": "x"})[0], 0)

    def test_a_missing_state_folder_is_a_failure_only_when_run_by_hand(self):
        self.state.rmdir()
        self.assertEqual(self.run_mode()[0], 2)
        self.assertIn("coordination.state_dir", self.run_mode()[2])
        self.assertEqual(self.run_mode("--session")[0], 0)
        self.assertEqual(self.run_mode("--hook", data={})[0], 0)

    def test_a_config_that_cannot_be_read_is_reported_without_failing_a_session(self):
        self.configure(None)
        code, out, _ = self.run_mode("--session")
        self.assertEqual(code, 0)
        self.assertIn("no coordination block", out)
        self.assertEqual(self.run_mode()[0], 2)


class CiInboxTests(CoordCase):
    ENV = {"CLAUDE_CODE_MESSAGING_SOCKET": "sock-a", "CLAUDE_CODE_MESSAGING_TOKEN": "tok-a"}

    def setUp(self):
        super().setUp()
        self.home = self.tmp / "home"
        self.shared = self.tmp / "shared" / "box.json"
        self.envfile = self.tmp / "env.sh"
        self.main = self.tmp / "main"
        (self.main / ".git").mkdir(parents=True)

    def tree(self, name, marked=""):
        tree, git = self.tmp / name, self.tmp / (name + ".git")
        tree.mkdir()
        git.mkdir()
        (tree / ".git").write_text(f"gitdir: {git}\n", encoding="utf-8")
        if marked:
            (git / "agent_tools-lane").write_text(marked + "\n", encoding="utf-8")
        return tree

    def block(self, **extra):
        self.configure({"lane_prefix": "lane", "coordinator": "lane1", "state_dir": "state", **extra},
                       notify={"inbox_file": str(self.shared)})

    def run_as(self, env=None, session="s1", cwd=None):
        env = {**self.ENV, "CLAUDE_ENV_FILE": str(self.envfile), **(env or {})}
        data = {"session_id": session, "cwd": str(cwd or self.main)}
        return run_hook(ci_inbox, self.argv(), data, environ=env, home=self.home)

    def saved(self, path):
        return json.loads(path.read_text(encoding="utf-8"))

    def mine(self, session="s1"):
        return self.home / ".claude" / "demo-inbox" / f"{session}.json"

    def test_every_session_gets_its_own_inbox_and_its_path_is_exported(self):
        self.block(role_env="LANE_ROLE")
        self.assertEqual(self.run_as(session="a/b c")[::2], (0, ""))
        self.assertEqual(self.saved(self.mine("a_b_c"))["socket"], "sock-a")
        self.assertEqual(self.envfile.read_text(encoding="utf-8"),
                         "export DEMO_INBOX='" + str(self.mine("a_b_c")).replace(chr(92), "/") + "'\n")

    def test_only_the_coordinators_session_writes_the_shared_inbox_when_a_role_is_set(self):
        self.block(role_env="LANE_ROLE")
        self.run_as({"LANE_ROLE": "lane3", "CLAUDE_CODE_MESSAGING_SOCKET": "sock-b"}, session="lane")
        self.assertFalse(self.shared.exists())
        self.run_as({"LANE_ROLE": "lane1"}, session="boss")
        self.assertEqual(self.saved(self.shared)["socket"], "sock-a")
        self.run_as({"LANE_ROLE": "lane3", "CLAUDE_CODE_MESSAGING_SOCKET": "sock-b", "CLAUDE_CODE_MESSAGING_TOKEN": "tok-b"}, session="lane")
        self.assertEqual(self.saved(self.shared)["socket"], "sock-a")
        self.assertEqual(self.saved(self.mine("lane"))["token"], "tok-b")

    def test_the_session_holding_the_saved_pipe_refreshes_it_without_the_role(self):
        self.block(role_env="LANE_ROLE", role_value="boss")
        self.run_as({"LANE_ROLE": "boss"})
        self.run_as({"CLAUDE_CODE_MESSAGING_TOKEN": "tok-new"}, session="again")
        self.assertEqual(self.saved(self.shared)["token"], "tok-new")

    def test_with_no_role_a_session_never_takes_an_inbox_a_live_session_holds_and_replaces_one_whose_pipe_is_dead(self):
        self.block()
        live = self.tmp / "live-pipe"
        live.write_text("", encoding="utf-8")
        self.run_as({"CLAUDE_CODE_MESSAGING_SOCKET": str(live)})
        self.run_as({"CLAUDE_CODE_MESSAGING_SOCKET": "sock-b"}, session="other")
        self.assertEqual(self.saved(self.shared)["socket"], str(live))
        live.unlink()
        self.run_as({"CLAUDE_CODE_MESSAGING_SOCKET": "sock-b"}, session="other")
        self.assertEqual(self.saved(self.shared)["socket"], "sock-b")

    def test_a_second_coordinator_session_takes_the_named_inbox_once_the_first_ones_pipe_is_closed(self):
        named = self.mine("lane1")
        for role in (None, "LANE_ROLE"):
            with self.subTest(role=role):
                self.block(**({"role_env": role} if role else {}))
                named.unlink(missing_ok=True)
                boss = {"LANE_ROLE": "lane1"} if role else {}
                live = self.tmp / "live-pipe"
                live.write_text("", encoding="utf-8")
                self.run_as({**boss, "CLAUDE_CODE_MESSAGING_SOCKET": str(live)}, session="boss")
                self.assertEqual(self.saved(named)["socket"], str(live))
                lane3 = {"LANE_ROLE": "lane3"} if role else {}
                for name, env, cwd in (("helper in the main checkout", {}, self.main),
                                       ("lane", lane3, self.tree(f"lane-{role}", "lane3"))):
                    self.run_as({**env, "CLAUDE_CODE_MESSAGING_SOCKET": "sock-b"}, session=name, cwd=cwd)
                    self.assertEqual(self.saved(named)["socket"], str(live), name)
                live.unlink()
                self.run_as({**lane3, "CLAUDE_CODE_MESSAGING_SOCKET": "sock-b"}, session="lane", cwd=self.tmp / f"lane-{role}")
                self.assertEqual(self.saved(named)["socket"], str(live))
                self.run_as({**boss, "CLAUDE_CODE_MESSAGING_SOCKET": "sock-c"}, session="boss2")
                self.assertEqual(self.saved(named)["socket"], "sock-c")

    def test_with_no_role_only_a_main_checkout_session_with_no_lane_mark_is_the_coordinator(self):
        self.block()
        for name, cwd in (("marked", self.tree("marked", "lane3")), ("unmarked", self.tree("unmarked")), ("elsewhere", self.tmp)):
            with self.subTest(name):
                self.run_as(session=name, cwd=cwd)
                self.assertFalse(self.shared.exists())
        self.run_as(session="boss", cwd=self.main)
        self.assertEqual(self.saved(self.shared)["socket"], "sock-a")

    def test_a_main_checkout_session_without_the_role_variable_gets_a_notice_naming_it_and_its_value(self):
        self.block(role_env="LANE_ROLE", role_value="boss")
        cases = [({}, self.main, True), ({"LANE_ROLE": "boss"}, self.main, False), ({}, self.tree("w", "lane3"), False),
                 ({}, self.tree("v"), False), ({}, self.tmp, False)]
        for env, cwd, notice in cases:
            with self.subTest(env=env, cwd=cwd.name):
                out = self.run_as(env, cwd=cwd)[1]
                self.assertEqual(bool(out), notice)
                if notice:
                    text = json.loads(out)["hookSpecificOutput"]["additionalContext"]
                    self.assertIn("LANE_ROLE=boss", text)
        self.block()
        self.assertEqual(self.run_as()[1], "")

    def test_with_a_role_set_a_lane_never_replaces_a_dead_pipe_and_the_coordinator_does(self):
        self.block(role_env="LANE_ROLE")
        self.run_as({"LANE_ROLE": "lane1"}, session="boss")
        self.run_as({"LANE_ROLE": "lane3", "CLAUDE_CODE_MESSAGING_SOCKET": "sock-b"}, session="lane")
        self.assertEqual(self.saved(self.shared)["socket"], "sock-a")
        self.run_as({"LANE_ROLE": "lane1", "CLAUDE_CODE_MESSAGING_SOCKET": "sock-c"}, session="boss2")
        self.assertEqual(self.saved(self.shared)["socket"], "sock-c")

    def test_no_notify_entry_writes_no_shared_inbox_and_a_missing_pipe_warns_without_failing(self):
        self.configure()
        self.assertEqual(self.run_as()[::2], (0, ""))
        self.assertFalse(self.shared.exists())
        self.assertTrue(self.mine().exists())
        self.block()
        code, _, err = self.run_as({"CLAUDE_CODE_MESSAGING_SOCKET": ""}, session="none")
        self.assertEqual(code, 0)
        self.assertIn("CLAUDE_CODE_MESSAGING_SOCKET", err)
        self.assertFalse(self.mine("none").exists())

    def test_a_shared_inbox_another_tool_has_locked_is_left_alone_and_the_session_inbox_still_written(self):
        self.block()
        self.shared.parent.mkdir()
        self.shared.write_text('{"socket": "held", "token": "t"}', encoding="utf-8")
        os.chmod(self.shared, stat.S_IREAD)
        self.addCleanup(os.chmod, self.shared, stat.S_IWRITE | stat.S_IREAD)
        self.assertEqual(self.run_as({"CLAUDE_CODE_MESSAGING_SOCKET": "held"})[::2], (0, ""))
        self.assertEqual(self.saved(self.shared), {"socket": "held", "token": "t"})
        self.assertEqual(self.saved(self.mine())["socket"], "held")
        self.assertEqual([p.name for p in self.shared.parent.iterdir()], ["box.json"])

    def test_a_session_in_a_lane_marked_worktree_saves_the_lane_inbox_at_each_start_and_one_elsewhere_saves_none(self):
        self.block()
        tree, git = self.tmp / "tree", self.tmp / "tree.git"
        (tree / "sub").mkdir(parents=True)
        git.mkdir()
        (tree / ".git").write_text(f"gitdir: {git}\n", encoding="utf-8")
        lane = self.home / ".claude" / "demo-inbox" / "havne4.json"
        self.assertEqual(run_hook(ci_inbox, self.argv(), {"session_id": "s0", "cwd": str(tree)}, environ=self.ENV, home=self.home)[::2], (0, ""))
        self.assertFalse(lane.exists())
        (git / "agent_tools-lane").write_text("havne4\n", encoding="utf-8")
        for sock, session in (("sock-a", "s1"), ("sock-b", "s2")):
            run_hook(ci_inbox, self.argv(), {"session_id": session, "cwd": str(tree / "sub")},
                     environ={**self.ENV, "CLAUDE_CODE_MESSAGING_SOCKET": sock}, home=self.home)
            self.assertEqual(self.saved(lane)["socket"], sock)
        run_hook(ci_inbox, self.argv(), {"session_id": "s3", "cwd": str(self.tmp)}, environ=self.ENV, home=self.home)
        self.assertEqual(self.saved(lane)["socket"], "sock-b")
        self.assertEqual(sorted(p.name for p in lane.parent.iterdir()), ["havne4.json", "s0.json", "s1.json", "s2.json", "s3.json"])

    def test_a_write_the_system_refuses_leaves_no_partial_file(self):
        self.block()
        real = os.replace

        def refuse(src, dst):
            if Path(dst) == self.shared:
                raise PermissionError("locked")
            return real(src, dst)

        with mock.patch("os.replace", refuse):
            self.assertEqual(self.run_as()[::2], (0, ""))
        self.assertFalse(self.shared.exists())
        self.assertEqual(list(self.shared.parent.iterdir()), [])
        self.assertTrue(self.mine().exists())


class PromptAlertTests(CoordCase):
    DATA = {"message": "Needs your permission to use Bash", "cwd": "wt/lane3", "notification_type": "permission_prompt"}

    def run_alert(self, env=None, data=None, **entry):
        self.configure({"lane_prefix": "lane", "coordinator": "lane1", "state_dir": "state", "role_env": "LANE_ROLE",
                        "role_value": "lane1"}, **entry)
        with mock.patch("tasks.pipe_inbox.send_texts", return_value="") as sent:
            code = run_hook(prompt_alert, self.argv(), self.DATA if data is None else data, environ=env or {})[0]
        return code, sent.call_args_list

    def test_a_lane_prompt_is_one_line_in_the_shared_inbox_and_the_coordinators_own_is_not_sent(self):
        inbox = str(self.tmp / "box.json")
        code, calls = self.run_alert(notify={"inbox_file": inbox})
        self.assertEqual(code, 0)
        self.assertEqual(len(calls), 1)
        self.assertEqual(calls[0].args[0], Path(inbox))
        self.assertIn("lane3 waits on a permission prompt", calls[0].args[1][0])
        self.assertIn("never answer it", calls[0].args[1][0])
        self.assertEqual(self.run_alert({"LANE_ROLE": "lane1"}, notify={"inbox_file": inbox})[1], [])
        self.assertEqual(self.run_alert(notify={"inbox_file": inbox}, data={})[1], [])
        self.assertEqual(self.run_alert()[1], [])

    def test_with_no_role_a_prompt_from_the_main_checkout_with_no_lane_mark_is_the_coordinators_and_not_sent(self):
        inbox = str(self.tmp / "box.json")
        main = self.tmp / "main"
        (main / ".git").mkdir(parents=True)
        wt, git = self.tmp / "wt", self.tmp / "wt.git"
        wt.mkdir()
        git.mkdir()
        (wt / ".git").write_text(f"gitdir: {git}\n", encoding="utf-8")
        for cwd, sends in ((main, 0), (wt, 1)):
            with self.subTest(cwd=cwd.name), mock.patch("tasks.pipe_inbox.send_texts", return_value="") as sent:
                self.configure({"lane_prefix": "lane", "coordinator": "lane1", "state_dir": "state"}, notify={"inbox_file": inbox})
                run_hook(prompt_alert, self.argv(), {**self.DATA, "cwd": str(cwd)}, environ={})
                self.assertEqual(sent.call_count, sends)
        (git / "agent_tools-lane").write_text("lane3\n", encoding="utf-8")
        (main / ".git" / "agent_tools-lane").write_text("lane3\n", encoding="utf-8")
        with mock.patch("tasks.pipe_inbox.send_texts", return_value="") as sent:
            run_hook(prompt_alert, self.argv(), {**self.DATA, "cwd": str(main)}, environ={})
            self.assertEqual(sent.call_count, 1)

    def test_the_owner_gets_a_desktop_notice_from_a_lane_with_no_inbox_or_a_failed_send_and_never_from_the_coordinator(self):
        inbox = str(self.tmp / "box.json")
        for env, entry, sends in [({}, {"notify": {"inbox_file": inbox}}, 1), ({}, {}, 1), ({"LANE_ROLE": "lane1"}, {"notify": {"inbox_file": inbox}}, 0)]:
            with self.subTest(env=env, entry=entry), mock.patch("plugin.hooks.common.desktop_notice") as shown:
                self.run_alert(env, **entry)
                self.assertEqual(shown.call_count, sends)
                if sends:
                    self.assertIn("lane3 waits on a permission prompt", shown.call_args.args[1])

    def test_the_desktop_notice_is_a_hidden_toast_on_windows_only_and_honors_the_opt_out(self):
        with mock.patch.dict(os.environ), mock.patch("subprocess.run", return_value=mock.Mock(returncode=0)) as popen:
            os.environ.pop("LLMORCH_NO_DESKTOP_NOTICE", None)
            for platform, calls in [("win32", 1), ("linux", 0)]:
                popen.reset_mock()
                with mock.patch("sys.platform", platform):
                    REAL_NOTICE("title", "it's \"quoted\" $x")
                self.assertEqual(popen.call_count, calls)
            popen.reset_mock()
            with mock.patch("sys.platform", "win32"):
                REAL_NOTICE("title", "it's \"quoted\" $x")
            self.assertEqual(popen.call_args.args[0][0], "powershell")
            self.assertNotIn("quoted", " ".join(popen.call_args.args[0]))
            self.assertEqual(popen.call_args.kwargs["env"]["LLMORC_NOTICE_TEXT"], "it's \"quoted\" $x")
            os.environ["LLMORCH_NO_DESKTOP_NOTICE"] = "1"
            popen.reset_mock()
            with mock.patch("sys.platform", "win32"):
                REAL_NOTICE("t", "x")
            popen.assert_not_called()

    def test_a_toast_that_hangs_or_fails_costs_one_stderr_line_and_is_bounded(self):
        failed = mock.Mock(returncode=1, stderr="no  toast\nhere")
        cases = [("hang", subprocess.TimeoutExpired("powershell", 10), "no answer in 10 seconds"),
                 ("missing", FileNotFoundError("powershell"), "powershell"),
                 ("exit", failed, "no toast here")]
        for name, effect, want in cases:
            with self.subTest(name), mock.patch.dict(os.environ), mock.patch("sys.platform", "win32"):
                os.environ.pop("LLMORCH_NO_DESKTOP_NOTICE", None)
                run = mock.Mock(side_effect=effect) if isinstance(effect, Exception) else mock.Mock(return_value=effect)
                with mock.patch("subprocess.run", run), contextlib.redirect_stderr(io.StringIO()) as err:
                    REAL_NOTICE("t", "x")
                self.assertEqual(run.call_args.kwargs["timeout"], common.NOTICE_SECONDS)
                self.assertEqual(err.getvalue().count("\n"), 1)
                self.assertIn(want, err.getvalue())

    def transcript(self, *rows):
        path = self.tmp / "session.jsonl"
        path.write_text("".join(json.dumps(r) + "\n" for r in rows), encoding="utf-8")
        return str(path)

    def test_the_alert_names_the_lane_by_its_role_then_its_lane_mark_then_its_session_name_then_its_folder(self):
        main = self.tmp / "main"
        (main / ".git").mkdir(parents=True)
        named, renamed = {"type": "agent-name", "agentName": "lane-4"}, {"type": "custom-title", "customTitle": "side work"}
        cases = [("role", {"LANE_ROLE": "lane7"}, "lane5", [named], "lane7"), ("mark", {}, "lane5", [named], "lane5"),
                 ("session", {}, None, [named, {"type": "user"}], "lane4"), ("renamed", {}, None, [named, renamed], "side work"),
                 ("unnamed", {}, None, [{"type": "user"}], "main"), ("folder", {}, None, None, "main")]
        for name, env, mark, rows, who in cases:
            with self.subTest(name):
                (main / ".git" / "agent_tools-lane").unlink(missing_ok=True)
                if mark:
                    (main / ".git" / "agent_tools-lane").write_text(mark + "\n", encoding="utf-8")
                data = {**self.DATA, "cwd": str(main), **({"transcript_path": self.transcript(*rows)} if rows else {})}
                _, calls = self.run_alert(env, data=data, notify={"inbox_file": str(self.tmp / "box.json")})
                self.assertEqual(len(calls), 1)
                self.assertTrue(calls[0].args[1][0].startswith(f"{who} waits"), calls[0].args[1][0])

    def test_a_prompt_notice_carries_the_open_call_from_the_transcript_and_none_when_it_holds_none(self):
        def call(key, tool, **given):
            return {"type": "assistant", "message": {"content": [{"type": "tool_use", "id": key, "name": tool, "input": given}]}}

        def result(key):
            return {"type": "user", "message": {"content": [{"type": "tool_result", "tool_use_id": key, "content": "ok"}]}}

        restore = call("t2", "Bash", command="cd wt/lane3 &&\n  git checkout -- a.py")
        cases = [("the open command", [call("t1", "Read", file_path="a.py"), result("t1"), restore], " [cd wt/lane3 && git checkout -- a.py]"),
                 ("the first of two open", [restore, call("t3", "Bash", command="ls")], " [cd wt/lane3 && git checkout -- a.py]"),
                 ("an edit by tool and path", [call("t4", "Edit", file_path="wt\\a.py")], " [Edit wt/a.py]"),
                 ("a tool with no target", [call("t5", "ExitPlanMode")], " [ExitPlanMode]"),
                 ("a side thread's call is not it", [{**restore, "isSidechain": True}], ""),
                 ("an answered call", [restore, result("t2")], ""),
                 ("a later message closes it", [restore, {"type": "user", "message": {"content": "go on"}}], ""),
                 ("no transcript", None, "")]
        for name, rows, call_text in cases:
            with self.subTest(name):
                data = {**self.DATA, "transcript_path": self.transcript(*rows) if rows else str(self.tmp / "none.jsonl")}
                _, calls = self.run_alert(data=data, notify={"inbox_file": str(self.tmp / "box.json")})
                self.assertEqual(len(calls), 1)
                self.assertTrue(calls[0].args[1][0].endswith(": " + self.DATA["message"] + call_text), calls[0].args[1][0])

    def test_a_long_reason_never_costs_the_line_its_command_and_a_long_command_is_cut_with_a_mark(self):
        reason, command = "this discards uncommitted work: " + "restore from your own backup copy " * 12, "cd wt/lane3 && git checkout -- a.py"
        said = prompt_alert.line(self.DATA, reason, "lane3", command)
        self.assertTrue(said.startswith("lane3 waits on a permission prompt (report it to the owner; never answer it): this discards"), said)
        self.assertTrue(said.endswith(f" [{command}]"), said)
        self.assertEqual(len(said), prompt_alert.LINE_CHARS)
        long = prompt_alert.line(self.DATA, reason, "lane3", "x" * 500)
        self.assertTrue(long.endswith(" [" + "x" * (prompt_alert.COMMAND_CHARS - 3) + "...]"), long)
        self.assertEqual(len(long), prompt_alert.LINE_CHARS)
        self.assertTrue(prompt_alert.line(self.DATA, "careful", "lane3").endswith(": careful"))

    def test_the_script_sends_under_isolated_mode_with_only_the_standard_library(self):
        inbox = self.tmp / "box.json"
        inbox.write_text(json.dumps({"socket": str(self.tmp / "no-such-pipe"), "token": "t", "written_utc": "2026-12-21T00:00:00Z"}), encoding="utf-8")
        self.configure({"lane_prefix": "lane", "coordinator": "lane1", "state_dir": "state"}, notify={"inbox_file": str(inbox)})
        path = Path(__file__).resolve().parent.parent / "plugin" / "hooks" / "prompt_alert.py"
        code = "import sys, runpy\nsys.modules['requests'] = None\nsys.argv = sys.argv[1:]\nrunpy.run_path(sys.argv[0], run_name='__main__')"
        done = subprocess.run([sys.executable, "-I", "-c", code, str(path), *self.argv()], input=json.dumps(self.DATA),
                              capture_output=True, text=True, cwd=self.tmp, env={**os.environ, "LLMORCH_NO_DESKTOP_NOTICE": "1"})
        self.assertNotIn("Traceback", done.stderr)
        self.assertIn("prompt_alert: not sent: pipe", done.stderr)


class ImportTests(CoordCase):
    PRINT = "print(json.dumps(sorted(m for m in sys.modules if m.split('.')[0] not in sys.stdlib_module_names)))\n"
    BASELINE = "import json, sys\n" + PRINT
    PROBE = ("import json, runpy, sys\n"
             "sys.argv = sys.argv[1:]\n"
             "try:\n    runpy.run_path(sys.argv[0], run_name='__main__')\n"
             "except SystemExit:\n    pass\n" + PRINT)
    ALLOWED = {"__main__", "plugin", "plugin.hooks", "plugin.hooks.common", "tasks", "tasks.projects", "tasks.github_host", "tasks.code_host", "tasks.route_rules",
               "tasks.router", "tasks.pipe_inbox", "plugin.coord_text", "tasks.root_files", "plugin.hooks.lane_session",
               "tasks.skills_config", "tasks.sweeps_rule", "tasks.hidden_console", "tasks.lane_docs", "tasks.profile_pin",
               "tasks.projects_ask", "tasks.projects_coordination", "tasks.projects_local",
               "tasks.coord_restart_config", "plugin.hooks.self_serve", "plugin.hooks.prompt_alert", "plugin.hooks.shell_text", "plugin.hooks.shell_scan", "plugin.hooks.shell_code", "plugin.hooks.shell_commands", "plugin.hooks.last_good", "plugin.hooks.start_gate",
               "plugin.hooks.deny_rules", "plugin.hooks.deny_commands", "plugin.hooks.deny_hook", "deny_hook_entry",
               "plugin.hooks.dispatch_live", "plugin.hooks.notice_cmd", "plugin.hooks.pr_text_ok",
               "plugin.hooks.web_mark"}

    def test_each_hook_script_runs_under_isolated_mode_importing_only_the_standard_library_and_the_light_modules(self):
        self.configure(notify={"inbox_file": str(self.tmp / "box.json")})
        (self.tmp / ".git").mkdir()
        (self.state / "coordination.md").write_text("| lane2 | cleared |\n", encoding="utf-8")
        env = {**os.environ, "HOME": str(self.tmp), "USERPROFILE": str(self.tmp), "CLAUDE_CODE_MESSAGING_SOCKET": "s",
               "CLAUDE_CODE_MESSAGING_TOKEN": "t", "LLMORCH_NO_DESKTOP_NOTICE": "1"}
        started = subprocess.run([sys.executable, "-I", "-c", self.BASELINE], capture_output=True, text=True, env=env,
                                 cwd=self.tmp)
        self.assertEqual(started.returncode, 0, started.stderr)
        baseline = set(json.loads(started.stdout.splitlines()[-1]))
        for script in ("start_gate", "clear_gate", "deny_commands", "state_check", "ci_inbox", "premise_loop", "root_clutter", "where_hint",
                       "message_shape", "prompt_alert", "wait_loop"):
            with self.subTest(script):
                path = Path(__file__).resolve().parent.parent / "plugin" / "hooks" / f"{script}.py"
                done = subprocess.run([sys.executable, "-I", "-c", self.PROBE, str(path), *self.argv()], input="{}",
                                      capture_output=True, text=True, env=env, cwd=self.tmp)
                self.assertEqual(done.returncode, 0, done.stderr)
                loaded = set(json.loads(done.stdout.splitlines()[-1]))
                self.assertEqual(loaded - baseline - self.ALLOWED, set(), script)
        self.assertTrue((self.tmp / "box.json").exists())
        saved = [p.name for p in (self.tmp / ".claude" / "demo-inbox").glob("*.json")]
        self.assertEqual((len(saved), "lane1.json" in saved), (2, True))

    def test_the_coordinator_hook_loads_its_heavy_modules_only_once_the_variable_and_coordination_restart_pass(self):
        """Every lane's SessionStart and Stop runs coord_restart: with no LLMORCH_COORD_RECORD, or one set under a project
        without coordination.restart, it loads only the light modules; with both it loads agent_tools.coord_save."""
        record = self.tmp / "record.json"
        record.write_text("{}", encoding="utf-8")
        path = Path(__file__).resolve().parent.parent / "plugin" / "hooks" / "coord_restart.py"
        env = {k: v for k, v in os.environ.items() if k != "LLMORCH_COORD_RECORD"}
        env.update(HOME=str(self.tmp), USERPROFILE=str(self.tmp), LLMORCH_NO_DESKTOP_NOTICE="1")
        baseline = set(json.loads(subprocess.run([sys.executable, "-I", "-c", self.BASELINE], capture_output=True,
                                                 text=True, env=env, cwd=self.tmp).stdout.splitlines()[-1]))
        for name, block, named, heavy in (("no variable", {"restart": {}}, {}, False),
                                          ("no coordination.restart", {}, {"LLMORCH_COORD_RECORD": str(record)}, False),
                                          ("both", {"restart": {}}, {"LLMORCH_COORD_RECORD": str(record)}, True)):
            with self.subTest(name):
                self.configure({"lane_prefix": "lane", "coordinator": "lane1", "state_dir": "state", **block})
                done = subprocess.run([sys.executable, "-I", "-c", self.PROBE, str(path), *self.argv()],
                                      input=json.dumps({"hook_event_name": "Stop", "session_id": "s1"}),
                                      capture_output=True, text=True, env={**env, **named}, cwd=self.tmp)
                self.assertEqual(done.returncode, 0, done.stderr)
                extra = set(json.loads(done.stdout.splitlines()[-1])) - baseline - self.ALLOWED
                self.assertEqual("agent_tools.coord_save" in extra, heavy, extra)
                if not heavy:
                    self.assertEqual(extra, set())


if __name__ == "__main__":
    unittest.main()
