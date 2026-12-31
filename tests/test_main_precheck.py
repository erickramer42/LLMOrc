"""Open pull requests merged with a new main and checked by precheck's cheap checks (ADR-0078): real git merges, a fake script runner, a fake inbox."""

import clean_env  # noqa: F401  # isort: skip
import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

TESTS = Path(__file__).resolve().parent
for p in (TESTS.parent, TESTS):
    if str(p) not in sys.path:
        sys.path.insert(0, str(p))

from agent_tools import precheck  # noqa: E402
from tasks import main_precheck  # noqa: E402
from tasks.board import Board  # noqa: E402

CI = (TESTS.parent / "docs" / "fixtures" / "agent_precheck" / "ci_excerpt.yml").read_text(encoding="utf-8")
LIMIT = 300
DOC = "docs/elm327.md"


def git(root, *args):
    done = subprocess.run(["git", "-C", str(root), "-c", "user.name=t", "-c", "user.email=t@t", *args],
                          capture_output=True, check=True)
    return done.stdout.decode("utf-8").strip()


def lines(n, tag="x"):
    return "".join(f"{tag}{i}\n" for i in range(n))


class Clone:
    def __init__(self, root: Path):
        self.root = root
        root.mkdir(parents=True)
        git(root, "init", "-q", "-b", "main")
        (root / ".github" / "workflows").mkdir(parents=True)
        (root / ".github" / "workflows" / "ci.yml").write_text(CI, encoding="utf-8")
        (root / "docs").mkdir()
        (root / "scripts").mkdir()
        for _, script in precheck.SELECT:
            (root / "scripts" / script).write_text("", encoding="utf-8")

    def commit(self, text: str, path: str = DOC) -> str:
        (self.root / path).write_text(text, encoding="utf-8")
        git(self.root, "add", "-A")
        git(self.root, "commit", "-q", "-m", "c")
        return git(self.root, "rev-parse", "HEAD")

    def git(self, *args: str) -> str:
        return git(self.root, *args)

    def project(self):
        root = self.root

        def run_git(*args, cwd=None):
            try:
                return git(cwd or root, *args)
            except subprocess.CalledProcessError as exc:
                raise main_precheck.ProjectError(exc.stderr.decode("utf-8", "replace")) from None
        return SimpleNamespace(root=root, github="o/r", github_host="github.com", git=run_git, resolve=lambda s: git(root, "rev-parse", s))


def fake_scripts(repo: str, main: str):
    """docs_size fails a doc over the limit, read from the tree the checks run in; the other selected scripts pass."""
    def runner(argv, cwd, env):
        if argv[:2] == [sys.executable, "-P"] and argv[2].endswith("docs_size.py") and argv[3] == "check":
            n = len((Path(cwd) / DOC).read_text(encoding="utf-8").splitlines())
            if n > LIMIT:
                return 1, f"{DOC}: {n} lines, limit {LIMIT}\n"
        return 0, ""
    return precheck.check(repo, f"{main}..HEAD", run=runner, env={}, tidy=False)


