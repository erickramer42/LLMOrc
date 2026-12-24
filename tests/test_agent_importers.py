"""The test files a changed Python module selects by import form or patch target string."""

import clean_env  # noqa: F401  # isort: skip
import sys
import tempfile
import unittest
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from agent_tools import importers  # noqa: E402

FORMS = [
    ("import pkg.mod", "pkg/mod.py", True),
    ("import pkg.mod as m", "pkg/mod.py", True),
    ("from pkg import mod", "pkg/mod.py", True),
    ("from pkg import mod as cli", "pkg/mod.py", True),
    ("from pkg import (\n    other,\n    mod as m,\n)", "pkg/mod.py", True),
    ("from pkg.mod import thing", "pkg/mod.py", True),
    ("from pkg import __main__ as cli", "pkg/__main__.py", True),
    ("import pkg", "pkg/__init__.py", True),
    ("x = mock.patch('pkg.mod.thing')", "pkg/mod.py", True),
    ("x = mock.patch.object(cli, 'thing')\nfrom pkg import mod", "pkg/mod.py", True),
    ("from pkg import other", "pkg/mod.py", False),
    ("from pkg import modest", "pkg/mod.py", False),
    ("x = 'pkg.modest.thing'", "pkg/mod.py", False),
    ("from . import mod", "pkg/mod.py", False),
]


class ImportersTest(unittest.TestCase):
    def test_import_and_patch_forms(self):
        for source, changed, selected in FORMS:
            with self.subTest(source=source, changed=changed), tempfile.TemporaryDirectory() as tree:
                (Path(tree) / "tests").mkdir()
                (Path(tree) / "tests" / "test_a.py").write_text(source + "\n", encoding="utf-8")
                got = importers.importing(tree, [changed], ["tests"])
                self.assertEqual(got, ["tests/test_a.py"] if selected else [])

    def test_the_lanes_commit_selects_the_tests_it_missed(self):
        changed = ["agent_tools/__main__.py", "agent_tools/cli_lanes.py", "agent_tools/cli_prose.py"]
        got = importers.importing(str(REPO_ROOT), changed, ["tests"])
        self.assertIn("tests/test_agent_push_notice.py", got)
        self.assertIn("tests/test_agent_start.py", got)

    def test_past_the_cap_only_files_that_use_the_module_stay(self):
        cases = [
            ("from pkg import mod as m\nm.thing()", True),
            ("import pkg.mod\npkg.mod.thing()", True),
            ("from pkg import mod\nx = mock.patch('pkg.mod.thing')", True),
            ("from pkg.mod import thing", False),
            ("from pkg.mod import thing\nthing()", True),
            ("from pkg.mod import thing as t\nt()", True),
            ("from pkg.mod import thing\nthing = 1", False),
            ("from pkg import mod", False),
        ]
        for source, kept in cases:
            with self.subTest(source=source), tempfile.TemporaryDirectory() as tree:
                (Path(tree) / "tests").mkdir()
                (Path(tree) / "tests" / "test_a.py").write_text(source + "\n", encoding="utf-8")
                got = importers.importing_capped(tree, ["pkg/mod.py"], ["tests"], cap=0)
                self.assertEqual(got, (["tests/test_a.py"], 0) if kept else ([], 1))
                self.assertEqual(importers.importing_capped(tree, ["pkg/mod.py"], ["tests"], cap=1), (["tests/test_a.py"], 0))

    def test_the_lanes_commit_survives_the_cap(self):
        changed = ["agent_tools/__main__.py", "agent_tools/cli_lanes.py", "agent_tools/cli_prose.py"]
        got, _ = importers.importing_capped(str(REPO_ROOT), changed, ["tests"], cap=1)
        self.assertIn("tests/test_agent_push_notice.py", got)
        self.assertIn("tests/test_agent_start.py", got)

    def test_a_non_python_change_selects_nothing(self):
        self.assertEqual(importers.importing(str(REPO_ROOT), ["README.md"], ["tests"]), [])


if __name__ == "__main__":
    unittest.main()
