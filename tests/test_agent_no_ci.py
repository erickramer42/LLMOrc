"""A repository with no origin remote and no CI workflow: the trunk is its local main, and precheck.checks stand in for ci.yml."""

import clean_env  # noqa: F401  # isort: skip
import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from agent_tools import lane_config, open_claims, precheck, precheck_checks, review, trunk  # noqa: E402


def git(root, *args):
    subprocess.run(["git", "-C", str(root), "-c", "user.name=t", "-c", "user.email=t@t", *args],
                   capture_output=True, check=True)


def make_repo(branch="main"):
    tmp = tempfile.TemporaryDirectory()
    root = Path(tmp.name)
    git(root, "init", "-q", "-b", branch)
    (root / "a.py").write_text("x = 1\n", encoding="utf-8")
    git(root, "add", "-A")
    git(root, "commit", "-qm", "base")
    return tmp, root


class Trunk(unittest.TestCase):
    def base(self, root):
        return trunk.base(precheck.run_process, str(root))

    def test_a_repository_with_no_remote_reads_its_local_main_then_master_and_says_so(self):
        for branch in ("main", "master"):
            with self.subTest(branch):
                tmp, root = make_repo(branch)
                self.addCleanup(tmp.cleanup)
                ref, notes = self.base(root)
                self.assertEqual(ref, branch)
                self.assertIn("no origin remote", notes[0])

    def test_an_origin_gives_its_main_or_master_and_no_note(self):
        for branch in ("main", "master"):
            with self.subTest(branch):
                tmp, root = make_repo(branch)
                self.addCleanup(tmp.cleanup)
                git(root, "remote", "add", "origin", str(root))
                git(root, "fetch", "-q", "origin")
                self.assertEqual(self.base(root), (f"origin/{branch}", []))

    def test_an_origin_not_yet_fetched_keeps_origin_main_so_the_range_fails_in_git(self):
        tmp, root = make_repo("dev")
        self.addCleanup(tmp.cleanup)
        git(root, "remote", "add", "origin", "https://example.invalid/o/r")
        self.assertEqual(self.base(root), ("origin/main", []))

    def test_no_remote_and_no_trunk_is_a_refusal_naming_the_fix(self):
        tmp, root = make_repo("dev")
        self.addCleanup(tmp.cleanup)
        with self.assertRaisesRegex(precheck.PrecheckError, "pass the range"):
            self.base(root)

    def test_a_given_range_is_kept_and_the_default_is_the_trunk_to_head(self):
        tmp, root = make_repo()
        self.addCleanup(tmp.cleanup)
        self.assertEqual(trunk.range_spec(precheck.run_process, str(root), "a..b"), ("a..b", []))
        spec, notes = trunk.range_spec(precheck.run_process, str(root), None)
        self.assertEqual((spec, len(notes)), ("main..HEAD", 1))

    def test_a_project_with_no_github_is_taken_only_when_asked(self):
        with tempfile.TemporaryDirectory() as tmp:
            projects = Path(tmp) / "projects.json"
            projects.write_text(json.dumps({"projects": {"p": {"root": "."}}}), encoding="utf-8")
            with mock.patch.dict(os.environ, {"LLMORCH_PROJECTS_FILE": str(projects)}):
                self.assertEqual(review.project("p", github=False).name, "p")
                with self.assertRaisesRegex(review.ReviewError, "no github repository"):
                    review.project("p")


