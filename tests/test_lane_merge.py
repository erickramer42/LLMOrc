"""A lane's pull request behind main merged with main and pushed with no model, or held when a doc would go over its line cap (ADR-0143, ADR-0078): real git against a bare origin, fake lanes, jobs and inbox."""

import clean_env  # noqa: F401  # isort: skip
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

from agent_tools.precheck import Result  # noqa: E402
from tasks import lane_merge, main_precheck  # noqa: E402
from tasks.board import Board  # noqa: E402

DOC = "docs/adr/flash.md"
CAP = 300
LANE = ([("havne2", "flash notes #522")], [])


def git(root, *args):
    done = subprocess.run(["git", "-C", str(root), "-c", "user.name=t", "-c", "user.email=t@t", *args],
                          capture_output=True, check=True)
    return done.stdout.decode("utf-8").strip()


def lines(n, tag="x"):
    return "".join(f"{tag}{i}\n" for i in range(n))


def doc_check(repo, main):
    """docs_size fails a doc over the cap, read from the tree the checks run in."""
    n = len((Path(repo) / DOC).read_text(encoding="utf-8").splitlines())
    if n > CAP:
        return [Result("docs_size.py check", "fail", [f"{DOC}: {n} lines, limit {CAP}"])]
    return [Result("docs_size.py check", "pass", [])]


class Repo:
    def __init__(self, tmp: Path):
        self.origin, self.root = tmp / "origin.git", tmp / "clone"
        subprocess.run(["git", "init", "-q", "--bare", "-b", "main", str(self.origin)], check=True)
        self.root.mkdir()
        git(self.root, "init", "-q", "-b", "main")
        git(self.root, "remote", "add", "origin", str(self.origin))

    def commit(self, files: dict, branch: str = "main") -> str:
        for path, text in files.items():
            target = self.root / path
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text(text, encoding="utf-8", newline="")
        git(self.root, "add", "-A")
        git(self.root, "commit", "-q", "-m", "c")
        git(self.root, "push", "-q", "origin", f"HEAD:refs/heads/{branch}")
        return git(self.root, "rev-parse", "HEAD")

    def fork(self, base_n: int, pr_n: int, main_n: int):
        """A doc of base_n lines; the branch appends to pr_n lines, main prepends to main_n lines."""
        base = lines(base_n)
        self.commit({DOC: base})
        git(self.root, "checkout", "-q", "-b", "pr")
        head = self.commit({DOC: base + lines(pr_n - base_n, "p")}, "pr")
        git(self.root, "checkout", "-q", "main")
        return head, self.commit({DOC: lines(main_n - base_n, "m") + base})

    def fork_files(self, pr_file: str, main_file: str):
        """Two files; the branch changes pr_file, main changes main_file: they share a file only when the names match."""
        self.commit({"a.md": lines(5), "b.md": lines(5)})
        git(self.root, "checkout", "-q", "-b", "pr")
        head = self.commit({pr_file: lines(5) + lines(1, "p")}, "pr")
        git(self.root, "checkout", "-q", "main")
        return head, self.commit({main_file: lines(2, "m") + lines(5)})

    def project(self, merge_main=True):
        root = self.root

        def run_git(*args, cwd=None):
            try:
                return git(cwd or root, *args)
            except subprocess.CalledProcessError as exc:
                raise main_precheck.ProjectError(exc.stderr.decode("utf-8", "replace")) from None
        return SimpleNamespace(name="demo", root=root, github="o/r", git=run_git, merge_main=merge_main,
                               resolve=lambda s: git(root, "rev-parse", s))

    def remote(self, branch="pr") -> str:
        return git(self.origin, "rev-parse", f"refs/heads/{branch}")


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.addCleanup(self.tmp.cleanup)
        self.repo = Repo(Path(self.tmp.name))
        self.board = Board(Path(self.tmp.name) / "board" / "tasks")
        self.inbox = Path(self.tmp.name) / "inbox.json"
        self.sent, self.lanes, self.cfg, self.jobs, self.busy = [], LANE, None, [], None
        for target, new in (("tasks.lane_merge.owner.lanes_for", lambda proj, branch, number: self.lanes),
                            ("tasks.lane_merge.dispatch_orphan.holding", self.holding),
                            ("tasks.lane_merge.dispatch_event.load", lambda board, project: self.cfg),
                            ("tasks.lane_merge.dispatch_state.read_all", lambda state_dir: self.jobs),
                            ("tasks.main_precheck.pr_ci.send_texts",
                             lambda where, texts: self.sent.extend(texts) or "")):
            patch = mock.patch(target, new)
            patch.start()
            self.addCleanup(patch.stop)

    def holding(self, proj, number, branch):
        if isinstance(self.busy, Exception):
            raise self.busy
        return self.busy

    def pull(self, head, **over):
        return {"number": 522, "head": head, "branch": "pr", "head_repo": "o/r", "base_ref": "main", "draft": False,
                **over}

    def step(self, pull, main, results, pulls="self", merge_main=True):
        """pulls: the open pull requests; by default the pull request alone, so it is next in merge order."""
        pulls = [pull] if pulls == "self" else pulls
        return lane_merge.step(self.board, "havne", self.repo.project(merge_main), pull, main, results, self.inbox,
                               pulls=pulls)


