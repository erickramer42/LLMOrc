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

from plugin.hooks import deny_hook, deny_rules, last_good
from tests.coord_support import CoordCase, run_hook

ROOT = Path(__file__).resolve().parent.parent
COORD = {"lane_prefix": "lane", "coordinator": "lane1", "state_dir": "state", "deny_file": "deny.json"}
RULES = [{"id": "a", "tools": ["shell"], "match": "git push --force", "message": "no force push"},
         {"id": "g", "tools": ["edit"], "match": "guard[.]txt|deny[.]json|projects[.]json", "message": "no edit of a guarded file"},
         {"id": "c", "tools": ["shell"], "match": "cat secret", "message": "no cat secret"},
         {"id": "k", "tools": ["shell"], "match": "git commit", "message": "ask first", "ask": True}]
RULE_WITH = '{"rules": [{"id": "a", "tools": ["shell"], "match": "%s", "message": "m"}]}'


class FallbackTests(CoordCase):

    def call(self, tool, **ti):
        return run_hook(deny_rules, self.argv(), {"tool_name": tool, "tool_input": ti})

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
                    code, _, err = run_hook(deny_rules, self.argv(), {"tool_name": tool, "tool_input": ti})
                    self.assertEqual(code, 2, (tool, ti))
                    self.assertIn(message, err)

    def test_a_recorded_file_that_does_not_load_there_or_gone_refuses_all_but_its_fix_and_a_read(self):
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
                found, _, err = run_hook(deny_rules, self.argv(), {"tool_name": tool, "tool_input": ti})
                self.assertEqual(found, code, err)
                self.assertIn("the last config that loaded named" if code else "", err)
        (self.tmp / "deny.json").rename(self.tmp / "deny.bak")
        for tool, ti, code in (("Bash", {"command": "make"}, 2), ("Bash", {"command": "rm -rf build"}, 2),
                               ("Bash", {"command": "git status"}, 0), ("Write", {"file_path": str(self.tmp / "deny.json")}, 0),
                               ("Edit", {"file_path": str(self.projects)}, 0),
                               ("Edit", {"file_path": str(self.tmp / "deny2.json")}, 2)):
            with self.subTest("gone", ti=ti):
                found, _, err = run_hook(deny_rules, self.argv(), {"tool_name": tool, "tool_input": ti})
                self.assertEqual(found, code, err)
                self.assertIn("so restore or fix it" if code else "", err)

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
        for tool, ti, code in (("Bash", {"command": "git push --force origin x"}, 2), ("Bash", {"command": "make"}, 2),
                               ("Bash", {"command": "git status"}, 0), ("Edit", {"file_path": str(self.projects)}, 0),
                               ("Write", {"file_path": str(self.tmp / "deny.json")}, 0),
                               ("Edit", {"file_path": str(self.tmp / "other.py")}, 2)):
            with self.subTest(ti):
                found, _, err = run_hook(deny_rules, self.argv(), {"tool_name": tool, "tool_input": ti})
                self.assertEqual(found, code, err)
                self.assertIn("is gone: put the key back" if code else "", err)
        self.assertEqual(self.record_of().deny_file, (self.tmp / "deny.json").resolve())
        (self.tmp / "deny2.json").write_text(json.dumps({"rules": RULES[2:3]}), encoding="utf-8")
        self.configure({**COORD, "deny_file": "deny2.json"})
        self.assertEqual(self.call("Bash", command="git push --force origin x"), (0, "", ""))
        self.assertEqual(self.record_of().deny_file, (self.tmp / "deny2.json").resolve())

    def record_of(self):
        return last_good.recall(argparse.Namespace(project="demo", projects_file=self.projects))

    def test_a_deny_file_whose_load_raises_any_error_is_a_deny_file_error_so_its_fix_and_reads_go_through(self):
        job = self.tmp / "job.json"
        for label, body, env in (("deep JSON", "[" * 100000, {}), ("huge repeat", RULE_WITH % "a{99999999999999999999}", {}),
                                 ("deep groups", RULE_WITH % ("(" * 3000 + "a" + ")" * 3000), {}),
                                 ("deep job JSON", "[" * 100000, {deny_rules.JOB_ENV: str(job)})):
            self.loaded()
            fixed = job if env else self.tmp / "deny.json"
            fixed.write_text(body, encoding="utf-8")
            with self.subTest(label), mock.patch.dict(os.environ, env):
                for tool, ti, code in (("Bash", {"command": "make"}, 2), ("Bash", {"command": "git push --force origin x"}, 2),
                                       ("Bash", {"command": "cat deny.json"}, 0), ("Edit", {"file_path": str(fixed)}, 0),
                                       ("Edit", {"file_path": str(self.projects)}, 0),
                                       ("Edit", {"file_path": str(self.tmp / "other.py")}, 2)):
                    found, _, err = run_hook(deny_rules, self.argv(), {"tool_name": tool, "tool_input": ti})
                    self.assertEqual(found, code, (ti, err))
                    self.assertIn("cannot read its rules" if code else "", err)
                job.unlink(missing_ok=True)

    def test_a_rule_marked_ask_under_the_fallback_refuses_with_the_note_whatever_breaks_the_config(self):
        for label in ("always", "root", "list"):
            with self.subTest(label):
                self.loaded()
                if label == "list":
                    self.projects.write_text("[]", encoding="utf-8")
                else:
                    body = {"root": 7} if label == "root" else {"root": ".", "always": 7}
                    self.projects.write_text(json.dumps({"projects": {"demo": {**body, "coordination": COORD}}}), encoding="utf-8")
                code, out, err = self.call("Bash", command="git commit -m x")
                self.assertEqual((code, out), (2, ""), err)
                self.assertIn("denied: ask first", err)
                self.assertIn("does not load", err)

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
                    code = deny_rules.main(self.argv())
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
                self.assertEqual(run_hook(deny_rules, argv, make)[0], code)
        old.write_text(json.dumps({"project": "demo", "deny_file": str(self.tmp / "deny.json")}), encoding="utf-8")
        self.record("demo").write_text(json.dumps({"project": "demo", "deny_file": 7}), encoding="utf-8")
        self.assertEqual(run_hook(deny_rules, argv, make)[0], 2)

    def test_writing_the_record_removes_the_one_under_the_older_name_only_for_this_project(self):
        old = self.tmp / "projects.json.last-good.demo"
        for project, kept in (("Demo", True), ("demo", False)):
            with self.subTest(project):
                old.write_text(json.dumps({"project": project, "deny_file": None}), encoding="utf-8")
                last_good.remember(argparse.Namespace(project="demo", projects_file=self.projects), None)
                self.assertEqual(old.exists(), kept)
                self.assertTrue(self.record("demo").is_file())


