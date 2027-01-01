"""agent_tools restack on temporary git repositories that reproduce a stack whose parent pull request was squash-merged."""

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
from types import SimpleNamespace
from unittest import mock

REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from agent_tools import __main__ as cli  # noqa: E402
from agent_tools import restack  # noqa: E402

GITHUB = "owner/repo"
IDENTITY = {"GIT_AUTHOR_NAME": "Ann Author", "GIT_AUTHOR_EMAIL": "ann@example.com",
            "GIT_COMMITTER_NAME": "Cy Committer", "GIT_COMMITTER_EMAIL": "cy@example.com"}
LINES = "".join(f"line {i}\n" for i in range(1, 21))


def git(cwd: Path, *args: str, data: str | None = None) -> str:
    out = subprocess.run(["git", "-C", str(cwd), *args], capture_output=True, check=False,
                         input=data.encode() if data else None, env=dict(os.environ, **IDENTITY))
    if out.returncode:
        raise AssertionError(f"git {args}: {out.stderr.decode()}")
    return out.stdout.decode().strip()


def commit(cwd: Path, files: dict, message: str) -> str:
    for name, text in files.items():
        (cwd / name).write_text(text, encoding="utf-8", newline="")
    git(cwd, "add", "-A")
    git(cwd, "commit", "-q", "-m", message)
    return git(cwd, "rev-parse", "HEAD")


class FakeGh:
    def __init__(self, pulls: list):
        self.pulls, self.read_bytes, self.paths = pulls, 0, []

    def json(self, path: str):
        self.paths.append(path)
        return self.pulls


def old_pr(number: int = 217, state: str = "open", base: str = "feat/parent") -> dict:
    return {"number": number, "title": "feat: the child", "body": "What changed.", "state": state,
            "merged_at": None, "base": {"ref": base}, "head": {"repo": {"full_name": GITHUB}}}