class LaneMerge(Base):
    def test_a_lane_pull_request_behind_main_takes_main_and_the_lane_is_told(self):
        head, main = self.repo.fork(10, 12, 11)
        lines_out, held = self.step(self.pull(head), main, doc_check(str(self.repo.root), main))
        self.assertEqual(held, {})
        pushed = self.repo.remote()
        self.assertNotEqual(pushed, head, lines_out)
        self.assertEqual(git(self.repo.origin, "rev-list", "--parents", "-n1", pushed).split()[1:], [head, main])
        self.assertEqual(git(self.repo.origin, "log", "-1", "--format=%s", pushed), "chore(merge): merge main into pr")
        self.assertEqual(len(self.sent), 1)
        self.assertIn(pushed[:12], self.sent[0])
        self.assertIn("pull it before your next push", self.sent[0])

    def test_a_merge_that_puts_a_doc_over_its_cap_is_held_and_warned_of(self):
        head, main = self.repo.fork(290, 296, 298)
        results = [Result("docs_size.py check", "fail", [f"{DOC}: 304 lines, limit {CAP}"])]
        lines_out, held = self.step(self.pull(head), main, results)
        self.assertEqual(self.repo.remote(), head, "nothing is pushed")
        self.assertEqual(len(held), 1, lines_out)
        text = next(iter(held.values()))
        self.assertIn("line cap", text)
        self.assertIn(DOC, text)
        self.assertIn("Fix:", text)

    def test_a_lane_s_draft_behind_main_is_merged(self):
        head, main = self.repo.fork(10, 12, 11)
        lines_out, held = self.step(self.pull(head, draft=True), main, doc_check(str(self.repo.root), main))
        self.assertEqual(held, {})
        self.assertEqual(git(self.repo.origin, "rev-list", "--parents", "-n1", self.repo.remote()).split()[1:],
                         [head, main], lines_out)

    def test_a_doc_already_over_its_cap_at_main_is_not_held(self):
        head, main = self.repo.fork(290, 292, 305)
        results = doc_check(str(self.repo.root), main)
        self.assertEqual(results[0].status, "fail", "main's page is over its cap")
        lines_out, held = self.step(self.pull(head), main, results)
        self.assertEqual((self.repo.remote(), held), (head, {}))
        self.assertIn("fails its checks", lines_out[0])
        self.assertNotIn("line cap", lines_out[0])

    def test_a_cap_check_that_could_not_run_is_not_merged_and_named_never_held(self):
        head, main = self.repo.fork(10, 12, 11)
        cases = [Result("docs_size.py check", "warn", ["cannot run scripts/docs_size.py: no such file"]),
                 Result("docs_size.py check", "error", ["did not run: exit 2; no output"])]
        for result in cases:
            with self.subTest(result.status):
                lines_out, held = self.step(self.pull(head), main, [result])
                self.assertEqual((self.repo.remote(), held), (head, {}))
                self.assertIn("not merged, a check could not run: docs_size.py check", lines_out[0])
                self.assertIn(result.detail[0], lines_out[0])
        self.assertEqual(self.sent, [])

    def test_a_docs_size_line_of_a_page_within_its_cap_does_not_hold(self):
        within = f"{DOC}: 280 lines, within the cap: lower the ratchet by removing its RATCHET entry"
        self.assertEqual(lane_merge.doc_caps([Result("docs_size.py check", "fail", [within])]), [])
        ratchet = f"{DOC}: 413 lines, over its ratchet of 412: it can't grow"
        self.assertEqual(lane_merge.over_cap(ratchet), (DOC, 412))
        self.assertEqual(lane_merge.over_cap(f"{DOC}: 304 lines, over the 300-line cap: fold"), (DOC, 300))

    def test_a_size_caps_doc_line_holds_and_a_code_line_does_not(self):
        doc = Result("size-caps", "warn", [f"{DOC}: 305 lines, over the doc page cap of 300 and grown from 298: x"])
        code = Result("size-caps", "fail", ["tasks/a.py: 1001 lines, over the file cap of 1000 and grown from 990: x"])
        self.assertEqual(lane_merge.doc_caps([doc, code]), [doc.detail[0]])
        self.assertEqual(lane_merge.doc_caps([Result("docs_size.py check", "pass", [])]), [])

    def test_what_is_not_a_lane_s_behind_main_pull_request_is_left_alone(self):
        head, main = self.repo.fork(10, 12, 11)
        passed = doc_check(str(self.repo.root), main)
        dispatched = SimpleNamespace(state_dir=Path(self.tmp.name))
        cases = [("no lane names it", {}, dict(lanes=([], []))),
                 ("a dispatch job's record names it", {},
                  dict(cfg=dispatched, jobs=[{"pr": 522, "branch": "pr", "round": 0, "state": "pushed"}])),
                 ("a branch in a fork", {"head_repo": "someone/r"}, {}),
                 ("a pull request on another base", {"base_ref": "dev"}, {})]
        for name, over, state in cases:
            with self.subTest(name):
                self.lanes, self.cfg, self.jobs = state.get("lanes", LANE), state.get("cfg"), state.get("jobs", [])
                self.assertEqual(self.step(self.pull(head, **over), main, passed), ([], {}))
                self.assertEqual(self.repo.remote(), head)
        with self.subTest("a head that already has main"):
            self.lanes, self.cfg, self.jobs = LANE, None, []
            self.assertEqual(self.step(self.pull(main), main, passed), ([], {}))

    def test_a_failing_merged_tree_or_a_moved_branch_is_not_pushed(self):
        head, main = self.repo.fork(10, 12, 11)
        failed = [Result("comment_check.py", "fail", ["tasks/a.py:3 a comment"])]
        lines_out, held = self.step(self.pull(head), main, failed)
        self.assertEqual((self.repo.remote(), held), (head, {}))
        self.assertIn("fails its checks", lines_out[0])
        git(self.repo.root, "checkout", "-q", "pr")
        moved = self.repo.commit({"other.md": "a\n"}, "pr")
        lines_out, _ = self.step(self.pull(head), main, doc_check(str(self.repo.root), main))
        self.assertEqual(self.repo.remote(), moved)
        self.assertIn("moved", lines_out[0])
        self.assertEqual(self.sent, [])


