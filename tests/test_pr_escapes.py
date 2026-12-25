"""Tests of the escape candidates over a fixture git repository built in a temp directory (ADR-0068)."""

import clean_env  # noqa: F401  # isort: skip
import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

TESTS = Path(__file__).resolve().parent
for p in (TESTS.parent, TESTS):
    if str(p) not in sys.path:
        sys.path.insert(0, str(p))

import git_template  # noqa: E402
from tasks import pr_escapes  # noqa: E402
from tasks.projects import Project, ProjectError  # noqa: E402

IDENT = {"GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@example.com",
         "GIT_COMMITTER_NAME": "t", "GIT_COMMITTER_EMAIL": "t@example.com",
         "GIT_AUTHOR_DATE": "2026-12-01T00:00:00Z", "GIT_COMMITTER_DATE": "2026-12-01T00:00:00Z"}


class Repo:
    def __init__(self, root: Path, init: bool = True):
        self.root = root
        if init:
            self.git("init", "-q", "-b", "main")

    def git(self, *args):
        out = subprocess.run(["git", "-C", str(self.root), *args], capture_output=True, check=True,
                             env={**os.environ, **IDENT})
        return out.stdout.decode("utf-8").strip()

    def commit(self, subject, **files):
        for name, text in files.items():
            (self.root / name).write_text(text, encoding="utf-8")
        self.git("add", "-A")
        self.git("commit", "-q", "-m", subject)
        return self.git("rev-parse", "HEAD")


TEMPLATE = {}


def _build_history(folder: Path) -> dict:
    r = Repo(folder)
    shas = {}
    r.commit("chore: seed", seed="s\n")
    shas["pr1"] = r.commit("feat(a): add a (#1)", a="a1\na2\na3\n")
    shas["pr2"] = r.commit("feat(b): add b (#2)", b="b1\nb2\n")
    r.git("checkout", "-q", "-b", "topic")
    shas["branch"] = r.commit("feat(c): add c", c="c1\nc2\n")
    r.git("checkout", "-q", "main")
    r.git("merge", "-q", "--no-ff", "-m", "Merge pull request #3 from o/topic", "topic")
    shas["fix_a"] = r.commit("fix(a): repair a2", a="a1\nA2\na3\n")
    shas["chore_b"] = r.commit("chore(b): reword b", b="b1\nB2\n")
    shas["add_only"] = r.commit("fix(b): append", b="b1\nB2\nb3\n")
    shas["fix_c"] = r.commit("fix(c)!: repair c1 and a3 (#4)", c="C1\nc2\n", a="a1\nA2\nA3\n")
    shas["fix_rm"] = r.commit("fix: drop c", c="")
    (folder / "c").unlink()
    r.commit("fix: remove file c (#5)")
    return shas


