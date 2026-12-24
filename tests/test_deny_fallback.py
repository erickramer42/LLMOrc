"""The deny hook's fallback when projects.json breaks: each deny file that loads applies in full, and nothing it cannot read lets a call through."""

import clean_env  # noqa: F401  # isort: skip
import argparse
import contextlib
import io
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from plugin.hooks import deny_commands, last_good
from tests.coord_support import CoordCase, run_hook

ROOT = Path(__file__).resolve().parent.parent
COORD = {"lane_prefix": "lane", "coordinator": "lane1", "state_dir": "state", "deny_file": "deny.json"}
RULES = [{"id": "a", "tools": ["shell"], "match": "git push --force", "message": "no force push"},
         {"id": "g", "tools": ["edit"], "match": "guard[.]txt|deny[.]json|projects[.]json", "message": "no edit of a guarded file"},
         {"id": "c", "tools": ["shell"], "match": "cat secret", "message": "no cat secret"},
         {"id": "k", "tools": ["shell"], "match": "git commit", "message": "ask first", "ask": True}]


class FallbackTests(CoordCase):

    def call(self, tool, **ti):
        return run_hook(deny_commands, self.argv(), {"tool_name": tool, "tool_input": ti})

    def loaded(self, rules=RULES):
        (self.tmp / "deny.json").write_text(json.dumps({"rules": rules}), encoding="utf-8")
        self.configure(COORD)
        self.assertEqual(self.call("Bash", command="make")[0], 0)

    def record(self, project="demo"):
        return last_good.path_for(argparse.Namespace(project=project, projects_file=self.projects))

    def test_a_broken_config_naming_a_file_that_is_not_a_deny_file_keeps_the_recorded_rules_in_full(self):
        (self.tmp / "guard.txt").write_text("guarded", encoding="utf-8")
        for named in ("guard.txt", "state", "projects.json", "record"):
            with self.subTest(named):
                self.loaded()
                target = self.record().name if named == "record" else named
                self.configure({**COORD, "deny_file": target, "later_key": 1})
                code, out, _ = self.call("Bash", command="make")
                self.assertEqual(code, 0)
                self.assertIn("adds no rule", json.loads(out)["hookSpecificOutput"]["additionalContext"])
                for tool, ti, message in (("Bash", {"command": "git push --force origin x"}, "no force push"),
                                          ("Bash", {"command": "cat secret"}, "no cat secret"),
                                          ("Edit", {"file_path": str(self.tmp / "guard.txt")}, "guarded file"),
                                          ("Edit", {"file_path": str(self.tmp / "deny.json")}, "guarded file"),
                                          ("Edit", {"file_path": str(self.projects)}, "guarded file")):
                    code, _, err = run_hook(deny_commands, self.argv(), {"tool_name": tool, "tool_input": ti})
                    self.assertEqual(code, 2, (tool, ti))
                    self.assertIn(message, err)

    def test_a_recorded_file_there_that_does_not_load_refuses_all_but_its_fix_and_a_gone_one_adds_no_rule(self):
        self.loaded()
        (self.tmp / "deny2.json").write_text(json.dumps({"rules": RULES[:1]}), encoding="utf-8")
        self.configure({**COORD, "deny_file": "deny2.json", "later_key": 1})
        (self.tmp / "deny.json").write_text("{", encoding="utf-8")
        for tool, ti, code in (("Bash", {"command": "make"}, 2), ("Bash", {"command": "rm -rf build"}, 2),
                               ("Bash", {"command": "git push --force origin x"}, 2), ("Bash", {"command": "git status"}, 0),
                               ("Edit", {"file_path": str(self.tmp / "guard.txt")}, 2),
                               ("Edit", {"file_path": str(self.tmp / "deny2.json")}, 2),
                               ("Edit", {"file_path": str(self.tmp / "deny.json")}, 0), ("Edit", {"file_path": str(self.projects)}, 0)):
            with self.subTest(ti):
                found, _, err = run_hook(deny_commands, self.argv(), {"tool_name": tool, "tool_input": ti})
                self.assertEqual(found, code, err)
                self.assertIn("the last config that loaded named" if code else "", err)
        (self.tmp / "deny.json").unlink()
        self.assertEqual(self.call("Bash", command="make")[0], 0)
        self.assertEqual(self.call("Bash", command="git push --force origin x")[0], 2)

    def test_a_deny_file_key_deleted_from_a_config_that_loads_keeps_the_recorded_rules_until_the_file_is_gone(self):
        self.loaded()
        self.configure({k: v for k, v in COORD.items() if k != "deny_file"})
        code, _, err = self.call("Bash", command="git push --force origin x")
        self.assertEqual(code, 2)
        self.assertIn("names no coordination.deny_file", err)
        self.assertIn("names no coordination.deny_file", json.loads(self.call("Bash", command="make")[1])["hookSpecificOutput"]["additionalContext"])
        (self.tmp / "deny.json").write_text("{", encoding="utf-8")
        self.assertEqual(self.call("Bash", command="make")[0], 2)
        self.assertEqual(self.call("Edit", file_path=str(self.tmp / "deny.json"))[0], 0)
        (self.tmp / "deny.json").unlink()
        self.assertEqual(self.call("Bash", command="git push --force origin x"), (0, "", ""))
        self.assertIsNone(last_good.recall(argparse.Namespace(project="demo", projects_file=self.projects)).deny_file)

    def test_an_ask_under_the_fallback_is_answered_with_the_note_whatever_breaks_the_config(self):
        for label in ("always", "root", "list"):
            with self.subTest(label):
                self.loaded()
                if label == "list":
                    self.projects.write_text("[]", encoding="utf-8")
                else:
                    body = {"root": 7} if label == "root" else {"root": ".", "always": 7}
                    self.projects.write_text(json.dumps({"projects": {"demo": {**body, "coordination": COORD}}}), encoding="utf-8")
                code, out, err = self.call("Bash", command="git commit -m x")
                self.assertEqual(code, 0, err)
                reason = json.loads(out)["hookSpecificOutput"]["permissionDecisionReason"]
                self.assertIn("ask first", reason)
                self.assertIn("does not load", reason)

    def test_a_rule_whose_tools_hold_a_list_or_an_object_is_a_deny_file_error_so_its_fix_goes_through(self):
        for tools in ([["shell"]], [{}]):
            with self.subTest(tools):
                (self.tmp / "deny.json").write_text(json.dumps({"rules": [{"id": "a", "tools": tools, "match": "x", "message": "m"}]}),
                                                    encoding="utf-8")
                self.configure(COORD)
                code, _, err = self.call("Bash", command="make")
                self.assertEqual(code, 2)
                self.assertIn("tools takes a list", err)
                self.assertEqual(self.call("Bash", command="cat deny.json")[0], 0)
                self.assertEqual(self.call("Edit", file_path=str(self.tmp / "deny.json"))[0], 0)

    def test_a_call_on_stdin_that_is_not_a_json_object_is_refused_with_the_reason(self):
        self.loaded()
        for raw in ("", "not json", "[]", '{"tool_name": "Bash", "tool_input": {"x": ' + "[" * 100000 + "]" * 100000 + "}}"):
            with self.subTest(raw):
                err = io.StringIO()
                with mock.patch("sys.stdin", io.StringIO(raw)), contextlib.redirect_stderr(err):
                    code = deny_commands.main(self.argv())
                self.assertEqual(code, 2)
                self.assertIn("cannot read the call on stdin", err.getvalue())