class MainPrecheck(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.addCleanup(self.tmp.cleanup)
        self.clone = Clone(Path(self.tmp.name) / "clone")
        self.board = Board(Path(self.tmp.name) / "board" / "tasks")
        self.sent, self.pulls = [], []
        patch = mock.patch.object(main_precheck, "remote_url", return_value=str(Path(self.tmp.name) / "no-remote"))
        patch.start()
        self.addCleanup(patch.stop)

    def setup_prs(self, base_n, main_n, pr_n, prepend=True):
        base = lines(base_n)
        c0 = self.clone.commit(base)
        self.clone.git("checkout", "-q", "-b", "pr")
        pr = self.clone.commit("p\n" + base if prepend else base + lines(pr_n - base_n, "p"))
        self.clone.git("checkout", "-q", "main")
        main = self.clone.commit(base + lines(main_n - base_n, "m"))
        self.pulls = [{"number": 250, "head": pr, "base": c0, "branch": "pr"}]
        return main, pr

    def run_once(self, main):
        gh = SimpleNamespace(pulls=lambda: self.pulls)
        inbox = Path(self.tmp.name) / "inbox.json"
        with mock.patch.object(main_precheck.pr_review, "github_project", return_value=self.clone.project()), \
                mock.patch.object(main_precheck.pr_review, "fetch", return_value=[]), \
                mock.patch.object(main_precheck.pr_ci, "send_texts",
                                  side_effect=lambda w, texts: self.sent.extend(texts) or ""):
            return main_precheck.run(self.board, "havne", main, lambda: gh, inbox, check=fake_scripts)

    def test_a_merge_that_passes_alone_but_not_together_fails_once(self):
        cases = [("both under the limit", 290, 295, 291, 0),
                 ("main fills the file, the PR adds one line (#250 at 7b9a7616)", 298, 300, 299, 1)]
        for name, base_n, main_n, pr_n, expect in cases:
            with self.subTest(name):
                self.sent.clear()
                self.setUp()
                main, _ = self.setup_prs(base_n, main_n, pr_n)
                lines_out = self.run_once(main)
                self.assertEqual(len(self.sent), expect, lines_out)
                if expect:
                    text = self.sent[0]
                    self.assertIn("docs_size", text)
                    self.assertIn(DOC, text)
                    self.assertIn("Fix:", text)
                    self.assertIn("#250", text)
                    self.run_once(main)
                    self.assertEqual(len(self.sent), 1, "the same failure at the same commits stays quiet")
                    again = self.clone.commit("z\n", "docs/other.md")
                    self.run_once(again)
                    self.assertEqual(len(self.sent), 1, "a new main with the same failure stays quiet")

    def test_the_checkout_is_untouched_and_a_conflict_is_skipped(self):
        base = lines(5)
        c0 = self.clone.commit(base)
        self.clone.git("checkout", "-q", "-b", "pr")
        pr = self.clone.commit("one\n" + base[len("x0\n"):])
        self.clone.git("checkout", "-q", "main")
        main = self.clone.commit("two\n" + base[len("x0\n"):])
        self.pulls = [{"number": 7, "head": pr, "base": c0, "branch": "pr"}]
        before = (self.clone.git("status", "--porcelain"), self.clone.git("rev-parse", "HEAD"))
        self.assertEqual(self.run_once(main), [])
        self.assertEqual(self.sent, [])
        self.assertEqual((self.clone.git("status", "--porcelain"), self.clone.git("rev-parse", "HEAD")), before)

    def test_a_conflicting_pull_request_goes_to_the_conflict_step_until_it_settles(self):
        base = lines(5)
        c0 = self.clone.commit(base)
        self.clone.git("checkout", "-q", "-b", "pr")
        pr = self.clone.commit("one\n" + base[len("x0\n"):])
        self.clone.git("checkout", "-q", "main")
        main = self.clone.commit("two\n" + base[len("x0\n"):])
        self.pulls = [{"number": 7, "head": pr, "base": c0, "branch": "pr"}]
        calls, answers = [], [(["told"], False), (["told"], True)]
        gh = SimpleNamespace(pulls=lambda: self.pulls)

        def conflict(board, project, proj, pull, sha, inbox):
            calls.append((pull["number"], sha))
            return answers.pop(0)
        with mock.patch.object(main_precheck.pr_review, "github_project", return_value=self.clone.project()), \
                mock.patch.object(main_precheck.pr_review, "fetch", side_effect=lambda *a: []):
            runs = [main_precheck.run(self.board, "havne", main, lambda: gh, None, check=fake_scripts,
                                      conflict=conflict) for _ in range(3)]
        self.assertEqual(calls, [(7, main)] * 2)
        self.assertEqual(runs, [["told"], ["told"], []])

    def test_a_failure_that_cannot_be_sent_is_sent_at_the_next_pass(self):
        main, _ = self.setup_prs(298, 300, 299)
        with mock.patch.object(main_precheck.pr_ci, "send_texts", return_value="pipe closed"), \
                mock.patch.object(main_precheck.pr_review, "github_project", return_value=self.clone.project()), \
                mock.patch.object(main_precheck.pr_review, "fetch", return_value=[]):
            out = main_precheck.run(self.board, "havne", main, lambda: SimpleNamespace(pulls=lambda: self.pulls),
                                    Path(self.tmp.name) / "inbox.json", check=fake_scripts)
        self.assertTrue(any("unsent" in x for x in out), out)
        self.run_once(main)
        self.assertEqual(len(self.sent), 1)

    def test_a_check_that_did_not_run_goes_to_the_inbox_once_and_to_no_lane(self):
        def silent(repo, main):
            def runner(argv, cwd, env):
                return (1, "") if any(w.endswith("docs_lint.py") for w in argv) else (0, "")
            return precheck.check(repo, f"{main}..HEAD", run=runner, env={}, tidy=False)

        cases = [("empty", precheck.Result("docs_lint", "error", ["did not run: exit 1; no output"]), 0, 1),
                 ("a finding", precheck.Result("docs_lint", "fail", ["a.md:1: bad"]), 1, 0)]
        for name, result, failing, faulty in cases:
            with self.subTest(name):
                self.assertEqual(len(main_precheck.failures([result])), failing)
                self.assertEqual(len(main_precheck.faults([result])), faulty)
        main, _ = self.setup_prs(10, 11, 11)
        gh = SimpleNamespace(pulls=lambda: self.pulls)
        inbox = Path(self.tmp.name) / "inbox.json"
        with mock.patch.object(main_precheck.pr_review, "github_project", return_value=self.clone.project()), \
                mock.patch.object(main_precheck.pr_review, "fetch", return_value=[]), \
                mock.patch.object(main_precheck.pr_ci, "lane_waiters", return_value=["llmorc2"]) as waiters, \
                mock.patch.object(main_precheck.pr_ci, "deliver", side_effect=AssertionError("a lane got it")), \
                mock.patch.object(main_precheck.pr_ci, "send_texts",
                                  side_effect=lambda w, texts: self.sent.extend(texts) or ""):
            main_precheck.run(self.board, "havne", main, lambda: gh, inbox, check=silent)
            again = self.clone.commit("z\n", "docs/other.md")
            main_precheck.run(self.board, "havne", again, lambda: gh, inbox, check=silent)
        self.assertEqual(len(self.sent), 1, self.sent)
        self.assertIn("tool fault", self.sent[0])
        self.assertIn("#250", self.sent[0])
        self.assertIn("docs_lint", self.sent[0])
        waiters.assert_not_called()

    def test_the_merged_check_judges_size_caps_by_the_projects_own_config(self):
        script = "LIMIT = 500\nBASELINE = 'scripts/base.txt'\n\n\ndef exempt(path):\n    return path.startswith('gen/')\n"
        base = {"scripts/lencheck.py": script, "scripts/base.txt": "listed.py\t700\n", "gen/a.py": lines(1100),
                "listed.py": lines(600), "n.py": lines(400)}
        profile = Path(self.tmp.name) / "profile"
        profile.mkdir()
        (profile / "lanes.json").write_text(json.dumps({"precheck": {"caps_files": "scripts/lencheck.py"}}), encoding="utf-8")
        cases = [("an exempt file and a baselined file grow", {"gen/a.py": lines(1200), "listed.py": lines(700)}, False),
                 ("a file past the project's own limit", {"n.py": lines(501)}, True)]
        for name, grown, fails in cases:
            with self.subTest(name):
                self.setUp()
                for path, text in base.items():
                    (self.clone.root / Path(path).parent).mkdir(parents=True, exist_ok=True)
                    (self.clone.root / path).write_text(text, encoding="utf-8")
                self.clone.commit("a\n")
                main = self.clone.git("rev-parse", "HEAD")
                self.clone.git("checkout", "-q", "-b", "pr")
                for path, text in grown.items():
                    (self.clone.root / path).write_text(text, encoding="utf-8")
                head = self.clone.commit("b\n")
                proj = self.clone.project()
                proj.profile = profile
                results = main_precheck.judge(main, head, main_precheck.checker_for(proj), proj)
                caps = [r for r in results if r.name == "size-caps"]
                self.assertEqual(bool(caps and caps[0].status == "fail"), fails, [(r.name, r.status, r.detail) for r in results])

    def function_text(self, body_lines: int) -> str:
        return "def big():\n" + "    x = 1\n" * body_lines + "    return x\n"

    def caps_of(self, main, head):
        proj = self.clone.project()
        profile = Path(self.tmp.name) / "profile"
        profile.mkdir(exist_ok=True)
        (profile / "lanes.json").write_text("{}", encoding="utf-8")
        proj.profile = profile
        results = main_precheck.judge(main, head, main_precheck.checker_for(proj), proj)
        return [r for r in results if r.name == "size-caps"]

    def branch_after_growth(self, pr_grows: bool):
        self.clone.commit(self.function_text(84), "f.py")
        old = self.clone.git("rev-parse", "HEAD")
        self.clone.git("checkout", "-q", "-b", "pr")
        pr = self.clone.commit("pr work\n", "other.txt") if not pr_grows else self.clone.commit(self.function_text(89), "f.py")
        self.clone.git("checkout", "-q", "main")
        main = self.clone.commit("main work\n", "main.txt") if pr_grows else self.clone.commit(self.function_text(89), "f.py")
        return old, main, pr

    def test_growth_main_already_has_is_not_the_pull_requests(self):
        _, main, pr = self.branch_after_growth(False)
        self.assertEqual(self.caps_of(main, pr), [])

    def test_growth_the_pull_request_adds_fails(self):
        _, main, pr = self.branch_after_growth(True)
        caps = self.caps_of(main, pr)
        self.assertEqual([c.status for c in caps], ["fail"])
        self.assertIn("big is 91 lines", caps[0].detail[0])
        self.assertIn("grown from 86", caps[0].detail[0])

    def test_a_stale_main_is_replaced_by_the_remotes_head(self):
        old, main, _ = self.branch_after_growth(False)
        self.clone.git("checkout", "-q", "-b", "later", main)
        later = self.clone.commit("later work\n", "other.txt")
        self.pulls = [{"number": 499, "head": later, "base": main, "branch": "later"}]
        proj = self.clone.project()
        proj.profile = Path(self.tmp.name) / "profile"
        proj.profile.mkdir(exist_ok=True)
        (proj.profile / "lanes.json").write_text("{}", encoding="utf-8")
        self.clone.git("checkout", "-q", "main")
        self.clone.git("merge", "-q", "--ff-only", later)

        def only_caps(repo, base):
            return [r for r in main_precheck.checker_for(proj)(repo, base) if r.name == "size-caps"]
        gh = SimpleNamespace(pulls=lambda: self.pulls)
        inbox = Path(self.tmp.name) / "inbox.json"
        for remote, expect in ((str(self.clone.root), 0), (str(Path(self.tmp.name) / "no-remote"), 1)):
            self.sent.clear()
            with mock.patch.object(main_precheck, "remote_url", return_value=remote), \
                    mock.patch.object(main_precheck.pr_review, "github_project", return_value=proj), \
                    mock.patch.object(main_precheck.pr_review, "fetch", return_value=[]), \
                    mock.patch.object(main_precheck.pr_ci, "send_texts",
                                      side_effect=lambda w, texts: self.sent.extend(texts) or ""):
                main_precheck.run(Board(Path(self.tmp.name) / f"b{expect}" / "tasks"), "havne", old, lambda: gh, inbox, check=only_caps)
            self.assertEqual(len(self.sent), expect, self.sent)

    def test_the_head_read_is_the_watched_branch_not_the_default_branch(self):
        self.clone.commit("a\n")
        self.clone.git("checkout", "-q", "-b", "other")
        other = self.clone.commit("b\n")
        self.clone.git("checkout", "-q", "main")
        watched = self.clone.git("rev-parse", "main")
        self.clone.git("symbolic-ref", "HEAD", "refs/heads/other")
        proj = self.clone.project()
        with mock.patch.object(main_precheck, "remote_url", return_value=str(self.clone.root)):
            self.assertEqual(main_precheck.trunk_head(proj, "0" * 40, "main"), watched)
            self.assertEqual(main_precheck.trunk_head(proj, "0" * 40, "other"), other)


class TrunkSha(unittest.TestCase):
    def test_the_cheap_checks_read_the_commit_of_a_dispatch_trunk_that_is_not_main(self):
        sha = "d" * 40
        cases = [("dev with a copy", "dev", (sha + "\n"), sha), ("dev with none", "dev", "", ""), ("main", "main", sha + "\n", "")]
        for name, trunk, answer, want in cases:
            with self.subTest(name):
                proj = SimpleNamespace(name="p", git=mock.Mock(return_value=answer))
                with mock.patch.object(main_precheck.dispatch_config, "load", return_value=SimpleNamespace(trunk=trunk)):
                    self.assertEqual(main_precheck.trunk_sha(proj), want)
        self.assertEqual(main_precheck.trunk_sha(None), "")
        with mock.patch.object(main_precheck.dispatch_config, "load", side_effect=main_precheck.dispatch_config.DispatchError("x")):
            self.assertEqual(main_precheck.trunk_sha(SimpleNamespace(name="p")), "")


if __name__ == "__main__":
    unittest.main()
