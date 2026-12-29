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

    def setUp(self):
        self.repo = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.repo, ignore_errors=True)

    def run_check(self, log, pull):
        def run(argv, cwd, env):
            if argv[0] == "git":
                return 0, log
            return pull

        return precheck_checks.prose_check_result(self.repo, "base", "head", run, precheck.Result)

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


class RefuseTest(unittest.TestCase):
    """A project's prose_refuse.json `refuse` turns a finding of a kind that is never right into a failure; the cases are
    fix rounds of the 12-23 to 12-29 report."""
    CONFIG = {"refuse": [prose_tells.MODEL_NAME, prose_tells.OWNER_NAME, prose_tells.BRITISH_NAME],
              "refuse_docs": [prose_tells.BRITISH_NAME]}
    OK = "feat(x): add a step"
    CASES = [
        ("concerns-never-hold-2: a commit message credits a person with the rule", "commit",
         "fix(dispatch): hold only a blocker\n\nThe owner (12-26, Havne #486 review) set the rule.\n", prose_tells.OWNER_NAME),
        ("safety-retry-round-1: a pull request body credits a decision to a person", "body",
         "_safety_round follows the owner's 12-26 decision.\n", prose_tells.OWNER_NAME),
        ("fix-round-depth-1: a pull request body spells behaviour the British way", "body",
         "Reruns keep the behaviour of the first round.\n", prose_tells.BRITISH_NAME),
        ("fable-pre-read-2: a pull request body names a model", "body",
         "The pre-read is made by Fable.\n", prose_tells.MODEL_NAME),
    ]

    def setUp(self):
        self.root = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.root, ignore_errors=True)
        git(self.root, "init", "-q", "-b", "main")
        self.base = commit(self.root, {"a.txt": "a\n"}, "feat(x): start")
        (self.root / prose_tells.REFUSE_FILE).write_text(json.dumps(self.CONFIG), encoding="utf-8")

    def check(self, message=OK, body="", files=None):
        self.base = git(self.root, "rev-parse", "HEAD")
        head = commit(self.root, files or {f"{self.base[:8]}.txt": "b\n"}, message)

        def run(argv, cwd, env):
            if argv[0] == "git":
                return precheck.run_process(argv, cwd, env)
            return 0, json.dumps({"title": self.OK, "body": body})

        return precheck_checks.prose_check_result(str(self.root), self.base, head, run, precheck.Result)

    def test_each_kind_that_is_never_right_fails_with_its_fix(self):
        for name, place, text, rule in self.CASES:
            with self.subTest(name):
                found = self.check(message=text if place == "commit" else self.OK, body=text if place == "body" else "")
                self.assertEqual(found.status, "fail")
                self.assertIn(f": {rule}: {prose_tells.FIX[rule]}", "\n".join(found.detail))
                self.assertIn("1 refused, 0 warned", found.detail[0])
                self.assertTrue(precheck.failed([found]))

    def test_a_kind_the_project_does_not_name_and_a_soft_tell_stay_warnings(self):
        (self.root / prose_tells.REFUSE_FILE).write_text(json.dumps({"refuse": [prose_tells.BRITISH_NAME]}), encoding="utf-8")
        cases = [("a person credited with a decision, not named", "The owner (12-26) set the rule.\n", "warn"),
                 ("a soft tell alone", "It is robust.\n", "warn"),
                 ("a refused kind and a soft tell", "It is robust, and it keeps the behaviour.\n", "fail")]
        for name, body, status in cases:
            with self.subTest(name):
                found = self.check(body=body)
                self.assertEqual(found.status, status)
        self.assertIn("1 refused, 1 warned", found.detail[0])
        self.assertIn(prose_tells.SLOP_FIX, "\n".join(found.detail))

    def test_a_model_in_a_code_span_that_crosses_a_line_break_is_not_a_finding(self):
        text = 'feat(x): add a step\n\n- `pre_read`: `{"on": true, "model": "fable",\n"max_cost_usd": 2}` is read.\n'
        self.assertIsNone(self.check(message=text))
        self.assertEqual(self.check(message=text + "Then Fable reads it.\n").status, "fail")

    def test_a_span_across_lines_hides_only_its_own_text(self):
        cases = [("a name before the opener", 'Fable wrote `{"a":\n1}` ok.', [1]),
                 ("a name after the closer", 'Run `{"a":\n1}` by Fable.', [2]),
                 ("a name only inside the span", 'Run `{"model": "fable",\n1}` ok.', []),
                 ("a run of two closes only a run of two", 'Fable wrote ``a ` b\nc`` and Opus read it.', [1, 2]),
                 ("a stray backtick no later line closes", "Fable wrote a ` here\nand Opus read it.", [1, 2])]
        for name, body, lines in cases:
            with self.subTest(name):
                found = prose_tells.check_message(body, subject=False, git_comments=False)
                self.assertEqual([f.line for f in found if f.rule == prose_tells.MODEL_NAME], lines)

    def test_a_finding_the_trunk_already_holds_is_a_warning_the_branchs_own_is_a_failure(self):
        landed = commit(self.root, {"docs/landed.md": "The colour of the cell.\n"},
                        "fix(x): hold a rule\n\nThe owner (12-26, #4) set the rule.\n")
        git(self.root, "branch", "dev")
        own_doc = {"docs/own.md": "The colour of the cell.\n"}
        cases = [("no trunk: all of it is refused", "", "feat(x): add a step", {"docs/b.md": "b\n"}, "fail", "2 refused, 0 warned"),
                 ("a trunk: what it holds is warned", "dev", "feat(x): add a step", {"docs/b.md": "b\n"}, "warn", "2 findings (report only)"),
                 ("a trunk and an own commit slip", "dev", "feat(x): add a step\n\nThe owner (12-27) set it.\n", {"docs/b.md": "b\n"},
                  "fail", "1 refused, 2 warned"),
                 ("a trunk and an own doc slip", "dev", "feat(x): add a step", own_doc, "fail", "1 refused, 2 warned")]
        for name, trunk, message, files, status, said in cases:
            with self.subTest(name):
                head = commit(self.root, files, message)
                found = precheck_checks.prose_check_result(str(self.root), self.base, head, lambda argv, cwd, env: (
                    precheck.run_process(argv, cwd, env) if argv[0] == "git" else (1, "")), precheck.Result, trunk)
                self.assertEqual((found.status, said in found.detail[0]), (status, True), found.detail)
                git(self.root, "reset", "-q", "--hard", landed)

    def test_an_added_doc_line_is_refused_only_for_the_kinds_refuse_docs_names(self):
        cases = [("British spelling", "The colour of the cell.\n", "fail"),
                 ("a person credited in a record", "Amended 2026-12-28 (owner decision): a change.\n", None),
                 ("a measured model named", "Opus read each pull request.\n", None)]
        for name, line, status in cases:
            with self.subTest(name):
                found = self.check(files={"docs/decisions/x.md": line})
                self.assertEqual(found.status if found else None, status)
                if found:
                    self.assertIn("docs/decisions/x.md:1: British spelling: use the US spelling", found.detail[1])


class ConfigTest(unittest.TestCase):
    def test_refuse_names_a_rule_the_project_has(self):
        root = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, root, ignore_errors=True)
        (root / prose_tells.EXTRA_FILE).write_text(json.dumps({"rules": [{"pattern": "x", "name": "house", "fix": "f"}]}),
                                                   encoding="utf-8")
        path = root / prose_tells.REFUSE_FILE
        path.write_text(json.dumps({"refuse": ["house"], "refuse_docs": [prose_tells.BRITISH_NAME]}), encoding="utf-8")
        extra = prose_tells.load_extra(str(root))
        self.assertEqual((extra.refuse, extra.refuse_docs), (frozenset({"house"}), frozenset({prose_tells.BRITISH_NAME})))
        for bad in ({"refuse": ["no such rule"]}, {"refuse_docs": "British spelling"}, {"refuse": [1]}, {"allow": []}):
            with self.subTest(bad):
                path.write_text(json.dumps(bad), encoding="utf-8")
                with self.assertRaisesRegex(prose_tells.ProseError, "prose_refuse.json"):
                    prose_tells.load_extra(str(root))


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
