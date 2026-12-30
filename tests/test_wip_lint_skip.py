"""The pre-commit comment and ruff checks skip when the runner's WIP commit sets its variable, and for nothing else."""
import clean_env  # noqa: F401  # isort: skip
import importlib.util
import os
import sys
import unittest
from pathlib import Path
from unittest import mock

from tasks import dispatch_wip

ROOT = Path(__file__).resolve().parent.parent


def load(name):
    spec = importlib.util.spec_from_file_location(name, ROOT / "scripts" / f"{name}.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


class WipLintSkip(unittest.TestCase):
    def test_both_checks_read_the_variable_the_runner_sets(self):
        self.assertEqual((load("comment_check").WIP_ENV, load("ruff_staged").WIP_ENV), (dispatch_wip.LINT_ENV,) * 2)

    def test_the_variable_set_to_one_skips_the_staged_checks_and_any_other_value_runs_them(self):
        comment, ruff = load("comment_check"), load("ruff_staged")
        for value, skipped in (("1", True), ("0", False), ("", False), ("true", False), (None, False)):
            with self.subTest(value), mock.patch.dict(os.environ), mock.patch.object(sys, "argv", ["comment_check.py", "staged"]):
                os.environ.pop(dispatch_wip.LINT_ENV, None)
                if value is not None:
                    os.environ[dispatch_wip.LINT_ENV] = value
                with mock.patch.object(comment, "cmd_check", return_value=1) as checked:
                    self.assertEqual(comment.main(), 0 if skipped else 1)
                    self.assertEqual(checked.called, not skipped)
                with mock.patch.object(ruff.subprocess, "run", side_effect=OSError("ran git")):
                    if skipped:
                        self.assertEqual(ruff.main(), 0)
                    else:
                        with self.assertRaises(OSError):
                            ruff.main()

    def test_the_trunk_check_of_ci_never_skips(self):
        comment = load("comment_check")
        with mock.patch.dict(os.environ, {dispatch_wip.LINT_ENV: "1"}), mock.patch.object(sys, "argv", ["comment_check.py", "check", "a", "b"]):
            with mock.patch.object(comment, "cmd_check", return_value=1) as checked:
                self.assertEqual(comment.main(), 1)
                checked.assert_called_once_with("a", "b")


if __name__ == "__main__":
    unittest.main()
