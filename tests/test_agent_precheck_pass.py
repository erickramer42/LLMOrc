"""The pre-push pass a push's other URLs reuse: its key, its time window and when precheck stores it, on real git repos."""

import clean_env  # noqa: F401  # isort: skip
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from agent_tools import precheck_hook, precheck_pass  # noqa: E402

NOW = 1_800_000_000.0
ZERO = precheck_hook.ZERO


def git(repo, *args):
    return subprocess.run(["git", "-C", str(repo), "-c", "user.name=t", "-c", "user.email=t@t", *args],
                          check=True, capture_output=True, text=True).stdout.strip()


class Stand:
    """A stand-in for precheck's checks: counts its calls and answers a fixed status and output."""

    def __init__(self, status=0, output=(), during=None):
        self.status, self.output, self.during, self.calls = status, list(output), during, 0

    def __call__(self, lines):
        self.calls += 1
        if self.during:
            self.during()
        return self.status, list(self.output)


class Store(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.TemporaryDirectory()
        self.addCleanup(self.dir.cleanup)
        self.repo = Path(self.dir.name) / "main"
        subprocess.run(["git", "init", "-q", "-b", "main", str(self.repo)], check=True)
        self.commit("a")
        git(self.repo, "update-ref", "refs/remotes/origin/main", "HEAD")
        git(self.repo, "checkout", "-q", "-b", "feat")
        self.head = self.commit("b")
        self.repo = str(self.repo)

    def commit(self, name):
        (Path(self.repo) / name).write_text(name, encoding="utf-8")
        git(self.repo, "add", name)
        git(self.repo, "commit", "-q", "-m", name)
        return git(self.repo, "rev-parse", "HEAD")

    def line(self, sha=None, remote="c" * 40, ref="refs/heads/feat"):
        return f"{ref} {sha or self.head} {ref} {remote}"

    def run_push(self, lines, stand, clock=NOW, repo=None):
        return precheck_pass.guarded(repo or self.repo, lines, stand, clock=lambda: clock)

    def reused(self, lines, clock=NOW, repo=None):
        return precheck_pass.reuse(repo or self.repo, lines, clock=lambda: clock)

    def stored(self):
        folder = Path(git(self.repo, "rev-parse", "--path-format=absolute", "--git-common-dir")) / precheck_pass.FOLDER
        return sorted(p.name for p in folder.iterdir()) if folder.is_dir() else []

    def test_a_pass_is_reused_within_15_minutes_only_for_the_same_refs_head_and_base(self):
        cases = [("the next URL at once", 0, [self.line()], True),
                 ("14 minutes on", 14 * 60, [self.line()], True),
                 ("another remote sha", 60, [self.line(remote=ZERO)], True),
                 ("past 15 minutes", 901, [self.line()], False),
                 ("a clock behind the pass", -60, [self.line()], False),
                 ("another remote ref", 60, [f"refs/heads/feat {self.head} refs/heads/other {'c' * 40}"], False),
                 ("another local ref", 60, [self.line(ref="refs/heads/x")], False)]
        for name, later, second, want in cases:
            with self.subTest(name):
                stand = Stand()
                self.assertEqual(self.run_push([self.line()], stand), (0, []))
                self.assertEqual(self.reused(second, NOW + later), want)
                self.assertEqual(stand.calls, 1)

    def test_a_pass_stored_under_another_project_config_or_tool_is_not_reused(self):
        checks = {"checks": [{"name": "nobad", "run": "python nobad.py"}]}
        real = precheck_pass.scope("havne", checks, "", str(REPO_ROOT))
        cases = [("the same checker", real, True),
                 ("another project with no checks", precheck_pass.scope("rvweak", {}, "", str(REPO_ROOT)), False),
                 ("the same name, no checks", precheck_pass.scope("havne", {}, "", str(REPO_ROOT)), False),
                 ("another compile database", precheck_pass.scope("havne", checks, "b/compile_commands.json",
                                                                  str(REPO_ROOT)), False),
                 ("another tool root", precheck_pass.scope("havne", checks, "", self.dir.name), False),
                 ("no checker named", None, False)]
        for name, stored, want in cases:
            with self.subTest(name):
                precheck_pass.guarded(self.repo, [self.line()], Stand(), clock=lambda: NOW, scope=stored)
                self.assertEqual(precheck_pass.reuse(self.repo, [self.line()], clock=lambda: NOW, scope=real),
                                 want)
                for path in precheck_pass.where(self.repo, [self.line()], checker=stored).parent.iterdir():
                    path.unlink()

    def test_a_failing_first_run_stores_nothing_and_removes_an_older_pass(self):
        self.run_push([self.line()], Stand())
        self.assertTrue(self.reused([self.line()]))
        stand = Stand(1, ["docs_size: fail"])
        self.assertEqual(self.run_push([self.line()], stand)[0], 1)
        self.assertFalse(self.reused([self.line()]))
        self.assertEqual(self.stored(), [])

    def test_a_run_that_did_not_check_every_ref_stores_nothing(self):
        other = "e" * 40
        cases = [("a ref that is not HEAD", [self.line(), self.line(sha=other, ref="refs/heads/y")], []),
                 ("a deleted ref", [f"(delete) {ZERO} refs/heads/y {other}"], []),
                 ("an unread ref line", [f"HEAD@{{0 minutes ago}} {self.head} refs/heads/x {ZERO}"], []),
                 ("no refs at all", [], []),
                 ("a not checked note", [self.line()], ["refs/heads/y is not the checkout's HEAD: its range was not checked"]),
                 ("a not prechecked note", [self.line()], ["this push was not prechecked"])]
        for name, lines, output in cases:
            with self.subTest(name):
                self.run_push(lines, Stand(0, output))
                self.assertEqual(self.stored(), [])
                self.assertFalse(self.reused(lines))

    def test_a_worktree_that_differs_from_head_neither_stores_nor_reuses(self):
        bad = Path(self.repo) / "b"
        bad.unlink()
        self.run_push([self.line()], Stand())
        self.assertEqual(self.stored(), [])
        git(self.repo, "checkout", "--", "b")
        self.assertFalse(self.reused([self.line()]))
        self.run_push([self.line()], Stand())
        (Path(self.repo) / "untracked").write_text("x", encoding="utf-8")
        self.assertFalse(self.reused([self.line()]))

    def test_no_origin_main_stores_nothing(self):
        git(self.repo, "update-ref", "-d", "refs/remotes/origin/main")
        self.run_push([self.line()], Stand())
        self.assertEqual(self.stored(), [])

    def test_a_head_or_base_that_moves_during_the_checks_stores_nothing(self):
        def head():
            self.commit("c")

        def base():
            git(self.repo, "update-ref", "refs/remotes/origin/main", "HEAD")

        for name, move in (("HEAD", head), ("origin/main", base)):
            with self.subTest(name):
                self.run_push([self.line()], Stand(during=move))
                self.assertEqual(self.stored(), [])
                self.head = git(self.repo, "rev-parse", "HEAD")

    def test_a_moved_base_reruns(self):
        self.run_push([self.line()], Stand())
        git(self.repo, "update-ref", "refs/remotes/origin/main", "HEAD")
        self.assertFalse(self.reused([self.line()]))

    def test_another_worktree_at_the_same_head_does_not_reuse_the_pass(self):
        lane = Path(self.dir.name) / "lane"
        git(self.repo, "worktree", "add", "-q", "--detach", str(lane), self.head)
        self.run_push([self.line()], Stand())
        self.assertTrue(self.reused([self.line()]))
        self.assertFalse(self.reused([self.line()], repo=str(lane)))

    def test_a_pass_file_without_a_time_in_the_window_is_not_a_pass(self):
        self.run_push([self.line()], Stand())
        [name] = self.stored()
        path = precheck_pass.where(self.repo, [self.line()])
        self.assertEqual(path.name, name)
        for text, want in ((f"pass {int(NOW)}\n", True), ("pass\n", False), (f"fail {int(NOW)}\n", False),
                           (f"pass {int(NOW) + 3 * 86400}\n", False), ("pass soon\n", False), ("", False)):
            with self.subTest(text):
                path.write_text(text, encoding="utf-8")
                self.assertEqual(self.reused([self.line()]), want)

    def test_a_store_run_prunes_passes_out_of_the_day_and_keeps_the_rest(self):
        self.run_push([self.line()], Stand())
        folder = precheck_pass.where(self.repo, [self.line()]).parent
        bodies = {"old": f"pass {int(NOW) - 86401}\n", "recent": f"pass {int(NOW) - 3600}\n",
                  "future": f"pass {int(NOW) + 3600}\n", "junk": "pass\n"}
        for name, body in bodies.items():
            (folder / name).write_text(body, encoding="utf-8")
        self.run_push([self.line()], Stand())
        self.assertEqual(sorted(p.name for p in folder.iterdir() if len(p.name) < 64), ["recent"])


class Unread(unittest.TestCase):
    def test_a_pushed_ref_line_that_does_not_parse_fails_the_push(self):
        head, base = "a" * 40, "b" * 40
        cases = [("a ref expression with spaces", f"HEAD@{{0 minutes ago}} {head} refs/heads/x {ZERO}"),
                 ("a short remote sha", f"refs/heads/x {head} refs/heads/x 0"),
                 ("three fields", f"refs/heads/x {head} refs/heads/x")]
        for name, line in cases:
            with self.subTest(name):
                ranges, notes = precheck_hook.pushed_ranges([line, f"refs/heads/y {head} refs/heads/y {base}"], head)
                self.assertEqual(ranges, [f"origin/main..{head}"])
                self.assertEqual(len(notes), 1)
                self.assertIn("cannot read the pushed ref line", notes[0])
                status, out = precheck_hook.pre_push(".", [line], run=lambda argv, cwd, env: (0, head + "\n"),
                                                     check=lambda *a, **kw: [])
                self.assertEqual(status, 1)
                self.assertIn("push refused", out[-1])


if __name__ == "__main__":
    unittest.main()
