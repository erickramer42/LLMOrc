"""agent_tools fix-pr: its rules on built facts, and a dry run on temp git repositories with a fake gh."""

import clean_env  # noqa: F401  # isort: skip
import contextlib
import io
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from agent_tools import __main__ as cli  # noqa: E402
from agent_tools import affected, ci, conflicts, fix_pr, fix_pr_plan  # noqa: E402
from tasks import fix_pr_resolve  # noqa: E402
from tests.test_agent_conflicts import CLEAR, DUMP, FLASH, RELEASES, UNLOCK, commit, git, log  # noqa: E402

GITHUB = "owner/app"
CFG = {"trunk": "main", "append_only": ["changelog.d/*.txt", "flakes.txt"],
       "generated": {"gen/decls.py": "python3 gen.py"},
       "format": {"suffixes": [".cpp", ".h"], "command": "clang-format -i {file}"},
       "flakes": "flakes.txt",
       "autofix": [{"test": "PyTest.decls", "command": "python3 gen.py"}],
       "gate": {"tests": "verify.sh -R '{regex}'", "build_only": "verify.sh --build-only"}}
HEAD, ONTO, BASE = "h" * 40, "o" * 40, "b" * 40
BODY = """Reviewed hhhh against bbbb: 10 changed lines in 2 files.

Blockers:

- `core/a.cpp:12`: The count wraps.

  ````
  n += 1; // ```
  ````

Concerns:

- `core/a.cpp:12`: The count wraps past 255.
- `docs/x.md`: A stale sentence.

Concerns the board could not check, checked by hand at this head:

- `core/b.cpp:3`: A leak. Checked: core/b.cpp:3 frees nothing

Follow-ups (these do not hold this review):

- `tests/t.cpp:9`: A weak assert. (its file is documentation, a changelog or a test)

Blockers refuted by hand at this head:

- `core/c.cpp:4`: An overflow. Refuted: the bound is checked at :2"""


def job(name="tests", kind=ci.REAL, tests=(), conclusion="failure") -> ci.Job:
    return ci.Job(name, 1, conclusion, "Run tests", kind, f"Failed {name}", ["ctx"], list(tests))


def facts(merge=None, jobs=(), record=None, files=None, ctest=()) -> fix_pr.Facts:
    flow = ci.Flow("CI", {"status": "completed"}, {"id": 1} if jobs else None, False, list(jobs))
    tests = affected.Answer(BASE, HEAD, [affected.FileMap("core/a.cpp", "M", [
        affected.Cite(c, False) for c in ctest], [], None)] if ctest else [], list(ctest), [], {})
    return fix_pr.Facts(7, HEAD, "feat/x", "dirty", None, record,
                        ci.Report(7, "open", "feat/x", HEAD, [flow]),
                        merge or conflicts.Answer(conflicts.Side("#7", HEAD),
                                                  conflicts.Side("main", ONTO), ONTO, "t"),
                        {}, {}, {}, tests, {"QmlTest.phone": ("2026-12-08", "w1"),
                                            "QmlTest.old": ("2026-12-01", "w0")}, files or {})


def reviewed(event, head=HEAD, body=BODY) -> dict:
    return {"head": head, "review": {"event": event, "body": body}}


def rules(steps) -> list:
    return [(s.action, s.rule) for s in steps]


class ReviewBodyTest(unittest.TestCase):
    def test_only_holding_sections_are_read_and_one_line_is_one_call(self):
        items = fix_pr_plan.parse_body(BODY)
        self.assertEqual([(i.file, i.line, i.section) for i in items], [
            ("core/a.cpp", 12, "Blockers"), ("core/a.cpp", 12, "Concerns"),
            ("docs/x.md", None, "Concerns"),
            ("core/b.cpp", 3, "Concerns the board could not check, checked by hand at this head")])
        self.assertEqual(items[0].quote, "n += 1; // ```")
        merged = fix_pr_plan.same_line(items)
        self.assertEqual([(i.file, len(i.claims), i.quote) for i in merged], [
            ("core/a.cpp", 2, "n += 1; // ```"), ("docs/x.md", 1, ""), ("core/b.cpp", 1, "")])