class EscapeTests(unittest.TestCase):

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        folder, shas = git_template.build_once(TEMPLATE, "history", _build_history)
        git_template.copy_into(folder, Path(tmp.name))
        self.repo = Repo(Path(tmp.name), init=False)
        self.proj = Project(name="demo", root=Path(tmp.name))
        for name, sha in shas.items():
            setattr(self, name, sha)

    def found(self, approved):
        return pr_escapes.candidates(self.proj, "main", approved)

    def test_a_later_fix_whose_removed_lines_blame_to_the_pr_is_a_candidate(self):
        got = self.found([1, 2, 3, 4])
        self.assertEqual(got[1], [self.fix_a, self.fix_c])
        self.assertEqual(got[2], [])

    def test_each_candidate_names_the_paths_whose_lines_blame_to_the_pull_request(self):
        got = pr_escapes.candidate_paths(self.proj, "main", [1, 3])
        self.assertEqual(got[1], {self.fix_a: {"a"}, self.fix_c: {"a"}})
        self.assertEqual(got[3], {self.fix_c: {"c"}, self.fix_rm: {"c"}})

    def test_a_merge_commit_pull_request_owns_its_branch_commits(self):
        self.assertEqual(self.found([3])[3], [self.fix_c, self.fix_rm])

    def test_a_pull_request_is_not_a_candidate_of_itself(self):
        got = self.found([1, 4])
        self.assertEqual(got[4], [self.fix_rm])
        self.assertIn(self.fix_c, got[1])

    def test_only_merged_approved_pull_requests_are_checked(self):
        self.assertEqual(sorted(self.found([1, 99])), [1])

    def test_a_conventional_fix_type_is_required(self):
        self.assertNotIn(self.chore_b, self.found([2])[2])
        self.assertEqual(self.found([2])[2], [])

    def test_added_lines_alone_blame_nothing(self):
        self.assertNotIn(self.add_only, sum(self.found([1, 2, 3, 4]).values(), []))

    def test_removed_ranges_read_the_old_side_of_zero_context_hunks(self):
        diff = ("diff --git a/x b/x\n--- a/x\n+++ b/x\n@@ -3,2 +3 @@\n-- not a header\n-b\n+c\n"
                "@@ -9 +8,0 @@\n-d\n@@ -12,0 +12 @@\n+e\ndiff --git a/n b/n\n--- /dev/null\n+++ b/n\n"
                "@@ -0,0 +1 @@\n+f\n")
        self.assertEqual(pr_escapes.removed_ranges(diff), {"x": [(3, 4), (9, 9)]})

    def test_approved_by_pool_takes_the_last_review_of_a_pool_read(self):
        def rec(pr, task, event, at):
            return {"pr": pr, "task_id": task, "review": {"event": event, "posted_utc": at}}
        records = [rec(1, "t1", "APPROVE", "2026-12-05T10:00:00Z"),
                   rec(1, "t2", "REQUEST_CHANGES", "2026-12-06T10:00:00Z"),
                   rec(2, "t1", "REQUEST_CHANGES", "2026-12-05T10:00:00Z"),
                   rec(2, "t1", "APPROVE", "2026-12-07T10:00:00Z"),
                   rec(3, "t9", "APPROVE", "2026-12-07T10:00:00Z"),
                   {"pr": 4, "task_id": "t1", "review": None}]
        self.assertEqual(pr_escapes.approved_by_pool(records, {"t1", "t2"}),
                         {2: "2026-12-07T10:00:00Z"})

    def test_escapes_count_only_from_labels_and_per_pull_request_and_fix_pair(self):
        found = {1: ["aaaaaaa1", "bbbbbbb2"], 2: ["bbbbbbb2"], 3: []}
        plain = pr_escapes.summarize(found, None)
        self.assertEqual((plain["candidate_fixes"], plain["candidate_pairs"],
                          plain["prs_with_candidates"], plain["labels"]), (2, 3, 2, None))
        marked = pr_escapes.summarize(found, {"escaped": {(1, "bbbbbbb")}, "not_escaped": {(1, "aaaaaaa")}})
        self.assertEqual(marked["labels"], {"escaped_pairs": 1, "not_escaped_pairs": 1,
                                            "unlabeled_pairs": 1, "prs_with_an_escape": 1})

    def test_a_broad_fix_escaped_for_one_pull_request_is_not_escaped_for_the_others(self):
        found = self.found([1, 3])
        self.assertIn(self.fix_c, found[1])
        self.assertIn(self.fix_c, found[3])
        labels = {"escaped": {(1, self.fix_c[:7])}, "not_escaped": {(3, self.fix_c[:7])}}
        got = pr_escapes.summarize(found, labels)["labels"]
        self.assertEqual((got["escaped_pairs"], got["not_escaped_pairs"], got["prs_with_an_escape"]),
                         (1, 1, 1))
        self.assertEqual(got["unlabeled_pairs"], 2)

    def test_a_labels_file_is_checked(self):
        path = self.repo.root / "labels.json"
        flat = '{"escaped": ["abcdef0"]}'
        for text in ("not json", "[]", '{"escapes": []}', '{"escaped": [{"pr": 1, "fix": "abc"}]}',
                     '{"escaped": [{"pr": true, "fix": "abcdef0"}]}', '{"escaped": [{"fix": "abcdef0"}]}',
                     '{"escaped": [{"pr": 1, "fix": "abcdef0"}], '
                     '"not_escaped": [{"pr": 1, "fix": "abcdef0123"}]}', flat):
            path.write_text(text, encoding="utf-8")
            with self.subTest(text=text), self.assertRaises(ProjectError):
                pr_escapes.read_labels(path)
        path.write_text(flat, encoding="utf-8")
        with self.assertRaisesRegex(ProjectError, '"pr": 231, "fix": "89b7782"'):
            pr_escapes.read_labels(path)
        path.write_text(json.dumps({"escaped": [{"pr": 1, "fix": "abcdef0"}]}), encoding="utf-8")
        self.assertEqual(pr_escapes.read_labels(path),
                         {"escaped": {(1, "abcdef0")}, "not_escaped": set()})


class RefreshTests(unittest.TestCase):

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        (Path(tmp.name) / "origin").mkdir()
        self.origin = Repo(Path(tmp.name) / "origin")
        self.origin.commit("chore: seed", seed="s\n")
        self.clone = Path(tmp.name) / "clone"
        subprocess.run(["git", "clone", "-q", str(self.origin.root), str(self.clone)], check=True,
                       env={**os.environ, **IDENT}, capture_output=True)
        self.proj = Project(name="demo", root=self.clone)

    def tip(self, ref):
        return self.proj.git("rev-parse", ref).strip()

    def test_an_origin_ref_is_fetched_and_no_other_ref_is_written(self):
        new = self.origin.commit("fix: later", seed="t\n")
        self.origin.git("branch", "other")
        self.assertIsNone(pr_escapes.refresh(self.proj, "origin/main"))
        self.assertEqual(self.tip("origin/main"), new)
        self.assertEqual(self.proj.git("branch", "-r", "--list", "origin/other").strip(), "")

    def test_a_local_ref_is_not_fetched(self):
        self.origin.commit("fix: later", seed="t\n")
        before = self.tip("origin/main")
        self.assertIsNone(pr_escapes.refresh(self.proj, "main"))
        self.assertEqual(self.tip("origin/main"), before)

    def test_a_failed_fetch_returns_why_instead_of_raising(self):
        self.proj.git("remote", "set-url", "origin", str(self.clone / "nowhere"))
        why = pr_escapes.refresh(self.proj, "origin/main")
        self.assertIn("does not appear to be a git repository", why)
        self.assertEqual(why.splitlines(), [why])


if __name__ == "__main__":
    unittest.main()