class RecordNameTests(CoordCase):

    def record(self, project):
        return last_good.path_for(argparse.Namespace(project=project, projects_file=self.projects))

    def test_names_a_folding_disk_or_a_variable_width_escape_would_merge_give_two_records(self):
        for a, b in (("a 10", "a\u2010"), ("a", "a."), ("Demo", "demo"), ("a", "a ")):
            with self.subTest((a, b)):
                folded = {self.record(n).name.lower().rstrip(". ") for n in (a, b)}
                self.assertEqual(len(folded), 2)

    def test_a_record_under_the_older_name_is_read_only_for_its_own_project_and_only_while_the_new_one_is_missing(self):
        (self.tmp / "deny.json").write_text(json.dumps({"rules": RULES[:1]}), encoding="utf-8")
        old = self.tmp / "projects.json.last-good.demo"
        self.projects.write_text("{", encoding="utf-8")
        argv = ["--project", "demo", "--projects-file", str(self.projects)]
        make = {"tool_name": "Bash", "tool_input": {"command": "make"}}
        for project, code in (("demo", 0), ("Demo", 2)):
            with self.subTest(project):
                old.write_text(json.dumps({"project": project, "deny_file": str(self.tmp / "deny.json")}), encoding="utf-8")
                self.assertEqual(run_hook(deny_commands, argv, make)[0], code)
        old.write_text(json.dumps({"project": "demo", "deny_file": str(self.tmp / "deny.json")}), encoding="utf-8")
        self.record("demo").write_text(json.dumps({"project": "demo", "deny_file": 7}), encoding="utf-8")
        self.assertEqual(run_hook(deny_commands, argv, make)[0], 2)

    def test_writing_the_record_removes_the_one_under_the_older_name_only_for_this_project(self):
        old = self.tmp / "projects.json.last-good.demo"
        for project, kept in (("Demo", True), ("demo", False)):
            with self.subTest(project):
                old.write_text(json.dumps({"project": project, "deny_file": None}), encoding="utf-8")
                last_good.remember(argparse.Namespace(project="demo", projects_file=self.projects), None)
                self.assertEqual(old.exists(), kept)
                self.assertTrue(self.record("demo").is_file())