class ConflictRulesTest(unittest.TestCase):
    def test_hunk_rules(self):
        cases = [
            ("same change but trailing space", "core/a.cpp", ["x = 1; ", ""], ["x = 1;"], "same-change"),
            ("whitespace only in C++", "core/a.cpp", ["f(a,b);"], ["f(a, b);"], "clang-format"),
            ("whitespace only outside the format suffixes", "ci.yml", ["a:  1"], ["a: 1"], None),
            ("the sides differ", "core/a.cpp", ["f(a);"], ["g(a);"], None),
        ]
        for why, path, head, onto, rule in cases:
            with self.subTest(why):
                got, _ = fix_pr_plan.hunk_rule(path, fix_pr.Hunk(head, [], onto), CFG)
                self.assertEqual(got, rule)

    def test_whole_file_rules(self):
        item = conflicts.Conflict("p", ["content"], {1: "a", 2: "b", 3: "c"})
        gone = conflicts.Conflict("p", ["modify/delete"], {1: "a", 2: "b"})
        cases = [
            ("generated", "gen/decls.py", item, ("a", "b", "c"), "regenerate"),
            ("generated, deleted on a side", "gen/decls.py", gone, ("a", "b", None), None),
            ("changelog union", "CHANGELOG.md", item,
             (log(DUMP, FLASH), log(DUMP, CLEAR, FLASH), log(DUMP, FLASH, UNLOCK)), "changelog-union"),
            ("changelog, both sides change the releases", "CHANGELOG.md", item,
             (log(DUMP), log(DUMP, releases=RELEASES + "- **Head:** x.\n"),
              log(DUMP, releases=RELEASES + "- **Onto:** y.\n")), None),
            ("append-only, both add", "changelog.d/x.txt", item, ("a\n", "a\nb\n", "a\nc\n"),
             "append-only-union"),
            ("append-only, a side removed a line", "flakes.txt", item, ("a\nb\n", "b\nc\n", "a\nb\nd\n"),
             None),
            ("append-only, modify/delete", "flakes.txt", gone, ("a\n", "a\nb\n", None), None),
        ]
        for why, path, conflict, texts, rule in cases:
            with self.subTest(why):
                got, reason = fix_pr_plan.file_rule(path, conflict, texts, CFG)
                self.assertEqual(got, rule, reason)

    def test_the_append_only_union_writes_each_added_line_once(self):
        cases = [
            ("both add a line each", ("a\n", "a\nb\n", "a\nc\n"), "a\nc\nb\n"),
            ("both add one line beside another the head added", ("a\n", "a\nx\nb\n", "a\nb\n"), "a\nb\nx\n"),
            ("onto's last line has no newline", ("a\n", "a\nb\nx\n", "a\nb"), "a\nb\nx\n"),
            ("both add the same line twice, the head once more", ("a\n", "a\nb\nb\nb\n", "a\nb\nb\n"), "a\nb\nb\nb\n"),
            ("nothing added on onto", ("a\n", "a\nb\n", "a\n"), "a\nb\n"),
        ]
        for why, (base, head, onto), want in cases:
            with self.subTest(why):
                self.assertEqual(fix_pr_resolve.append_only(base, head, onto), want)


class CiRulesTest(unittest.TestCase):
    def test_job_rules(self):
        cases = [
            ("cancelled", job(kind=ci.INFRA, conclusion="cancelled"), "infra-rerun"),
            ("the rollup", job("ci-result", ci.ROLLUP), "rollup"),
            ("a waived flake", job(tests=["QmlTest.phone"]), "flake-rerun"),
            ("a flake past its waiver", job(tests=["QmlTest.old"]), None),
            ("a waived flake beside a real failure", job(tests=["QmlTest.phone", "A.b"]), None),
            ("an autofix test", job(tests=["PyTest.decls"]), "autofix"),
            ("a build error", job(), None),
        ]
        for why, red, rule in cases:
            with self.subTest(why):
                self.assertEqual(fix_pr_plan.job_step(red, CFG, facts().waivers, "2026-12-06").rule,
                                 rule)


class WaiversTest(unittest.TestCase):
    def test_known_flakes_forms(self):
        cases = [
            ("added, expiry, note", "A.b 2026-12-08 2026-12-12 port reuse, issue 41\n",
             {"A.b": ("2026-12-12", "port reuse, issue 41")}),
            ("case, until, id", "A.b  2026-12-12  w1\n", {"A.b": ("2026-12-12", "w1")}),
            ("both forms and a comment", "# header\nA.b 2026-12-08 2026-12-12 timing race\n"
             "C.d 2026-12-10 w2\n", {"A.b": ("2026-12-12", "timing race"),
                                     "C.d": ("2026-12-10", "w2")}),
            ("two dates and no note", "A.b 2026-12-08 2026-12-12\n", {}),
            ("a bad date", "A.b soon 2026-12-12 note\n", {}),
            ("no text", None, {}),
        ]
        for why, text, want in cases:
            with self.subTest(why):
                self.assertEqual(fix_pr.waivers(text), want)


class PlanTest(unittest.TestCase):
    def plan(self, f):
        return fix_pr_plan.plan(f, CFG, "2026-12-06")

    def test_nothing_to_change_keeps_reruns_and_plans_no_gate_or_push(self):
        steps, note = self.plan(facts(jobs=[job(kind=ci.INFRA), job("ci-result", ci.ROLLUP)]))
        self.assertEqual(rules(steps), [("ci", "infra-rerun"), ("ci", "rollup")])
        self.assertEqual(note, "no posted review in the records")
        self.assertEqual(fix_pr_plan.plan(facts(), CFG, "2026-12-06")[0], [])

    def test_a_push_folds_the_reruns_and_ends_with_the_gate_and_the_push(self):
        behind = conflicts.Answer(conflicts.Side("#7", HEAD), conflicts.Side("main", ONTO), BASE, "t")
        steps, _ = self.plan(facts(behind, [job(kind=ci.INFRA), job(tests=["PyTest.decls"])],
                                   ctest=["CoreTest"]))
        self.assertEqual(rules(steps), [("merge", "clean-merge"), ("ci", "folded-into-push"),
                                        ("ci", "autofix"), ("gate", "gate"), ("push", "push")])
        self.assertIn("verify.sh -R '^CoreTest\\.'", steps[3].would)

    def test_review_steps_only_for_changes_asked_at_the_head(self):
        cases = [
            ("request changes at the head", reviewed("REQUEST_CHANGES"), 3),
            ("approved at the head", reviewed("APPROVE"), 0),
            ("a review of an earlier head", reviewed("REQUEST_CHANGES", head=ONTO), 0),
        ]
        for why, record, model_steps in cases:
            with self.subTest(why):
                steps, _ = self.plan(facts(record=record, files={"core/a.cpp": "x\n" * 50}))
                self.assertEqual(sum(s.rule is None for s in steps), model_steps)
                self.assertEqual([s.action for s in steps][-2:] if model_steps else [],
                                 ["gate", "push"] if model_steps else [])


