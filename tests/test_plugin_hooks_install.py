import clean_env  # noqa: F401  # isort: skip
import contextlib
import io
import json
import os
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from plugin import __main__ as cli
from plugin import check, install, settings_hooks
from tests.coord_support import EXAMPLE_DENY
from tests.test_plugin_install import _git_repo


class HooksInstallTests(unittest.TestCase):

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.tmp = Path(tmp.name)
        self.repo = _git_repo(self.tmp / "repo")
        self.projects = self.tmp / "projects.json"
        self.settings = self.repo / ".claude" / "settings.json"
        (self.tmp / "deny.json").write_text(EXAMPLE_DENY.read_text(encoding="utf-8"), encoding="utf-8")
        self.configure()

    def configure(self, coordination="default", **entry):
        if coordination == "default":
            coordination = {"lane_prefix": "lane", "coordinator": "lane1", "state_dir": "state",
                            "deny_file": "deny.json"}
        body = {"root": "repo", **entry}
        if coordination is not None:
            body["coordination"] = coordination
        self.projects.write_text(json.dumps({"projects": {"demo": body}}), encoding="utf-8")

    def hooks(self, **kw):
        return install.hooks(str(self.repo), projects_file=self.projects, **kw)

    def saved(self):
        return json.loads(self.settings.read_text(encoding="utf-8"))

    def commands(self):
        found = [(e, g.get("matcher"), h["command"].split("plugin/hooks/")[1].split('"')[0])
                 for e, gs in self.saved()["hooks"].items() for g in gs for h in g["hooks"]]
        return sorted(found, key=lambda t: (t[0], t[1] or "", t[2]))

    def test_a_dry_run_is_the_default_and_writes_nothing(self):
        out = self.hooks()
        self.assertEqual((out["result"], out["next"]), ("dry run", "rerun with --apply to write it"))
        self.assertEqual({h["state"] for h in out["hooks"]}, {"added"})
        self.assertFalse((self.repo / ".claude").exists())

    def test_apply_writes_each_hook_under_its_event_and_matcher(self):
        out = self.hooks(apply=True)
        self.assertEqual(out["result"], "written")
        self.assertEqual(self.commands(), [
            ("PostToolUse", None, "context_warn.py"),
            ("PostToolUse", "Bash|PowerShell", "premise_loop.py"),
            ("PostToolUse", "Edit|Write", "state_check.py"),
            ("PostToolUseFailure", "Bash|PowerShell", "premise_loop.py"),
            ("PreToolUse", None, "model_gate.py"),
            ("PreToolUse", "Bash|PowerShell", "where_hint.py"),
            ("PreToolUse", "Bash|PowerShell|Edit|Write|NotebookEdit|MultiEdit", "deny_commands.py"),
            ("PreToolUse", "Bash|PowerShell|Monitor", "wait_loop.py"),
            ("PreToolUse", "Edit|Write|MultiEdit", "clear_gate.py"),
            ("PreToolUse", "SendMessage", "start_gate.py"),
            ("PreToolUse", "SendMessage|Agent|Task", "message_shape.py"),
            ("PreToolUse", "Write|Bash|PowerShell", "root_clutter.py"),
            ("SessionStart", None, "state_check.py"),
            ("UserPromptSubmit", None, "model_gate.py"),
        ])
        commands = [h["command"] for gs in self.saved()["hooks"].values() for g in gs for h in g["hooks"]]
        self.assertTrue(all(c.startswith(f"{settings_hooks.interpreter()} -I ") and "/plugin/hooks/" in c and "--project demo" in c for c in commands))
        self.assertEqual(sorted(c.rsplit(" ", 1)[1] for c in commands if c.endswith(("--hook", "--session"))),
                         ["--hook", "--session"])

    def test_check_names_a_hook_the_saved_settings_lack_and_the_fix(self):
        self.configure(notify={"inbox_file": str(self.tmp / "inbox.json")})
        self.hooks(apply=True)
        self.assertEqual(check.stale_hooks(self.repo, "demo", self.projects), {"missing": []})
        data = self.saved()
        del data["hooks"]["Notification"]
        self.settings.write_text(json.dumps(data), encoding="utf-8")
        found = check.stale_hooks(self.repo, "demo", self.projects)
        self.assertEqual(found["missing"], ["prompt_alert"])
        self.assertIn("plugin hooks", found["note"])

    def test_a_rerun_changes_no_byte_and_says_so(self):
        self.hooks(apply=True)
        before = self.settings.read_bytes()
        again = self.hooks(apply=True)
        self.assertEqual((again["result"], again["next"], self.settings.read_bytes()), ("unchanged", "nothing to change", before))
        self.assertEqual({h["state"] for h in again["hooks"]}, {"unchanged"})

    def test_the_deny_hook_needs_a_deny_file_and_the_inbox_hook_a_notify_entry(self):
        self.configure({"lane_prefix": "lane", "coordinator": "lane1", "state_dir": "state"})
        self.assertEqual(sorted(h["hook"] for h in self.hooks()["hooks"]),
                         ["clear_gate", "context_warn", "message_shape", "model_gate", "model_gate", "premise_loop", "premise_loop", "root_clutter",
                          "start_gate", "state_check", "state_check", "wait_loop", "where_hint"])
        self.configure(notify={"inbox_file": str(self.tmp / "inbox.json")})
        self.assertEqual(sorted(h["hook"] for h in self.hooks()["hooks"]),
                         ["ci_inbox", "clear_gate", "context_warn", "deny_commands", "message_shape", "model_gate", "model_gate", "premise_loop",
                          "premise_loop", "prompt_alert", "root_clutter", "start_gate", "state_check", "state_check", "wait_loop", "where_hint"])

    def test_hooks_that_are_not_ours_stay_whatever_runs(self):
        foreign = {"type": "command", "command": "python tools/lint.py"}
        self.settings.parent.mkdir()
        self.settings.write_text(json.dumps({
            "permissions": {"allow": ["Bash(ls)"]},
            "hooks": {"PreToolUse": [{"matcher": "SendMessage", "hooks": [foreign]},
                                      {"matcher": "Bash", "hooks": [foreign]}],
                      "Stop": [{"hooks": [foreign]}, {"matcher": "Idle", "hooks": []}]}}), encoding="utf-8")
        self.hooks(apply=True)
        saved = self.saved()
        self.assertEqual(saved["permissions"], {"allow": ["Bash(ls)"]})
        self.assertEqual(saved["hooks"]["Stop"], [{"hooks": [foreign]}, {"matcher": "Idle", "hooks": []}])
        self.assertEqual(saved["hooks"]["PreToolUse"][:2], [{"matcher": "SendMessage", "hooks": [foreign]},
                                                          {"matcher": "Bash", "hooks": [foreign]}])
        self.assertEqual(len([g for g in saved["hooks"]["PreToolUse"] if foreign in g["hooks"]]), 2)
        self.hooks(apply=True, uninstall=True)
        self.assertEqual(self.saved(), {"permissions": {"allow": ["Bash(ls)"]}, "hooks": {
            "PreToolUse": [{"matcher": "SendMessage", "hooks": [foreign]}, {"matcher": "Bash", "hooks": [foreign]}],
            "Stop": [{"hooks": [foreign]}, {"matcher": "Idle", "hooks": []}]}})

    def test_a_hook_of_ours_with_an_old_command_is_updated_in_place_and_keeps_its_other_keys(self):
        self.settings.parent.mkdir()
        old = {"type": "command", "command": 'python "/old/llmorch/plugin/hooks/start_gate.py" --project demo',
               "timeout": 5}
        self.settings.write_text(json.dumps({"hooks": {"PreToolUse": [{"matcher": "SendMessage", "hooks": [old]}]}}),
                                 encoding="utf-8")
        out = self.hooks(apply=True)
        self.assertEqual([h["state"] for h in out["hooks"] if h["hook"] == "start_gate"], ["updated"])
        group = self.saved()["hooks"]["PreToolUse"][0]
        self.assertEqual(group["hooks"][0]["timeout"], 5)
        self.assertNotIn("/old/", group["hooks"][0]["command"])
        self.assertEqual(len(group["hooks"]), 1)

    def test_a_hook_of_ours_under_the_wrong_matcher_moves_and_leaves_no_empty_group(self):
        self.settings.parent.mkdir()
        old = {"type": "command", "command": 'python "/x/plugin/hooks/start_gate.py" --project demo'}
        self.settings.write_text(json.dumps({"hooks": {"PreToolUse": [{"matcher": "Bash", "hooks": [old]}]}}),
                                 encoding="utf-8")
        self.hooks(apply=True)
        self.assertNotIn(("PreToolUse", "Bash", "start_gate.py"), self.commands())
        self.assertTrue(all(g["hooks"] for g in self.saved()["hooks"]["PreToolUse"]))
        self.assertIn(("PreToolUse", "SendMessage", "start_gate.py"), self.commands())

    def test_uninstall_removes_only_ours_and_a_file_left_empty_goes_with_its_folder(self):
        self.hooks(apply=True)
        dry = self.hooks(uninstall=True)
        self.assertEqual((dry["result"], len(dry["hooks"])), ("dry run", 14))
        self.assertTrue(self.settings.exists())
        gone = self.hooks(apply=True, uninstall=True)
        self.assertEqual((gone["result"], {h["state"] for h in gone["hooks"]}), ("removed", {"removed"}))
        self.assertFalse((self.repo / ".claude").exists())
        again = self.hooks(apply=True, uninstall=True)
        self.assertEqual((again["result"], again["hooks"]), ("unchanged", []))

    def test_uninstall_keeps_the_folder_and_other_settings(self):
        self.hooks(apply=True)
        data = self.saved()
        self.settings.write_text(json.dumps({**data, "model": "x"}), encoding="utf-8")
        (self.repo / ".claude" / "skills").mkdir()
        self.hooks(apply=True, uninstall=True)
        self.assertEqual(self.saved(), {"model": "x"})
        self.assertTrue((self.repo / ".claude" / "skills").is_dir())

    def test_refusals_name_the_fix_and_write_nothing(self):
        cases = [
            ("no block", lambda: self.configure(None), "has no coordination block"),
            ("a bad block", lambda: self.configure({"lane_prefix": "Lane"}), "coordination takes lane_prefix"),
            ("a missing deny file", lambda: (self.tmp / "deny.json").unlink(), "copy plugin/hooks/deny.example.json"),
            ("a bad deny file", lambda: (self.tmp / "deny.json").write_text("{"), "fix the JSON"),
            ("a settings file that is not JSON", lambda: (self.settings.parent.mkdir(), self.settings.write_text("{")),
             "fix or remove the file"),
            ("hooks as a list", lambda: (self.settings.parent.mkdir(), self.settings.write_text('{"hooks": []}')),
             "\"hooks\" is an object"),
            ("an event that is not a list", lambda: (self.settings.parent.mkdir(), self.settings.write_text(
                '{"hooks": {"PreToolUse": {}}}')), "hooks.PreToolUse must be a list"),
        ]
        for label, damage, fragment in cases:
            with self.subTest(label):
                self.setUp()
                damage()
                before = {p.relative_to(self.tmp): p.read_bytes() for p in self.tmp.rglob("*")
                          if p.is_file() and ".git" not in p.parts}
                with self.assertRaises(install.InstallError) as cm:
                    self.hooks(apply=True)
                self.assertIn(fragment, str(cm.exception))
                after = {p.relative_to(self.tmp): p.read_bytes() for p in self.tmp.rglob("*")
                         if p.is_file() and ".git" not in p.parts}
                self.assertEqual(before, after)

    def test_a_repository_with_no_entry_is_a_usage_error_unless_named(self):
        self.projects.write_text(json.dumps({"projects": {}}), encoding="utf-8")
        with self.assertRaises(install.UsageError) as cm:
            self.hooks()
        self.assertIn("run python plugin install first or pass --project", str(cm.exception))
        self.configure()
        self.assertEqual(self.hooks(project="demo")["result"], "dry run")

    def test_a_projects_file_other_than_the_checkouts_goes_into_each_command(self):
        self.hooks(apply=True)
        for gs in self.saved()["hooks"].values():
            for g in gs:
                for h in g["hooks"]:
                    self.assertIn(f'--projects-file "{self.projects.resolve().as_posix()}"', h["command"])

    def test_the_interpreter_is_python3_first_off_windows_python_first_on_it_else_this_one(self):
        both = {"python": "/usr/bin/python", "python3": "/usr/bin/python3"}.get
        self.assertEqual(settings_hooks.interpreter(both, nt=False), "python3")
        self.assertEqual(settings_hooks.interpreter(both, nt=True), "python")
        self.assertEqual(settings_hooks.interpreter({"python": "/x"}.get, nt=False), "python")
        self.assertEqual(settings_hooks.interpreter(lambda n: None, nt=False, executable="/opt/py 3/bin/python3"),
                         "/opt/py 3/bin/python3")
        with self.assertRaisesRegex(settings_hooks.SettingsError, "neither python3 nor python is on PATH"):
            settings_hooks.interpreter(lambda n: None, nt=False, executable="")
        [hook] = settings_hooks.wanted("/opt/llmorch", "--project demo", False, False, "/opt/py 3/bin/python3")[:1]
        self.assertTrue(hook.command.startswith('"/opt/py 3/bin/python3" -I "/opt/llmorch/plugin/hooks/'), hook.command)

    def test_apply_refuses_a_hook_interpreter_that_is_not_on_path_and_writes_nothing(self):
        with mock.patch.object(settings_hooks, "interpreter", return_value="python3"), \
                mock.patch.object(install.shutil, "which", return_value=None):
            with self.assertRaisesRegex(install.InstallError, "name python3, which is not on PATH"):
                self.hooks(apply=True)
        self.assertFalse((self.repo / install.SETTINGS).exists())

    def test_an_absolute_checkout_path_is_not_joined_to_the_project_dir(self):
        for llmorch in ("/opt/llmorch", "E:/code/llmorch"):
            hooks = settings_hooks.wanted(llmorch, "--project demo", True, True)
            self.assertTrue(all(h.command.startswith(f'python -I "{llmorch}/plugin/hooks/') for h in hooks), llmorch)
        self.assertTrue(settings_hooks.wanted("../llmorch", "--project demo", False, False)[0].command.startswith(
            'python -I "$(git -C "$CLAUDE_PROJECT_DIR" rev-parse --path-format=absolute --git-common-dir)/../../llmorch/'
            'plugin/hooks/start_gate.py"'))

    def test_the_command_line_prints_the_plan_and_exits_by_the_install_codes(self):
        def run(*argv):
            out, err = io.StringIO(), io.StringIO()
            with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
                return cli.main(list(argv)), out.getvalue(), err.getvalue()
        code, out, _ = run("hooks", str(self.repo), "--projects-file", str(self.projects))
        self.assertEqual((code, json.loads(out)["result"]), (0, "dry run"))
        code, out, _ = run("hooks", str(self.repo), "--projects-file", str(self.projects), "--apply")
        self.assertEqual((code, json.loads(out)["result"]), (0, "written"))
        self.configure(None)
        self.assertEqual(run("hooks", str(self.repo), "--projects-file", str(self.projects))[0], 1)
        self.assertEqual(run("hooks", str(self.tmp), "--projects-file", str(self.projects))[0], 2)

    def old(self, name="deny_commands.py"):
        return {"type": "command", "command": f'python -I "$CLAUDE_PROJECT_DIR/scripts/old_hooks/{name}"'}

    def write(self, name, data):
        path = self.repo / ".claude" / name
        path.parent.mkdir(exist_ok=True)
        path.write_text(json.dumps(data), encoding="utf-8")
        return path

    def test_replace_removes_the_old_entries_from_both_settings_files_and_only_those(self):
        keep = {"type": "command", "command": 'python -I "$CLAUDE_PROJECT_DIR/scripts/coord_check.py" --hook'}
        self.write("settings.json", {"hooks": {
            "PostToolUse": [{"matcher": "Edit|Write", "hooks": [keep, self.old("state_check.py")]}],
            "PreToolUse": [{"matcher": "Bash", "hooks": [self.old()]}]}})
        local = self.write("settings.local.json", {"hooks": {"SessionStart": [{"hooks": [self.old("ci_inbox.py")]}]},
                                                   "model": "x"})
        dry = self.hooks(replace=["old_hooks/"])
        self.assertEqual(sorted(h["file"] for h in dry["hooks"] if h["state"] == "replaced"),
                         ["settings.json", "settings.json", "settings.local.json"])
        self.assertIn("$CLAUDE_PROJECT_DIR/scripts/old_hooks/", self.settings.read_text(encoding="utf-8"))
        out = self.hooks(replace=["old_hooks/"], apply=True)
        self.assertEqual((out["result"], out["local_result"]), ("written", "written"))
        text = self.settings.read_text(encoding="utf-8") + local.read_text(encoding="utf-8")
        self.assertNotIn("old_hooks/", text)
        self.assertIn("coord_check.py", text)
        self.assertEqual(json.loads(local.read_text(encoding="utf-8")), {"model": "x"})
        self.assertEqual(self.hooks(replace=["old_hooks/"], apply=True)["next"], "nothing to change")

    def test_the_projects_replaces_list_works_like_the_flag_and_never_removes_the_plugins_own_hooks(self):
        self.configure({"lane_prefix": "lane", "coordinator": "lane1", "state_dir": "state", "deny_file": "deny.json",
                        "replaces": ["plugin/hooks/", "old_hooks/"]})
        self.write("settings.json", {"hooks": {"PreToolUse": [{"matcher": "Bash", "hooks": [self.old()]}]}})
        self.hooks(apply=True)
        before = self.settings.read_bytes()
        again = self.hooks(apply=True)
        self.assertEqual((again["result"], self.settings.read_bytes()), ("unchanged", before))
        self.assertEqual({h["state"] for h in again["hooks"]}, {"unchanged"})
        self.assertNotIn("old_hooks/", self.settings.read_text(encoding="utf-8"))
        self.assertIn("plugin/hooks/start_gate.py", self.settings.read_text(encoding="utf-8"))

    def test_uninstall_ignores_replace_and_a_bad_expression_is_refused(self):
        self.write("settings.json", {"hooks": {"PreToolUse": [{"matcher": "Bash", "hooks": [self.old()]}]}})
        self.hooks(apply=True)
        self.hooks(apply=True, uninstall=True, replace=["old_hooks/"])
        self.assertIn("old_hooks/deny_commands.py", self.settings.read_text(encoding="utf-8"))
        with self.assertRaises(install.UsageError) as cm:
            self.hooks(replace=["("])
        self.assertIn("is not a regular expression", str(cm.exception))

    def test_a_lane_worktree_under_the_project_resolves_the_same_hook_script(self):
        bash = shutil.which("bash")
        if not bash:
            self.skipTest("no bash")
        llmorch = self.tmp / "llmorch"
        script = llmorch / "plugin" / "hooks" / "start_gate.py"
        script.parent.mkdir(parents=True)
        script.write_text("import sys\nprint('ran', sys.argv[1:])\n", encoding="utf-8")
        tree = self.repo / ".claude" / "worktrees" / "lane2"
        subprocess.run(["git", "-C", str(self.repo), "worktree", "add", "-q", "-b", "lane2", str(tree)], check=True,
                       capture_output=True)
        command = settings_hooks.wanted("../llmorch", "--project demo", False, False)[0].command
        for cwd in (self.repo, tree):
            with self.subTest(cwd=cwd.name):
                done = subprocess.run([bash, "-c", command], capture_output=True, text=True, cwd=cwd,
                                      env={**os.environ, "CLAUDE_PROJECT_DIR": str(cwd)})
                self.assertEqual((done.returncode, done.stdout.strip()), (0, "ran ['--project', 'demo']"), done.stderr)
        self.assertEqual(install.main_root(tree), self.repo.resolve())
        with mock.patch.object(install, "REPO_ROOT", llmorch):
            self.hooks(apply=True)
            install.hooks(str(tree), project="demo", projects_file=self.projects, apply=True)
        mine = json.loads(self.settings.read_text(encoding="utf-8"))
        self.assertEqual(json.loads((tree / ".claude" / "settings.json").read_text(encoding="utf-8")), mine)


if __name__ == "__main__":
    unittest.main()