class RestackTest(unittest.TestCase):
    def setUp(self):
        self.root = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.root, ignore_errors=True)
        self.remote, self.work = self.root / "remote.git", self.root / "work"
        subprocess.run(["git", "init", "-q", "--bare", "-b", "main", str(self.remote)], check=True)
        subprocess.run(["git", "init", "-q", "-b", "main", str(self.work)], check=True)
        git(self.work, "remote", "add", "origin", str(self.remote))
        commit(self.work, {"a.txt": LINES, "b.txt": "b\n"}, "chore: base")
        patcher = mock.patch.dict(os.environ, IDENTITY)
        patcher.start()
        self.addCleanup(patcher.stop)

    def stack(self) -> None:
        """main <- parent (p1, p2) <- child (c1, c2), as a stack of two pull requests."""
        git(self.work, "checkout", "-q", "-b", "feat/parent")
        commit(self.work, {"a.txt": LINES.replace("line 1\n", "parent 1\n")}, "feat: p1")
        commit(self.work, {"p.txt": "p\n"}, "feat: p2")
        git(self.work, "checkout", "-q", "-b", "feat/child")
        commit(self.work, {"c.txt": "c\n"}, "feat: c1")
        commit(self.work, {"d.txt": "d\n"}, "feat: c2")
        git(self.work, "checkout", "-q", "main")

    def squash(self, moved: bool = False) -> str:
        """main takes the parent as one squash commit, after a commit of its own when moved."""
        if moved:
            commit(self.work, {"a.txt": LINES.replace("line 20\n", "main 20\n")}, "fix: main moves")
        git(self.work, "merge", "-q", "--squash", "feat/parent")
        git(self.work, "commit", "-q", "-m", "feat: the parent (#216)")
        return git(self.work, "rev-parse", "HEAD")

    def push_all(self) -> None:
        git(self.work, "push", "-q", "origin", "main", "feat/parent", "feat/child")

    def refs(self) -> str:
        return git(self.remote, "for-each-ref", "--format=%(refname) %(objectname)")

    def plan(self, pulls=None, **kw) -> restack.Plan:
        gh = FakeGh([old_pr()] if pulls is None else pulls)
        return restack.build(str(self.work), gh, GITHUB, kw.get("branch", "feat/child"), "main", kw.get("name"), "origin")

    def run_cli(self, *args: str, pulls=None) -> tuple:
        out, err = io.StringIO(), io.StringIO()
        proj = SimpleNamespace(root=self.work, github=GITHUB, github_host="github.com", name="p")
        gh = FakeGh([old_pr()] if pulls is None else pulls)
        with mock.patch.object(cli.review, "project", return_value=proj), \
                mock.patch.object(cli.ci, "Gh", return_value=gh), \
                contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            status = cli.main(["restack", *args])
        return status, out.getvalue(), err.getvalue()

    def test_a_squash_merged_parent_is_dropped_by_blobs(self):
        self.stack()
        squash = self.squash()
        self.push_all()
        before = self.refs()
        plan = self.plan()
        self.assertEqual([(c.subject, c.state) for c in plan.commits],
                         [("feat: p1", "drop"), ("feat: p2", "drop"), ("feat: c1", "keep"), ("feat: c2", "keep")])
        self.assertEqual(plan.squash.sha, squash)
        self.assertIn("already in", plan.commits[0].why)
        self.assertIn("the parent (#216)", plan.commits[0].why)
        self.assertEqual(git(self.work, "log", "--format=%s", f"main..{plan.tip}"), "feat: c2\nfeat: c1")
        self.assertEqual(git(self.work, "rev-parse", f"{plan.tip}~2"), squash)
        self.assertEqual(self.refs(), before)

    def test_a_squash_after_main_moved_is_dropped_by_patch_id(self):
        self.stack()
        self.squash(moved=True)
        self.push_all()
        plan = self.plan()
        self.assertEqual([c.state for c in plan.commits], ["drop", "drop", "keep", "keep"])

    def test_commits_cherry_picked_one_by_one_are_dropped_by_patch(self):
        self.stack()
        commit(self.work, {"b.txt": "main\n"}, "fix: main moves")
        for sha in git(self.work, "rev-list", "--reverse", "main..feat/parent").split():
            git(self.work, "cherry-pick", sha)
        self.push_all()
        plan = self.plan()
        self.assertEqual([c.state for c in plan.commits], ["drop", "drop", "keep", "keep"])
        self.assertIn("already in", plan.commits[0].why)
        self.assertIn("same patch as", plan.commits[1].why)

    def test_the_replay_keeps_author_and_message(self):
        self.stack()
        self.squash()
        self.push_all()
        plan = self.plan()
        self.assertEqual(git(self.work, "log", "-1", "--format=%an <%ae>|%cn|%B", plan.tip).strip(),
                         "Ann Author <ann@example.com>|Cy Committer|feat: c2")
        self.assertEqual(git(self.work, "show", f"{plan.tip}:c.txt"), "c")

    def test_dry_run_prints_kept_and_dropped_and_pushes_nothing(self):
        self.stack()
        self.squash()
        self.push_all()
        before = self.refs()
        status, out, _ = self.run_cli("feat/child")
        self.assertEqual(status, 0)
        for line in ("2 kept, 2 dropped", "drop  ", "keep  ", "replay clean: 2 commits as feat/child-restack",
                     "old pull request #217", "close it by hand", "dry run: nothing pushed"):
            self.assertIn(line, out)
        self.assertEqual(self.refs(), before)

    def test_push_and_open_pull_refuse_text_the_message_rules_hit_and_run_no_git_or_gh(self):
        run = mock.Mock()
        for name, old in (("a title", {"number": 3, "title": "A robust fix", "body": "Keeps it."}),
                          ("a body", {"number": 3, "title": "fix: keep it", "body": "Generated " + "with an AI tool"})):
            plan = SimpleNamespace(old=old, onto="dev", name="x-2", tip="a" * 40)
            for step, args in ((restack.open_pull, ("o/r", plan, run)), (restack.push, ("repo", plan, "origin", "o/r"))):
                with self.subTest(name), mock.patch.object(restack.stop_writes, "check"), \
                        mock.patch.object(restack, "_git") as git_run, mock.patch.object(restack, "_remote_ref") as ref, \
                        self.assertRaisesRegex(restack.RestackError, "refused, nothing pushed or opened: .*fix the text of #3"):
                    step(*args)
                git_run.assert_not_called()
                ref.assert_not_called()
        run.assert_not_called()

    def test_apply_pushes_a_fresh_branch_and_opens_the_pull_request_with_the_old_text(self):
        self.stack()
        self.squash()
        self.push_all()
        main_before = git(self.remote, "rev-parse", "main")
        opened = subprocess.CompletedProcess([], 0, b"https://example.test/pull/230\n", b"")
        def fake(args, **kw):
            return opened if args[0] == "gh" else _real(args, **kw)

        with mock.patch.object(restack.subprocess, "run", side_effect=fake) as run:
            status, out, _ = self.run_cli("feat/child", "--apply")
        call = next(c for c in run.call_args_list if c.args[0][:3] == ["gh", "pr", "create"])
        self.assertEqual(status, 0)
        self.assertEqual(git(self.remote, "rev-parse", "main"), main_before)
        self.assertIn("pushed ", out)
        self.assertIn("opened https://example.test/pull/230", out)
        self.assertEqual(git(self.remote, "log", "--format=%s", "main..feat/child-restack"), "feat: c2\nfeat: c1")
        args = call.args[0]
        self.assertEqual(args[args.index("--title") + 1], "feat: the child")
        self.assertEqual(args[args.index("--base") + 1], "main")
        self.assertTrue(call.kwargs["input"].decode().startswith("What changed.\n\nReplaces #217"))

    def test_a_conflict_stops_naming_files_and_pushes_nothing(self):
        self.stack()
        self.squash()
        git(self.work, "checkout", "-q", "feat/child")
        commit(self.work, {"b.txt": "child\n"}, "feat: c3")
        git(self.work, "checkout", "-q", "main")
        commit(self.work, {"b.txt": "main\n"}, "fix: main takes b")
        self.push_all()
        before = self.refs()
        status, out, _ = self.run_cli("feat/child", "--apply")
        self.assertEqual(status, 1)
        self.assertIn('stopped at', out)
        self.assertIn("conflicts in b.txt", out)
        self.assertIn("nothing pushed", out)
        self.assertEqual(self.refs(), before)
        self.assertEqual(git(self.work, "status", "--porcelain"), "")

    def test_a_branch_the_target_already_holds_has_nothing_to_replay(self):
        self.stack()
        git(self.work, "merge", "-q", "--squash", "feat/child")
        git(self.work, "commit", "-q", "-m", "feat: both (#230)")
        self.push_all()
        before = self.refs()
        status, out, _ = self.run_cli("feat/child", "--apply")
        self.assertEqual(status, 0)
        self.assertIn("nothing to replay", out)
        self.assertEqual(self.refs(), before)

    def test_misuse_names_the_fix(self):
        self.stack()
        self.squash()
        self.push_all()
        git(self.work, "push", "-q", "origin", "feat/child:feat/child-restack")
        cases = [(["feat/child"], "already has feat/child-restack", "--name"),
                 (["feat/child", "--name", "main"], "pass a fresh name", ""),
                 (["feat/child", "--name", "bad name"], "not a branch name", ""),
                 (["nope"], "neither pushed to origin nor a local branch", ""),
                 (["feat/child", "--onto", "gone"], "has no branch gone", "--onto")]
        for args, said, flag in cases:
            with self.subTest(args):
                status, out, err = self.run_cli(*args)
                self.assertEqual((status, out), (2, ""))
                self.assertIn(said, err)
                self.assertIn(flag, err)

    def test_new_work_beside_a_merged_squashed_head_is_kept(self):
        for new_first in (True, False):
            with self.subTest(new_first=new_first):
                self.setUp()
                git(self.work, "checkout", "-q", "-b", "feat/parent")
                if new_first:
                    git(self.work, "checkout", "-q", "-b", "feat/flash", "main")
                    commit(self.work, {"f.txt": "flash\n"}, "feat: flash")
                    git(self.work, "checkout", "-q", "feat/parent")
                commit(self.work, {"a.txt": LINES.replace("line 1\n", "parent 1\n")}, "feat: p1")
                commit(self.work, {"p.txt": "p\n"}, "feat: p2")
                if not new_first:
                    git(self.work, "checkout", "-q", "-b", "feat/flash", "main")
                    commit(self.work, {"f.txt": "flash\n"}, "feat: flash")
                git(self.work, "merge", "-q", "--no-ff", "-m", "merge parent", "feat/parent")
                git(self.work, "checkout", "-q", "main")
                self.squash()
                git(self.work, "push", "-q", "origin", "main", "feat/parent", "feat/flash")
                plan = self.plan(branch="feat/flash", name=f"flash-{new_first}")
                states = {c.subject: c.state for c in plan.commits}
                self.assertEqual(states["feat: flash"], "keep")
                self.assertEqual(git(self.work, "show", f"{plan.tip}:f.txt"), "flash")
                self.assertEqual(git(self.work, "log", "--format=%s", f"main..{plan.tip}"), "feat: flash")

    def test_json_lists_each_commit(self):
        self.stack()
        self.squash()
        self.push_all()
        status, out, _ = self.run_cli("feat/child", "--json")
        data = json.loads(out)
        self.assertEqual((status, [c["state"] for c in data["commits"]], data["old"]["number"]),
                         (0, ["drop", "drop", "keep", "keep"], 217))
        self.assertNotIn("body", data["old"])


_real = subprocess.run


if __name__ == "__main__":
    unittest.main()
