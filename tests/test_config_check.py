"""agent_tools config-check: each project loaded with a checkout's own loader, naming the key that loader does not know."""

import clean_env  # noqa: F401  # isort: skip
import contextlib
import io
import json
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