class ImportTests(unittest.TestCase):

    def test_a_module_that_does_not_import_refuses_all_but_an_edit_of_it_and_a_plain_read(self):
        with tempfile.TemporaryDirectory() as tmp:
            copy = Path(tmp)
            for part in ("tasks", "plugin"):
                shutil.copytree(ROOT / part, copy / part, ignore=shutil.ignore_patterns("__pycache__"))
            light = copy / "plugin" / "hooks" / "shell_text.py"
            light.write_text("<<<<<<< HEAD\n" + light.read_text(encoding="utf-8"), encoding="utf-8")
            env = {k: v for k, v in os.environ.items() if not k.startswith("LLMORCH_")}
            cases = [("Bash", {"command": "make"}, 2), ("Bash", {"command": "cat a\nrm -rf x"}, 2),
                     ("Bash", {"command": "git diff --output=x"}, 2), ("Bash", {"command": "git status; rm -rf x"}, 2),
                     ("Edit", {"file_path": str(copy / "tasks" / "projects.py")}, 2),
                     ("Bash", {"command": "git status"}, 0), ("Bash", {"command": "git merge --abort"}, 0),
                     ("Edit", {"file_path": str(light)}, 0)]
            for tool, ti, code in cases:
                with self.subTest(ti):
                    done = subprocess.run([sys.executable, "-I", str(copy / "plugin" / "hooks" / "deny_commands.py"), "--project",
                                           "demo"], input=json.dumps({"tool_name": tool, "tool_input": ti}),
                                          capture_output=True, text=True, cwd=tmp, env=env, timeout=120)
                    self.assertEqual(done.returncode, code, done.stderr)
                    if code:
                        self.assertIn("cannot import its code (SyntaxError", done.stderr)
                        self.assertIn(f"edit {light}", done.stderr)
                        self.assertIn("git merge --abort in a terminal outside the agent", done.stderr)


if __name__ == "__main__":
    unittest.main()
