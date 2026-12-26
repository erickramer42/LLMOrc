"""The prose check on commit messages and pull request text: the command, gh's pull request text and precheck's warning."""

import clean_env  # noqa: F401  # isort: skip
import io
import json
import shutil
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from agent_tools import precheck, precheck_checks, prose_check, prose_tells  # noqa: E402
from tests.test_agent_unslop import call, commit, git  # noqa: E402

SLOP = "marketing or generated-prose word"
EXTRA = prose_tells.Extra()


class PullTextTest(unittest.TestCase):
    def pull(self, code, out, number=None):
        seen = []

        def run(argv, cwd, env):
            seen.append(argv)
            return code, out

        return prose_check.pull_text(run, ".", number), seen[0]

    def test_gh_gives_the_title_and_body_of_the_number_or_the_current_branch(self):
        found, argv = self.pull(0, json.dumps({"title": "fix(x): a", "body": "b"}), 7)
        self.assertEqual((found, argv[:4]), (("fix(x): a", "b"), ["gh", "pr", "view", "7"]))
        self.assertEqual(self.pull(0, json.dumps({"title": "t", "body": ""}))[1], ["gh", "pr", "view", "--json", "title,body"])

    def test_no_pull_request_or_an_answer_that_is_not_text_is_none(self):
        for code, out in [(1, "no pull requests found"), (0, "not json"), (0, json.dumps({"title": "t"})),
                          (0, json.dumps({"title": 1, "body": "b"}))]:
            with self.subTest(out):
                self.assertIsNone(self.pull(code, out)[0])

    def test_the_title_is_a_subject_and_the_body_is_not(self):
        hits = prose_check.pull_hits("Add a thing", "# Summary\nIt is robust.\n", EXTRA)
        self.assertEqual([(h.path, h.line, h.rule) for h in hits],
                         [("pull request title", 1, prose_tells.SUBJECT_NAME), ("pull request body", 2, SLOP)])
        self.assertEqual(prose_check.pull_hits("", "Plain.\n", EXTRA), [])
        refused = prose_check.pull_hits("wip(x): stopped at wall", "Plain.\n", EXTRA)
        self.assertEqual([(h.path, h.rule) for h in refused], [("pull request title", prose_tells.SUBJECT_NAME)])


class CommandTest(unittest.TestCase):
    def setUp(self):
        self.root = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.root, ignore_errors=True)
        git(self.root, "init", "-q")
        self.base = commit(self.root, {"a.txt": "a\n"}, "feat(x): start")
        self.head = commit(self.root, {"b.txt": "b\n"}, "Add a seamless step")

    def check(self, *flags):
        return call("prose-check", "--repo", str(self.root), *flags)

    def test_a_range_reports_its_messages_and_still_exits_0(self):
        status, out, _ = self.check("--range", f"{self.base}..{self.head}")
        self.assertEqual(status, 0)
        lines = out.splitlines()
        self.assertEqual(lines[0], f"prose-check {self.base[:12]}..{self.head[:12]}: 2 findings (report only)")
        self.assertTrue(lines[1].startswith(f"commit {self.head[:12]}:1: {prose_tells.SUBJECT_NAME}: start with"))

    def test_a_title_and_a_body_file_are_checked_and_the_json_lists_each(self):
        body = self.root / "body.md"
        body.write_text("It is robust.\n", encoding="utf-8")
        status, out, _ = self.check("--title", "fix(x): add a step", "--body-file", str(body), "--json")
        self.assertEqual(status, 0)
        data = json.loads(out)
        self.assertEqual((data["count"], data["hits"][0]["place"], data["hits"][0]["rule"]),
                         (1, "pull request body", SLOP))

    def test_a_body_comes_from_standard_input_with_a_dash(self):
        with mock.patch.object(sys, "stdin", io.StringIO("A seamless body.\n")):
            status, out, _ = self.check("--body-file", "-")
        self.assertEqual((status, out.splitlines()[0]), (0, "prose-check pull request text: 1 findings (report only)"))

    def test_a_pull_request_number_is_read_through_gh(self):
        text = ("fix(x): a step", "It is robust.\n")
        with mock.patch.object(prose_check, "pull_text", return_value=text) as read:
            status, out, _ = self.check("--pr", "9")
        self.assertEqual((status, read.call_args[0][2]), (0, 9))
        self.assertIn("pull request body:1: " + SLOP, out)
        with mock.patch.object(prose_check, "pull_text", return_value=None):
            status, _, err = self.check("--pr", "9")
        self.assertEqual(status, 2)
        self.assertIn("gh cannot read pull request #9", err)

    def test_nothing_to_check_and_unreadable_input_exit_2(self):
        self.assertEqual(self.check()[0], 2)
        self.assertEqual(self.check("--body-file", str(self.root / "missing.md"))[0], 2)
        self.assertEqual(self.check("--range", "nope..alsonope")[0], 2)
        (self.root / prose_tells.EXTRA_FILE).write_text("{", encoding="utf-8")
        self.assertEqual(self.check("--title", "fix(x): a")[0], 2)


class PrecheckTest(unittest.TestCase):
    LOG = "a" * 40 + "\x1f" + "Add a step\n\x1e"

    def run_check(self, log, pull):
        def run(argv, cwd, env):
            if argv[0] == "git":
                return 0, log
            return pull

        return precheck_checks.prose_check_result(".", "base", "head", run, precheck.Result)

    def test_a_message_or_pull_request_finding_is_a_warning_never_a_failure(self):
        found = self.run_check(self.LOG, (0, json.dumps({"title": "fix(x): add a step", "body": "It is robust."})))
        self.assertEqual(found.status, "warn")
        self.assertEqual(found.detail[0], "prose-check base..head: 2 findings (report only)")
        self.assertFalse(precheck.failed([found]))

    def test_clean_text_or_no_pull_request_gives_no_result(self):
        clean = "a" * 40 + "\x1f" + "feat(x): add a step\n\x1e"
        self.assertIsNone(self.run_check(clean, (1, "no pull requests found")))
        self.assertEqual(self.run_check(self.LOG, (1, "")).detail[0], "prose-check base..head: 1 findings (report only)")

    def test_a_long_report_is_cut_to_twelve_lines(self):
        log = "".join("a" * 40 + "\x1f" + "Add a step\n\x1e" for _ in range(8))
        found = self.run_check(log, (1, ""))
        self.assertEqual((len(found.detail), found.detail[-1]), (14, "... 4 more lines"))


class PrecheckRunTest(unittest.TestCase):
    def test_precheck_warns_on_a_range_message_and_does_not_fail(self):
        root = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, root, ignore_errors=True)
        git(root, "init", "-q", "-b", "main")
        commit(root, {"a.txt": "a\n"}, "feat(x): start")
        git(root, "checkout", "-q", "-b", "feat")
        commit(root, {"b.txt": "b\n"}, "Add a seamless step")
        results = {r.name: r for r in precheck.check(str(root), "main..HEAD", tidy=False, checks=[
            {"name": "ok", "argv": ["python", "-c", "pass"]}])}
        self.assertEqual(results["prose"].status, "warn")
        self.assertFalse(precheck.failed(list(results.values())))


if __name__ == "__main__":
    unittest.main()