class ImportTests(unittest.TestCase):

    PLANTS = (("plugin/hooks/deny_rules.py", lambda b: b"<<<<<<< HEAD\n" + b, "SyntaxError"),
              ("plugin/__init__.py", lambda b: b"<<<<<<< HEAD\n" + b, "SyntaxError"),
              ("plugin/hooks/__init__.py", lambda b: b"<<<<<<< HEAD\n" + b, "SyntaxError"),
              ("plugin/hooks/shell_text.py", lambda b: b"<<<<<<< HEAD\n" + b, "SyntaxError"),
              ("plugin/hooks/last_good.py", lambda b: b + b"\n\x00\n", "SyntaxError"),
              ("tasks/router.py", lambda b: b + b"\nBROKEN = undefined_name_here\n", "NameError"),
              ("tasks/projects.py", lambda b: b.replace(b"class ProjectError", b"class ProjectErrorRenamed", 1), "ImportError"),
              ("plugin/hooks/shell_text.py", None, "ImportError"),
              ("tasks/router.py", lambda b: b + b"\nfrom os import nothing_here\n", "ImportError"),
              ("tasks/router.py", lambda b: b + b"\nopen('gone/x.txt')\n", "FileNotFoundError"))

    def hook(self, copy, tool, ti):
        env = {k: v for k, v in os.environ.items() if not k.startswith("LLMORCH_")}
        return subprocess.run([sys.executable, "-I", str(copy / "plugin" / "hooks" / "deny_commands.py"), "--project", "demo"],
                              input=json.dumps({"tool_name": tool, "tool_input": ti}), capture_output=True, text=True,
                              cwd=str(copy), env=env, timeout=120)

    def test_a_module_that_does_not_import_refuses_all_but_an_edit_of_a_hook_module_and_a_plain_read(self):
        with tempfile.TemporaryDirectory() as tmp:
            copy = Path(tmp).resolve()
            for part in ("tasks", "plugin"):
                shutil.copytree(ROOT / part, copy / part, ignore=shutil.ignore_patterns("__pycache__"))
            for rel, change, kind in self.PLANTS:
                broken = copy / rel
                keep = broken.read_bytes()
                broken.write_bytes(change(keep)) if change else broken.unlink()
                cases = [("Bash", {"command": "make"}, 2), ("Bash", {"command": "rm -rf x"}, 2),
                         ("Bash", {"command": "cat a\nrm -rf x"}, 2),
                         ("Bash", {"command": "git diff --output=x"}, 2), ("Bash", {"command": "git diff -ox"}, 2),
                         ("Bash", {"command": "git status; rm -rf x"}, 2), ("Edit", {"file_path": str(copy / "projects.json")}, 2),
                         ("Edit", {"file_path": str(copy / "tasks" / "other.py")}, 2), ("Bash", {"command": "git status"}, 0),
                         ("Bash", {"command": "git merge --abort"}, 0), ("Write", {"file_path": str(broken)}, 0),
                         ("Edit", {"file_path": str(copy / "plugin" / "hooks" / "common.py")}, 0),
                         ("Write", {"file_path": os.__file__}, 2), ("Write", {"file_path": str(copy / "gone" / "x.txt")}, 2)]
                for tool, ti, code in cases:
                    with self.subTest(rel, kind=kind, ti=ti):
                        done = self.hook(copy, tool, ti)
                        self.assertEqual(done.returncode, code, done.stderr)
                        if code:
                            self.assertIn(f"cannot import its code ({kind}", done.stderr)
                            self.assertIn(f"edit {broken}", done.stderr)
                            self.assertIn("git merge --abort in a terminal outside the agent", done.stderr)
                broken.write_bytes(keep)
                for cache in copy.rglob("__pycache__"):
                    shutil.rmtree(cache, ignore_errors=True)

    def test_a_break_in_the_hook_itself_refuses_all_but_its_edit_and_a_merge_abort_naming_the_file(self):
        with tempfile.TemporaryDirectory() as tmp:
            copy = Path(tmp).resolve()
            for part in ("tasks", "plugin"):
                shutil.copytree(ROOT / part, copy / part, ignore=shutil.ignore_patterns("__pycache__"))
            broken = copy / "plugin" / "hooks" / "deny_hook.py"
            keep = broken.read_bytes()
            for label, change, kind in (("conflict marker", lambda b: b"<<<<<<< HEAD\n" + b, "SyntaxError"),
                                        ("NUL byte", lambda b: b + b"\n\x00\n", "SyntaxError"),
                                        ("name error", lambda b: b + b"\nBROKEN = undefined_name_here\n", "NameError"),
                                        ("gone", None, "FileNotFoundError")):
                broken.write_bytes(change(keep)) if change else broken.unlink()
                for tool, ti, code in (("Bash", {"command": "make"}, 2), ("Bash", {"command": "git status"}, 2),
                                       ("Bash", {"command": "git merge --abort; rm -rf x"}, 2),
                                       ("Edit", {"file_path": str(copy / "plugin" / "hooks" / "deny_rules.py")}, 2),
                                       ("Edit", {"file_path": str(copy / "plugin" / "hooks" / "deny_commands.py")}, 2),
                                       ("Bash", {"command": "git merge --abort"}, 0), ("Edit", {"file_path": str(broken)}, 0),
                                       ("Write", {"file_path": str(broken)}, 0)):
                    with self.subTest(label, ti=ti):
                        done = self.hook(copy, tool, ti)
                        self.assertEqual(done.returncode, code, done.stderr)
                        if code:
                            self.assertEqual(len(done.stderr.strip().splitlines()), 1, done.stderr)
                            self.assertIn(f"deny hook's own code in {broken} does not compile or import ({kind}", done.stderr)
                            self.assertIn(f"fix {broken}", done.stderr)
                broken.write_bytes(keep)
                for cache in copy.rglob("__pycache__"):
                    shutil.rmtree(cache, ignore_errors=True)
            self.assertEqual(self.hook(copy, "Bash", {"command": "git status"}).returncode, 0)

    def test_the_entry_forwards_the_hook_names_an_older_caller_reads_from_it(self):
        from plugin.hooks import deny_commands
        self.assertIs(deny_commands.plain_read, deny_hook.plain_read)
        self.assertIs(deny_commands.DenyFileError, deny_rules.DenyFileError)

    def test_a_name_a_package_lacks_names_its_module_without_name_from_as_before_python_3_12(self):
        hooks = ROOT / "plugin" / "hooks"
        error = ImportError(f"cannot import name 'shell_text' from 'plugin.hooks' ({hooks / '__init__.py'})",
                            name="plugin.hooks", path=str(hooks / "__init__.py"))
        self.assertIsNone(getattr(error, "name_from", None))
        self.assertEqual(deny_hook._named_file(error), (hooks / "shell_text.py").resolve())

    def test_an_older_caller_still_loads_rules_through_deny_commands(self):
        probe = ("import sys; sys.path.insert(0, '.'); from plugin.hooks.deny_commands import DenyFileError, load_rules; "
                 "print(len(load_rules(__import__('pathlib').Path('plugin/hooks/deny.example.json'))) > 0, "
                 "DenyFileError.__name__)")
        done = subprocess.run([sys.executable, "-I", "-c", probe], capture_output=True, text=True, cwd=str(ROOT), timeout=120)
        self.assertEqual((done.returncode, done.stdout.split()), (0, ["True", "DenyFileError"]), done.stderr)

    def test_the_hook_modules_are_the_repository_modules_the_hook_imports(self):
        probe = ("import sys; from pathlib import Path; root = Path.cwd().resolve(); sys.argv = ['x']; "
                 "sys.path.insert(0, str(root)); import plugin.hooks.deny_rules; "
                 "print('\\n'.join(sorted(Path(m.__file__).resolve().relative_to(root).as_posix() for m in list(sys.modules.values()) "
                 "if getattr(m, '__file__', None) and Path(m.__file__).resolve().is_relative_to(root))))")
        done = subprocess.run([sys.executable, "-I", "-c", probe], capture_output=True, text=True, cwd=str(ROOT), timeout=120)
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertEqual(sorted(deny_hook.HOOK_MODULES), done.stdout.split(),
                         "set deny_hook.HOOK_MODULES to the modules the hook imports, so an edit of each passes an import error")


if __name__ == "__main__":
    unittest.main()
