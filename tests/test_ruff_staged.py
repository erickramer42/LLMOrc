"""Tests of scripts/ruff_staged.py: the staged-file filter, the version pin, the refusals and the fix line."""
import importlib.util
import subprocess
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
_SPEC = importlib.util.spec_from_file_location("ruff_staged", ROOT / "scripts" / "ruff_staged.py")
ruff_staged = importlib.util.module_from_spec(_SPEC)
_SPEC.loader.exec_module(ruff_staged)


def result(code, out="", err=""):
    return subprocess.CompletedProcess([], code, out, err)


class RuffStagedTests(unittest.TestCase):
    def test_staged_python_keeps_only_py_paths(self):
        out = "a.py\nREADME.md\ntests/b.py\nscripts/x.sh\n"
        self.assertEqual(ruff_staged.staged_python(out), ["a.py", "tests/b.py"])

    def test_pin_is_read_from_the_dev_requirements(self):
        text = (ROOT / "requirements-dev.txt").read_text(encoding="utf-8")
        self.assertRegex(ruff_staged.pinned(text), r"^\d+\.\d+\.\d+$")
        self.assertIsNone(ruff_staged.pinned("pytest==1\n"))

    def test_missing_ruff_refuses_with_the_install_line(self):
        calls = []
        rc, msg = ruff_staged.check(["a.py"], None, "0.17.7", lambda f: calls.append(f))
        self.assertEqual(rc, 1)
        self.assertIn("pip install -r requirements-dev.txt", msg)
        self.assertEqual(calls, [])

    def test_version_mismatch_refuses_with_the_install_line(self):
        rc, msg = ruff_staged.check(["a.py"], "0.1.0", "0.17.7", lambda f: result(0))
        self.assertEqual(rc, 1)
        self.assertIn("0.1.0", msg)
        self.assertIn("0.17.7", msg)
        self.assertIn("pip install -r requirements-dev.txt", msg)

    def test_a_hit_prints_ruffs_output_and_the_fix_line(self):
        run = lambda files: result(1, "a.py:1:1: F401 unused import\n")
        rc, msg = ruff_staged.check(["a.py", "b.py"], "0.17.7", "0.17.7", run)
        self.assertEqual(rc, 1)
        self.assertIn("F401 unused import", msg)
        self.assertTrue(msg.endswith("fix: ruff check --fix a.py b.py"))

    def test_clean_files_pass_and_no_files_skip_ruff(self):
        self.assertEqual(ruff_staged.check(["a.py"], "0.17.7", "0.17.7", lambda f: result(0)), (0, ""))
        self.assertEqual(ruff_staged.check([], "0.17.7", "0.17.7", lambda f: self.fail("ran")), (0, ""))


if __name__ == "__main__":
    unittest.main()
