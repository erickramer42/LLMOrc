"""A pull request that starts conflicting with main (ADR-0084): real git merges against a bare origin, a fake inbox and script runner."""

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

from tasks import main_conflicts  # noqa: E402
from tasks.board import Board  # noqa: E402

TOP = "# Changelog\n\n## [Unreleased]\n\n### Added\n\n"
TAIL = "\n## [0.9.0] - 2026-11-01\n\n### Added\n\n- **Old:** shipped.\n"
A, B, C = "- **Alpha:** first.\n", "- **Beta:** second.\n", "- **Gamma:** third.\n"
DOC = "docs/a.md"
DOC_BASE = "one\ntwo\nthree\n"


def log(*bullets):
    return TOP + "".join(bullets) + TAIL


def git(root, *args):
    done = subprocess.run(["git", "-C", str(root), "-c", "user.name=t", "-c", "user.email=t@t", *args],
                          capture_output=True, check=True)
    return done.stdout.decode("utf-8").strip()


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

    def fork(self, base: dict, pr: dict, main: dict):
        self.commit(base)
        git(self.root, "checkout", "-q", "-b", "pr")
        head = self.commit(pr, "pr")
        git(self.root, "checkout", "-q", "main")
        return head, self.commit(main)

    def project(self):
        return SimpleNamespace(name="demo", root=self.root, github="o/r", git=lambda *a: git(self.root, *a))

    def remote(self, branch="pr") -> str:
        return git(self.origin, "rev-parse", f"refs/heads/{branch}")


def passing(repo, main):
    return []


