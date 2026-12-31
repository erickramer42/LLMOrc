"""agent_tools config-check: each project loaded with a checkout's own loader, naming the key that loader does not know."""

import clean_env  # noqa: F401  # isort: skip
import contextlib
import io
import json
import shutil
import sys
import tempfile
import unittest
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from agent_tools import __main__ as cli  # noqa: E402
from agent_tools import config_check  # noqa: E402


class ConfigCheckTests(unittest.TestCase):

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.tmp = Path(tmp.name)
        self.projects = self.tmp / "projects.json"

    def write(self, **projects):
        self.projects.write_text(json.dumps({"projects": projects}), encoding="utf-8")

    def check(self, *extra):
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = cli.main(["config-check", "--main", str(REPO_ROOT), "--projects-file", str(self.projects), *extra])
        return code, out.getvalue(), err.getvalue()

    def test_a_config_the_loader_reads_passes(self):
        self.write(demo={"root": "."}, other={"root": ".", "github": "o/r"})
        code, out, _ = self.check()
        self.assertEqual(code, 0)
        self.assertIn("2 projects in projects.json load with", out)

    def test_a_nested_key_the_loader_does_not_know_is_named(self):
        self.write(demo={"root": ".", "decisions": {"source": "d.md", "key_only_a_later_code_knows": 1}})
        code, out, _ = self.check()
        self.assertEqual(code, 1)
        self.assertIn("demo: does not load with", out)
        self.assertIn("decisions.key_only_a_later_code_knows", out)
        self.assertIn("key the running code does not know", out)

    def test_a_top_level_key_no_code_reads_is_named_though_the_project_loads(self):
        self.write(demo={"root": ".", "key_no_code_reads": True})
        code, out, _ = self.check()
        self.assertEqual(code, 1)
        self.assertIn("no code in", out)
        self.assertIn("key_no_code_reads", out)
        self.assertNotIn("does not load", out)

    def test_a_bad_value_is_told_from_an_unknown_key_by_the_loaders_message_naming_it(self):
        self.write(demo={"root": ".", "claim_minutes": "soon"})
        code, out, _ = self.check()
        self.assertEqual(code, 1)
        self.assertIn("value the loader rejects: claim_minutes", out)
        self.assertNotIn("does not know", out)

    def test_two_faults_no_single_removal_clears_are_reported_with_the_loaders_message(self):
        self.write(demo={"root": ".", "claim_minutes": "soon", "decisions": {"source": "d.md", "bogus": 1}})
        code, out, _ = self.check()
        self.assertEqual(code, 1)
        self.assertIn("no single key clears it", out)

    def test_only_the_named_projects_are_loaded(self):
        self.write(good={"root": "."}, bad={"root": ".", "claim_minutes": "soon"})
        self.assertEqual(self.check("good")[0], 0)
        self.assertEqual(self.check("bad")[0], 1)
        self.assertEqual(self.check("missing")[0], 1)

    def test_a_config_the_loader_takes_but_the_hooks_cannot_use_is_a_finding_naming_the_key(self):
        coord = {"lane_prefix": "lane", "coordinator": "lane1", "state_dir": "state", "deny_file": "deny.json"}
        (self.tmp / "deny.json").write_text(json.dumps({"rules": []}), encoding="utf-8")
        (self.tmp / "bad-deny.json").write_text("{", encoding="utf-8")
        demo = {"root": ".", "coordination": coord}
        cases = [
            ("a top-level key other than projects", {"Projects": {"demo": demo}}, "top-level key 'Projects'"),
            ("no projects", {}, "no projects key"),
            ("projects as a list", {"projects": []}, "projects = []"),
            ("no project", {"projects": {}}, "projects is empty"),
            ("a file that is a list", [], "takes an object"),
            ("deny_file at the entry's top level", {"projects": {"demo": {"root": ".", "deny_file": "deny.json",
                                                                          "coordination": {**coord, "deny_file": None}}}},
             "deny_file = \"deny.json\" is a coordination key at the entry's top level"),
            ("a deny file that does not exist", {"projects": {"demo": {**demo, "coordination": {**coord, "deny_file": "no.json"}}}},
             "coordination.deny_file 'no.json' does not load"),
            ("a deny file that does not parse", {"projects": {"demo": {**demo, "coordination": {**coord, "deny_file": "bad-deny.json"}}}},
             "coordination.deny_file 'bad-deny.json' does not load"),
            ("a top-level key with a dot", {"projects": {"demo": {**demo, "a.b": 1, "coordination": {**coord, "later": 1}}}},
             "coordination.later"),
            ("root as a number", {"projects": {"demo": {**demo, "root": 7}}}, "root = 7"),
            ("a value of the wrong type", {"projects": {"demo": {**demo, "always": 7}}}, "value the loader rejects: always = 7"),
        ]
        for label, body, fragment in cases:
            with self.subTest(label):
                self.projects.write_text(json.dumps(body), encoding="utf-8")
                code, out, err = self.check()
                self.assertEqual(code, 1, out + err)
                self.assertIn(fragment, out)

    def test_a_coordination_block_gone_since_the_last_config_that_loaded_is_a_finding(self):
        self.write(demo={"root": "."})
        self.assertEqual(self.check()[0], 0)
        (self.tmp / "projects.json.last-good.demo").write_text(json.dumps({"project": "demo", "deny_file": None}),
                                                               encoding="utf-8")
        code, out, _ = self.check()
        self.assertEqual(code, 1)
        self.assertIn("no coordination block, though the last config that loaded had one", out)

    def install(self, project="demo"):
        command = (f'python -I "X:/llmorch/plugin/hooks/deny_commands.py" --project {project} '
                   f'--projects-file "{self.projects.as_posix()}"')
        (self.tmp / ".claude").mkdir(exist_ok=True)
        (self.tmp / ".claude" / "settings.json").write_text(json.dumps(
            {"hooks": {"PreToolUse": [{"matcher": "Bash", "hooks": [{"type": "command", "command": command}]}]}}), encoding="utf-8")

    def test_a_coordination_block_gone_while_the_hooks_are_installed_is_a_finding_with_no_record(self):
        coord = {"lane_prefix": "lane", "coordinator": "lane1", "state_dir": "state"}
        self.install()
        cases = [("removed", {"demo": {"root": "."}}, "no coordination block, though the hooks in"),
                 ("null", {"demo": {"root": ".", "coordination": None}}, "no coordination block, though the hooks in"),
                 ("misspelled", {"demo": {"root": ".", "Coordination": coord}}, "no coordination block, though the hooks in"),
                 ("misspelled as a quoted word", {"demo": {"root": ".", "coord": coord}}, "reads: coord:"),
                 ("renamed", {"demo2": {"root": ".", "coordination": coord}}, "run as project 'demo', which projects.json does not name"),
                 ("no deny file", {"demo": {"root": ".", "coordination": coord}}, "coordination names no deny_file, though the deny hook in")]
        for label, projects, fragment in cases:
            with self.subTest(label):
                self.write(**projects)
                code, out, err = self.check()
                self.assertEqual(code, 1, out + err)
                self.assertIn(fragment, out)
        (self.tmp / "deny.json").write_text(json.dumps({"rules": []}), encoding="utf-8")
        self.write(demo={"root": ".", "coordination": {**coord, "deny_file": "deny.json"}})
        self.assertEqual(self.check()[0], 0)

    def test_a_settings_file_whose_hooks_cannot_be_read_is_named_not_projects_json(self):
        self.write(demo={"root": "."})
        (self.tmp / ".claude").mkdir()
        (self.tmp / ".claude" / "settings.json").write_text(json.dumps({"hooks": {"PreToolUse": [{"hooks": 7}]}}), encoding="utf-8")
        code, out, _ = self.check()
        self.assertEqual(code, 1)
        self.assertIn("settings.json: its hooks cannot be read", out)
        self.assertNotIn("does not load", out)

    def test_a_dispatch_deny_file_the_jobs_cannot_use_is_a_finding(self):
        rule = {"id": "z", "tools": ["shell"], "match": "x", "message": "m"}
        (self.tmp / "clash.json").write_text(json.dumps({"rules": [{**rule, "id": "job-own-branch"}]}), encoding="utf-8")
        (self.tmp / "sleep.json").write_text(json.dumps({"rules": [{**rule, "id": "job-no-long-sleep"}]}), encoding="utf-8")
        (self.tmp / "regex.json").write_text(json.dumps({"rules": [{**rule, "match": "("}]}), encoding="utf-8")
        (self.tmp / "good.json").write_text(json.dumps({"rules": [rule]}), encoding="utf-8")
        cases = [("missing", "none.json", "does not load"), ("not a deny file", "projects.json", "does not load"),
                 ("a built-in id", "clash.json", "repeats the built-in job rule id 'job-own-branch'"),
                 ("the sleep rule id", "sleep.json", "repeats the built-in job rule id 'job-no-long-sleep'"),
                 ("a bad regex", "regex.json", "does not load"), ("good", "good.json", None)]
        for label, named, fragment in cases:
            with self.subTest(label):
                self.write(demo={"root": ".", "github": "o/r", "dispatch": {"client": "agent", "settings_flag": "--settings",
                                                                             "worktree_root": "wt", "deny_file": named}})
                code, out, err = self.check()
                self.assertEqual(code, 0 if fragment is None else 1, out + err)
                if fragment:
                    self.assertIn(f"dispatch.deny_file {named!r} {fragment}", out)

    def test_a_notify_batch_setting_the_notifier_ignores_is_a_finding(self):
        cases = [("good", {"batch_min": 30, "batch_now": ["merged", "round-done"]}, None),
                 ("none set", {}, None),
                 ("zero minutes", {"batch_min": 0}, "notify.batch_min = 0 is ignored"),
                 ("text minutes", {"batch_min": "30"}, "notify.batch_min = \"30\" is ignored"),
                 ("bool minutes", {"batch_min": True}, "notify.batch_min = true is ignored"),
                 ("unknown kind", {"batch_now": ["merged", "bogus"]}, "notify.batch_now names 'bogus'"),
                 ("not a list", {"batch_now": "merged"}, "notify.batch_now = \"merged\" is ignored: it takes a list of strings"),
                 ("not strings", {"batch_now": ["merged", 5]}, "it takes a list of strings")]
        for label, notify, fragment in cases:
            with self.subTest(label):
                self.write(demo={"root": ".", "notify": {"inbox_file": "in.json", **notify}})
                code, out, err = self.check()
                self.assertEqual(code, 0 if fragment is None else 1, out + err)
                if fragment:
                    self.assertIn(fragment, out)

    def test_built_in_rule_ids_that_cannot_be_read_are_a_finding_not_an_empty_set(self):
        main = self.tmp / "main"
        shutil.copytree(REPO_ROOT / "tasks", main / "tasks", ignore=shutil.ignore_patterns("__pycache__"))
        (main / "tasks" / "dispatch_deny.py").unlink()
        (self.tmp / "good.json").write_text(json.dumps({"rules": []}), encoding="utf-8")
        self.write(demo={"root": ".", "github": "o/r", "dispatch": {"client": "agent", "settings_flag": "--settings",
                                                                     "worktree_root": "wt", "deny_file": "good.json"}})
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = cli.main(["config-check", "--main", str(main), "--projects-file", str(self.projects)])
        self.assertEqual(code, 1, out.getvalue() + err.getvalue())
        self.assertIn("the built-in job rule ids cannot be read", out.getvalue())
        self.assertIn("dispatch.deny_file 'good.json' is not checked for a repeated id", out.getvalue())

    def test_a_projects_file_that_does_not_parse_cannot_be_checked(self):
        self.projects.write_text("{", encoding="utf-8")
        code, _, err = self.check()
        self.assertEqual(code, 2)
        self.assertIn("cannot check the config", err)
        self.assertEqual(cli.main(["config-check", "--main", str(REPO_ROOT), "--projects-file", str(self.tmp / "none.json")]), 2)

    def test_json_gives_each_project_its_result(self):
        self.write(demo={"root": ".", "decisions": {"source": "d.md", "bogus": 1}})
        code, out, _ = self.check("--json")
        found = json.loads(out)["projects"][0]
        self.assertEqual((code, found["project"], found["unknown"]), (1, "demo", ["decisions.bogus"]))

    def test_the_main_checkout_is_found_from_a_worktree_of_it(self):
        self.assertTrue((config_check.checkout() / "tasks" / "projects.py").is_file())


if __name__ == "__main__":
    unittest.main()
