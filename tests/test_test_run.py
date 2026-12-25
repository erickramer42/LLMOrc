"""The local test runner: which modules a change selects, the run order, the stored times and a failure in the exit status."""

import clean_env  # noqa: F401  # isort: skip
import io
import sys
import tempfile
import unittest
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO_ROOT / "scripts"))

import test_run  # noqa: E402


def _tree(files):
    tmp = tempfile.TemporaryDirectory()
    root = Path(tmp.name)
    for rel, text in files.items():
        path = root / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")
    return tmp, root


class SelectionTests(unittest.TestCase):

    def setUp(self):
        always = {f"{m.replace('.', '/')}.py": "" for m in test_run.ALWAYS}
        self.tmp, self.root = _tree({**always,
                                     "tests/test_alpha.py": "from llmorch import judge\n",
                                     "tests/test_beta.py": "import tasks.board\n",
                                     "tests/test_gamma.py": "import support\n",
                                     "tests/support.py": "",
                                     "tests/test_delta.py": "sys.path.insert(0, 'scripts')\nimport land\n",
                                     "llmorch/judge.py": ""})
        self.addCleanup(self.tmp.cleanup)

    def test_a_change_selects_its_importers_its_own_test_files_and_the_always_set(self):
        cases = [(["llmorch/judge.py"], ["tests.test_alpha"]),
                 (["tests/test_beta.py"], ["tests.test_beta"]),
                 (["tests/support.py", "README.md"], ["tests.test_gamma"]),
                 (["scripts/land.py"], ["tests.test_delta"]),
                 (["tests/test_gone.py"], [])]
        for changed, extra in cases:
            with self.subTest(changed=changed):
                self.assertEqual(test_run.selected(self.root, changed), sorted(list(test_run.ALWAYS) + extra))


class RunTests(unittest.TestCase):

    def test_the_last_module_runs_after_every_other_and_order_is_largest_first(self):
        tmp, root = _tree({"tests/test_small.py": "x", "tests/test_big.py": "x" * 50,
                           f"{test_run.LAST.replace('.', '/')}.py": "x" * 99})
        self.addCleanup(tmp.cleanup)
        seen = []
        results = test_run.run_all(["tests.test_small", test_run.LAST, "tests.test_big"], 1, root,
                                   lambda m, _root: seen.append(m) or (m, 0, 0.0, ""))
        self.assertEqual(seen, ["tests.test_big", "tests.test_small", test_run.LAST])
        self.assertEqual([r[0] for r in results], seen)
        seen.clear()
        test_run.run_all(["tests.test_small", "tests.test_big"], 1, root,
                         lambda m, _root: seen.append(m) or (m, 0, 0.0, ""), {"tests.test_small": 9.0})
        self.assertEqual(seen, ["tests.test_small", "tests.test_big"])

    def test_times_are_merged_into_the_file_and_an_unreadable_file_reads_as_none(self):
        tmp, root = _tree({"times.json": "not json"})
        self.addCleanup(tmp.cleanup)
        path = root / "times.json"
        self.assertEqual(test_run.load_times(path), {})
        test_run.save_times([("tests.test_a", 0, 2.04, "")], path)
        test_run.save_times([("tests.test_b", 1, 3.0, "")], path)
        self.assertEqual(test_run.load_times(path), {"tests.test_a": 2.0, "tests.test_b": 3.0})

    def test_a_failed_module_prints_its_tail_and_sets_the_exit_status(self):
        out = io.StringIO()
        code = test_run.report([("tests.test_a", 0, 1.0, "ok"), ("tests.test_b", 1, 2.0, "boom")], 3.0, 1, out)
        self.assertEqual(code, 1)
        self.assertIn("FAIL tests.test_b\nboom", out.getvalue())
        self.assertNotIn("FAIL tests.test_a", out.getvalue())
        self.assertEqual(test_run.report([("tests.test_a", 0, 1.0, "ok")], 1.0, 1, io.StringIO()), 0)


if __name__ == "__main__":
    unittest.main()