class MainConflicts(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.addCleanup(self.tmp.cleanup)
        self.repo = Repo(Path(self.tmp.name))
        self.board = Board(Path(self.tmp.name) / "board" / "tasks")
        self.sent = []

    def handle(self, head, main, check=passing, repo="o/r", branch="pr", send=""):
        pull = {"number": 9, "head": head, "branch": branch, "head_repo": repo}
        with mock.patch.object(main_conflicts.pr_ci, "send_texts",
                               side_effect=lambda w, texts: self.sent.extend(texts) or send):
            return main_conflicts.handle(self.board, "havne", self.repo.project(), pull, main,
                                         Path(self.tmp.name) / "inbox.json", check)

    def test_markdown_only_conflicts_are_merged_and_pushed(self):
        cases = [
            ("a changelog both sides added to", {"CHANGELOG.md": log(A)},
             {"CHANGELOG.md": log(A, B)}, {"CHANGELOG.md": log(A, C)}, "CHANGELOG.md", (B, C)),
            ("a changelog.d fragment both sides appended to", {"changelog.d/n.txt": "a\n"},
             {"changelog.d/n.txt": "a\nb\n"}, {"changelog.d/n.txt": "a\nc\n"}, "changelog.d/n.txt", ("b", "c")),
            ("a doc both sides changed the same way, one with trailing spaces", {DOC: DOC_BASE},
             {DOC: "one\nTWO\nthree\n"}, {DOC: "one\nTWO  \nthree\n"}, DOC, ("TWO", "three")),
        ]
        for name, base, pr, main, path, wants in cases:
            with self.subTest(name):
                self.setUp()
                head, onto = self.repo.fork(base, pr, main)
                lines, settled = self.handle(head, onto)
                self.assertTrue(settled, lines)
                self.assertEqual(self.sent, [])
                pushed = self.repo.remote()
                self.assertNotEqual(pushed, head)
                self.assertEqual(git(self.repo.origin, "rev-list", "--parents", "-n1", pushed).split()[1:],
                                 [head, onto])
                text = git(self.repo.origin, "show", f"{pushed}:{path}")
                for want in wants:
                    self.assertIn(want, text)
                self.assertNotIn("<<<<<<<", text)
                self.assertTrue(git(self.repo.origin, "log", "-1", "--format=%s", pushed)
                                .startswith("chore(merge): merge main into pr"))

    def test_what_a_rule_cannot_merge_is_told_and_nothing_is_pushed(self):
        cases = [
            ("a code file beside a doc", {"src/a.cpp": "x\n", DOC: DOC_BASE},
             {"src/a.cpp": "y\n", DOC: "one\nTWO\nthree\n"}, {"src/a.cpp": "z\n", DOC: "one\nTWO\nthree\nfour\n"},
             "src/a.cpp", "code, not only Markdown"),
            ("a doc line both sides edited differently", {DOC: DOC_BASE},
             {DOC: "one\nTWO\nthree\n"}, {DOC: "one\n2\nthree\n"}, DOC, "two different edits"),
        ]
        for name, base, pr, main, named, why in cases:
            with self.subTest(name):
                self.setUp()
                head, onto = self.repo.fork(base, pr, main)
                lines, settled = self.handle(head, onto)
                self.assertTrue(settled, lines)
                self.assertEqual(self.repo.remote(), head)
                self.assertEqual(len(self.sent), 1, self.sent)
                for part in ("#9", head[:8], named, why, "fix-pr 9 --apply --project havne"):
                    self.assertIn(part, self.sent[0])

    def test_a_head_is_acted_on_once_and_a_new_head_again(self):
        head, onto = self.repo.fork({"src/a.cpp": "x\n"}, {"src/a.cpp": "y\n"}, {"src/a.cpp": "z\n"})
        self.handle(head, onto)
        self.handle(head, onto)
        again = self.repo.commit({"src/b.txt": "m\n"})
        self.handle(head, again)
        self.assertEqual(len(self.sent), 1)
        git(self.repo.root, "checkout", "-q", "pr")
        newer = self.repo.commit({"src/c.txt": "n\n"}, "pr")
        git(self.repo.root, "checkout", "-q", "main")
        self.handle(newer, again)
        self.assertEqual(len(self.sent), 2)

    def test_a_failing_precheck_blocks_the_push(self):
        head, onto = self.repo.fork({"CHANGELOG.md": log(A)}, {"CHANGELOG.md": log(A, B)},
                                    {"CHANGELOG.md": log(A, C)})
        failing = lambda repo, main: [SimpleNamespace(name="docs_size", status="fail", detail=["a.md: 301 lines"])]
        lines, settled = self.handle(head, onto, check=failing)
        self.assertTrue(settled, lines)
        self.assertEqual(self.repo.remote(), head)
        self.assertIn("docs_size fails: a.md: 301 lines", self.sent[0])

    def test_a_branch_in_a_fork_is_told_not_pushed(self):
        head, onto = self.repo.fork({"CHANGELOG.md": log(A)}, {"CHANGELOG.md": log(A, B)},
                                    {"CHANGELOG.md": log(A, C)})
        self.handle(head, onto, repo="someone/r")
        self.assertEqual(self.repo.remote(), head)
        self.assertIn("someone/r", self.sent[0])

    def test_an_unsent_message_is_tried_again(self):
        head, onto = self.repo.fork({"src/a.cpp": "x\n"}, {"src/a.cpp": "y\n"}, {"src/a.cpp": "z\n"})
        lines, settled = self.handle(head, onto, send="pipe closed")
        self.assertFalse(settled)
        self.assertTrue(any("unsent" in x for x in lines), lines)
        _, settled = self.handle(head, onto)
        self.assertTrue(settled)
        self.assertEqual(len(self.sent), 2)

    def test_a_push_that_fails_is_tried_three_times_then_told(self):
        head, onto = self.repo.fork({"CHANGELOG.md": log(A)}, {"CHANGELOG.md": log(A, B)},
                                    {"CHANGELOG.md": log(A, C)})
        git(self.repo.origin, "config", "receive.denyDeletes", "true")
        hook = self.repo.origin / "hooks" / "pre-receive"
        hook.write_text("#!/bin/sh\nexit 1\n", encoding="utf-8", newline="\n")
        hook.chmod(0o755)
        settled = [self.handle(head, onto)[1] for _ in range(3)]
        self.assertEqual(settled, [False, False, True])
        self.assertEqual(len(self.sent), 1)
        self.assertIn("fix-pr 9", self.sent[0])

    def test_a_push_is_refused_when_the_branch_moved_before_it_or_did_not_land_after_it(self):
        head, onto = self.repo.fork({"CHANGELOG.md": log(A)}, {"CHANGELOG.md": log(A, B)},
                                    {"CHANGELOG.md": log(A, C)})

        def moves(repo, main):
            git(self.repo.origin, "update-ref", "refs/heads/pr", onto)
            return []
        lines, settled = self.handle(head, onto, check=moves)
        self.assertFalse(settled)
        self.assertTrue(any(f"pr moved since {head[:8]}" in x for x in lines), lines)
        self.assertEqual(self.repo.remote(), onto)
        self.setUp()
        head, onto = self.repo.fork({"CHANGELOG.md": log(A)}, {"CHANGELOG.md": log(A, B)},
                                    {"CHANGELOG.md": log(A, C)})
        hook = self.repo.origin / "hooks" / "post-receive"
        hook.write_text(f"#!/bin/sh\ngit update-ref refs/heads/pr {head}\n", encoding="utf-8", newline="\n")
        hook.chmod(0o755)
        lines, settled = self.handle(head, onto)
        self.assertFalse(settled)
        self.assertTrue(any("did not land on pr" in x for x in lines), lines)


if __name__ == "__main__":
    unittest.main()