class WhenToMerge(Base):
    """Main goes into a lane's pull request only for a project that turns it on, when it is needed and no lane is busy
    on it: each push restarts the project's full CI."""

    def earlier(self, base_ref="main"):
        return {"number": 500, "branch": "other", "base_ref": base_ref, "head": "0" * 40}

    def merged(self, head, lines_out):
        return git(self.repo.origin, "rev-list", "--parents", "-n1", self.repo.remote()).split()[0] != head

    def test_the_setting_is_off_unless_a_project_sets_it(self):
        from tasks import projects
        self.assertFalse(projects.Project(name="p", root=Path(".")).merge_main)
        self.assertEqual(projects._flag(True, "merge_main", "p"), True)
        with self.assertRaises(projects.ProjectError):
            projects._flag("yes", "merge_main", "p")
        head, main = self.repo.fork(10, 12, 11)
        out = self.step(self.pull(head), main, doc_check(str(self.repo.root), main), merge_main=False)
        self.assertEqual((out, self.repo.remote(), self.sent), (([], {}), head, []))

    def test_a_pull_request_next_in_merge_order_is_merged_though_main_shares_no_file(self):
        head, main = self.repo.fork_files("a.md", "b.md")
        pull = self.pull(head)
        for name, pulls in (("alone", [pull]), ("a lower one goes to another base", [self.earlier("dev"), pull]),
                            ("only higher ones", [pull, {**self.earlier(), "number": 600}])):
            with self.subTest(name):
                lines_out, _ = self.step(pull, main, [], pulls)
                self.assertTrue(self.merged(head, lines_out), lines_out)
                git(self.repo.origin, "update-ref", "refs/heads/pr", head)

    def test_a_pull_request_behind_a_lower_one_waits_unless_main_changed_a_file_it_changes(self):
        head, main = self.repo.fork_files("a.md", "b.md")
        pull = self.pull(head)
        self.assertEqual(self.step(pull, main, [], [self.earlier(), pull]), ([], {}))
        self.assertEqual((self.repo.remote(), self.sent), (head, []))

    def test_main_changing_a_file_the_pull_request_changes_merges_it_out_of_order(self):
        head, main = self.repo.fork_files("a.md", "a.md")
        pull = self.pull(head)
        lines_out, _ = self.step(pull, main, [], [self.earlier(), pull])
        self.assertNotEqual(self.repo.remote(), head, lines_out)
        self.assertEqual(len(self.sent), 1)

    def test_a_busy_lane_on_the_pull_request_keeps_main_out_even_when_it_is_next(self):
        head, main = self.repo.fork(10, 12, 11)
        self.busy = "lane havne2 holds pr"
        out = self.step(self.pull(head), main, doc_check(str(self.repo.root), main))
        self.assertEqual((out, self.repo.remote(), self.sent), (([], {}), head, []))
        self.busy = None
        self.step(self.pull(head), main, doc_check(str(self.repo.root), main))
        self.assertNotEqual(self.repo.remote(), head, "an idle lane's pull request is merged")

    def test_lanes_that_cannot_be_read_are_not_merged_over(self):
        head, main = self.repo.fork(10, 12, 11)
        self.busy = lane_merge.dispatch_orphan.lane_status.LaneStatusError("no status")
        lines_out, held = self.step(self.pull(head), main, doc_check(str(self.repo.root), main))
        self.assertEqual((self.repo.remote(), held), (head, {}))
        self.assertIn("not merged", lines_out[0])