class WithoutWorkflow(unittest.TestCase):
    def setUp(self):
        tmp, self.root = make_repo()
        self.addCleanup(tmp.cleanup)
        git(self.root, "checkout", "-q", "-b", "feat")
        (self.root / "b.py").write_text("y = 2\n", encoding="utf-8")
        git(self.root, "add", "-A")
        git(self.root, "commit", "-qm", "feat")

    def run_check(self, checks):
        return {r.name: r for r in precheck.check(str(self.root), "main..HEAD", checks=checks)}

    def test_each_check_runs_and_a_failing_one_fails_the_precheck(self):
        results = self.run_check([{"name": "ok", "argv": ["python", "-c", "pass"]},
                                  {"name": "bad", "argv": ["python", "-c", "import sys; print('boom'); sys.exit(3)"]}])
        self.assertEqual((results["ok"].status, results["bad"].status), ("pass", "fail"))
        self.assertEqual(results["bad"].detail, ["boom"])
        self.assertTrue(precheck.failed(list(results.values())))

    def test_no_checks_is_a_warning_naming_the_fix_not_an_error_and_not_a_pass_of_a_check(self):
        results = self.run_check(None)
        self.assertEqual(results["checks"].status, "warn")
        self.assertIn("precheck.checks", results["checks"].detail[0])
        self.assertFalse(precheck.failed(list(results.values())))

    def test_unslop_runs_on_the_range_and_clang_tidy_is_not_tried_without_a_workflow(self):
        (self.root / "t.py").write_text("print('x')\n", encoding="utf-8")
        (self.root / "NOTES.md").write_text("This is a robust, seamless design.\n", encoding="utf-8")
        git(self.root, "add", "-A")
        git(self.root, "commit", "-qm", "more")
        results = self.run_check(None)
        self.assertEqual(results["unslop"].status, "warn")
        self.assertFalse([d for d in results["unslop"].detail if d.startswith("commit ")])
        self.assertIn("prose", results)
        self.assertNotIn("clang-tidy", results)

    def test_changed_py_is_the_ranges_python_files_and_a_check_with_none_is_skipped(self):
        seen = []

        def run(argv, cwd, env):
            seen.append(argv[1:])
            return 0, ""

        found = precheck_checks.run_checks(str(self.root), [{"name": "lint", "argv": ["lint", "{changed_py}"]}], run,
                                           precheck.Result, ["b.py", "README.md", "a.py"])
        self.assertEqual((seen, found[0].status), ([["a.py", "b.py"]], "pass"))
        skipped = precheck_checks.run_checks(str(self.root), [{"name": "lint", "argv": ["lint", "{changed_py}"]}], run,
                                             precheck.Result, ["README.md"])
        self.assertEqual((skipped[0].status, len(seen)), ("skipped", 1))

    def test_pytest_exit_5_is_a_failure_that_names_the_fix(self):
        found = precheck_checks.run_checks(str(self.root), [{"name": "pytest", "argv": ["python", "-m", "pytest", "-q"]}],
                                           lambda argv, cwd, env: (5, "no tests ran"), precheck.Result, [])
        self.assertEqual(found[0].status, "fail")
        self.assertIn("collected no tests", found[0].detail[0])
        self.assertIn("python <file>", found[0].detail[0])
        other = precheck_checks.run_checks(str(self.root), [{"name": "lint", "argv": ["lint", "x"]}],
                                           lambda argv, cwd, env: (5, "boom"), precheck.Result, [])
        self.assertEqual(other[0].detail, ["boom"])

    def test_a_workflow_keeps_its_own_lines_and_ignores_the_checks(self):
        (self.root / ".github/workflows").mkdir(parents=True)
        (self.root / ".github/workflows/ci.yml").write_text("jobs:\n  scope:\n    steps: []\n", encoding="utf-8")
        (self.root / "scripts").mkdir()
        (self.root / "scripts/docs_size.py").write_text("", encoding="utf-8")
        results = self.run_check([{"name": "mine", "argv": ["python", "-c", "pass"]}])
        self.assertNotIn("mine", results)
        self.assertEqual(results["docs_size.py"].status, "fail")

    def test_the_pull_request_checks_are_silent_without_a_docs_cap_script(self):
        self.assertEqual(open_claims.precheck_results(str(self.root), "main..HEAD", "o/r"), [])

    def test_a_repository_with_no_remote_never_asks_github(self):
        (self.root / "docs").mkdir()
        (self.root / "scripts").mkdir()
        (self.root / "scripts/docs_size.py").write_text("LINES = 300\n", encoding="utf-8")
        (self.root / "docs/a.md").write_text("x\n", encoding="utf-8")
        git(self.root, "add", "-A")
        git(self.root, "commit", "-qm", "doc")
        found = open_claims.precheck_results(str(self.root), "main..HEAD", "o/r")
        self.assertEqual([(r.name, r.status) for r in found], [("docs-cap", "note")])
        self.assertIn("no origin remote", found[0].detail[0])


class ChecksSection(unittest.TestCase):
    def section(self, checks):
        with tempfile.TemporaryDirectory() as tmp:
            (Path(tmp) / "lanes.json").write_text(json.dumps({"precheck": {"checks": checks}}), encoding="utf-8")
            return lane_config.precheck(SimpleNamespace(profile=Path(tmp)))

    def test_a_valid_list_is_returned_whole_and_each_bad_one_is_refused_naming_the_fix(self):
        good = [{"name": "pytest", "argv": ["python", "-m", "pytest"]}]
        self.assertEqual(self.section(good), {"checks": good})
        for bad, says in (([], "checks is a list"), ("x", "checks is a list"),
                          ([{"name": "a"}], "each check is"), ([{"name": "", "argv": ["x"]}], "each check is"),
                          ([{"name": "a", "argv": []}], "each check is"),
                          ([{"name": "a", "argv": ["x"], "more": 1}], "each check is"),
                          (good + good, "names are unique")):
            with self.subTest(says, bad=bad), self.assertRaisesRegex(lane_config.LaneConfigError, says):
                self.section(bad)


if __name__ == "__main__":
    unittest.main()