class FakeGh:
    """gh api answers by path; anything but a GET fails the test."""

    def __init__(self, answers: dict):
        self.answers, self.calls = answers, []

    def __call__(self, args, **_):
        self.calls.append(args)
        if args[:4] != ["gh", "api", "-X", "GET"]:
            raise AssertionError(f"not a read: {args}")
        body = self.answers.get(args[4].split("repos/{owner}/{repo}/", 1)[1])
        if body is None:
            return subprocess.CompletedProcess(args, 1, b"", b"gh: Not Found (HTTP 404)")
        return subprocess.CompletedProcess(args, 0, json.dumps(body).encode(), b"")


def make_repos(test: unittest.TestCase, cfg: dict) -> None:
    """A source repository whose topic branch and main conflict in core/a.cpp (a
    whitespace hunk and a real one), its bare remote with refs/pull/7/head, a clone of
    main as the project root, and the records, projects file and config test.env names."""
    test.dir = Path(tempfile.mkdtemp())
    test.addCleanup(shutil.rmtree, test.dir, ignore_errors=True)
    src = test.dir / "src"
    git(test.dir, "init", "-q", "-b", "main", str(src))
    commit(src, {"core/a.cpp": "a\nf(x,y);\nm\nn\no\np\ng(1);\nz\n",
                 "flakes.txt": "QmlTest.phone  2026-12-08  w1\n"}, "base")
    git(src, "checkout", "-q", "-b", "topic")
    test.head = commit(src, {"core/a.cpp": "a\nf(x, y);\nm\nn\no\np\ng(2);\nz\n"}, "feat: topic")
    git(src, "checkout", "-q", "main")
    commit(src, {"core/a.cpp": "a\nf(x,  y);\nm\nn\no\np\ng(3);\nz\n"}, "fix: main")
    test.remote = test.dir / "remote.git"
    git(test.dir, "clone", "-q", "--bare", str(src), str(test.remote))
    git(test.remote, "update-ref", "refs/pull/7/head", test.head)
    test.clone = test.dir / "clone"
    git(test.dir, "clone", "-q", "--single-branch", "-b", "main", str(test.remote), str(test.clone))
    test.records = test.dir / "records"
    projects = test.dir / "projects.json"
    projects.write_text(json.dumps({"projects": {"app": {
        "root": str(test.clone), "github": GITHUB}}}), encoding="utf-8")
    (test.dir / "fix_pr.json").write_text(json.dumps(cfg), encoding="utf-8")
    test.env = {"LLMORCH_RECORDS_DIR": str(test.records), "LLMORCH_PROJECTS_FILE": str(projects)}


class DryRunTest(unittest.TestCase):
    def setUp(self):
        make_repos(self, CFG)

    def test_a_dry_run_reads_only_and_logs_each_step_rule_or_model(self):
        gh = FakeGh({"pulls/7": {"state": "open", "mergeable_state": "dirty",
                                 "head": {"ref": "topic", "sha": self.head}},
                     "actions/runs?branch=topic&per_page=100": {"workflow_runs": []}})
        refs = git(self.clone, "for-each-ref")
        out = io.StringIO()
        with mock.patch.dict(os.environ, self.env), mock.patch.object(ci, "Gh", lambda repo, host="github.com", real=ci.Gh: real(repo, run=gh, host=host)), \
                contextlib.redirect_stdout(out), contextlib.redirect_stderr(io.StringIO()):
            status = cli.main(["fix-pr", "7", "--project", "app",
                               "--config", str(self.dir / "fix_pr.json")])
        self.assertEqual(status, 1, out.getvalue())
        self.assertIn("4 steps, 3 by rule, 1 for a model", out.getvalue())
        self.assertEqual(git(self.clone, "for-each-ref"), refs)
        self.assertTrue(gh.calls)
        logged = json.loads((self.records / "fix_pr" / "app.jsonl").read_text(encoding="utf-8"))
        self.assertEqual([(s["what"], s["rule"]) for s in logged["steps"]], [
            ("core/a.cpp hunk 1/2", "clang-format"), ("core/a.cpp hunk 2/2", None),
            ("build and test", "gate"), ("topic", "push")])


if __name__ == "__main__":
    unittest.main()
