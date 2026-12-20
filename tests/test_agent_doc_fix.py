"""agent_tools weekly-cleanup --kind docs on a temp git project: each fix kind, the finding it must clear, and what stays report-only."""

import clean_env  # noqa: F401  # isort: skip
import json
import sys
import unittest
from datetime import date
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))
sys.path.insert(0, str(REPO_ROOT / "tests"))

from test_agent_weekly_cleanup import OLD_DATE, Project, commit, git  # noqa: E402

CLI = "import argparse\np = argparse.ArgumentParser()\np.add_argument('--verbose')\n"
DOC = "\n".join(["# Doc", "Run `scripts/old.py` first.", "See [the tool](scripts/old.py#top) too.", "Use `python scripts/tool.py --verbos`.",
                 "There are 7 modules here.", "Mention `scripts/missing.py` which never existed.", ""])


class DocFix(Project):
    entry = {"root": "proj", "worktrees": ".wt", "weekly_cleanup": {"trunk": "main"},
             "doc_check": {"docs": ["*.md"], "counts": [{"label": "modules", "count": "files", "paths": ["src/*.py"]}]}}

    def setUp(self):
        super().setUp()
        commit(self.root, {"scripts/old.py": "x = 1\n", "scripts/tool.py": CLI, "src/a.py": "a = 1\n", "src/b.py": "b = 1\n"},
               "feat(x): old files", OLD_DATE)
        git(self.root, "mv", "scripts/old.py", "scripts/new.py")
        commit(self.root, {"README.md": DOC}, "docs(x): refer to files")

    def docs(self, *argv):
        code, out, err = self.run_cli("--kind", "docs", *argv)
        return code, out, err

    def test_a_dry_run_counts_what_has_one_answer_and_changes_nothing(self):
        code, out, _ = self.docs()
        self.assertEqual(code, 0)
        self.assertIn("docs: 4 fixable, 1 report-only", out)
        self.assertEqual(git(self.root, "branch", "--list", "cleanup/*"), "")

    def test_apply_fixes_the_moved_path_link_flag_and_count_and_leaves_the_prose_finding(self):
        code, out, _ = self.docs("--apply")
        self.assertEqual(code, 0)
        branch = f"cleanup/weekly/docs-{date.today().isoformat()}"
        text = git(self.root, "show", f"{branch}:README.md")
        self.assertIn("Run `scripts/new.py` first.", text)
        self.assertIn("(scripts/new.py#top)", text)
        self.assertIn("--verbose`", text)
        self.assertIn("There are 3 modules here.", text)
        self.assertIn("`scripts/missing.py`", text)
        self.assertIn("### Doc check (1)", out)

    def test_the_json_names_the_branch_and_the_one_changed_file(self):
        payload = json.loads(self.docs("--apply", "--json")[1])
        self.assertEqual((payload["kind"], list(payload["fixed"])), ("docs", ["README.md"]))

    def test_a_file_the_exclude_list_names_is_left_alone(self):
        self.configure({**self.entry, "weekly_cleanup": {"trunk": "main", "exclude": ["README.md"]}})
        code, out, _ = self.docs("--apply")
        self.assertEqual((code, git(self.root, "branch", "--list", "cleanup/*")), (0, ""))
        self.assertIn("matches README.md", out)

    def test_a_file_is_restored_when_a_docs_gate_fails_with_its_fix(self):
        gate = "import pathlib, sys" + chr(10) + "sys.exit('new.py' in pathlib.Path('README.md').read_text())" + chr(10)
        commit(self.root, {"scripts/docs_lint.py": gate}, "chore(x): gate")
        code, out, _ = self.docs("--apply")
        self.assertEqual((code, git(self.root, "branch", "--list", "cleanup/*")), (0, ""))
        self.assertIn("docs: 0 fixable, 5 report-only", out)


if __name__ == "__main__":
    unittest.main()