class ThroughMainPrecheck(Base):
    """The hook as main_ci passes it: the held warning goes out with the cap failure in one message, once."""

    def run_once(self, main, pulls):
        gh = SimpleNamespace(pulls=lambda: pulls)
        with mock.patch.object(main_precheck.pr_review, "github_project", return_value=self.repo.project()), \
                mock.patch.object(main_precheck.pr_review, "fetch", return_value=[]), \
                mock.patch.object(main_precheck, "trunk_head", side_effect=lambda proj, known, branch: known):
            return main_precheck.run(self.board, "havne", main, lambda: gh, self.inbox, check=doc_check,
                                     merge=lane_merge.step)

    def test_the_522_case_is_warned_once_and_a_clean_one_merged_once(self):
        head, main = self.repo.fork(290, 296, 298)
        self.run_once(main, [self.pull(head)])
        self.assertEqual(self.repo.remote(), head)
        self.assertEqual(len(self.sent), 1)
        self.assertIn("docs_size", self.sent[0])
        self.assertIn("not merged into pr with no model", self.sent[0])
        self.run_once(main, [self.pull(head)])
        self.assertEqual(len(self.sent), 1, "the same warning at the same commits stays quiet")

    def test_a_clean_merge_is_pushed_once(self):
        head, main = self.repo.fork(10, 12, 11)
        out = self.run_once(main, [self.pull(head)])
        pushed = self.repo.remote()
        self.assertNotEqual(pushed, head, out)
        self.run_once(main, [self.pull(pushed)])
        self.assertEqual(self.repo.remote(), pushed)
        self.assertEqual(len(self.sent), 1)


if __name__ == "__main__":
    unittest.main()
