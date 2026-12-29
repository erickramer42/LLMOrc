"""The host's checkouts and merges of a run_in job's commits, through real git, run no hook or filter they name (ADR-0184)."""

import clean_env  # noqa: F401  # isort: skip
import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from tasks import dispatch_job, dispatch_merge, dispatch_push_guard, dispatch_safety_read, projects  # noqa: E402
from tasks.dispatch_config import DispatchError  # noqa: E402
from tasks.dispatch_iso import RunIn  # noqa: E402
from tests.dispatch_fakes import make_config  # noqa: E402

BRANCH, BATCH, PR = "dispatch/x", "dispatch/batch-a", 12


def git(cwd, *args):
    return subprocess.run(["git", "-C", str(cwd), *args], capture_output=True, text=True, check=True).stdout.strip()


class Fixture:
    """A host repository on dev whose config names the hooks folder `githooks` of the tree and the filter `mark`, and an
    origin whose job branch, batch branch and pull request head hold a hook of each name there, a .gitattributes naming
    the filter, and two commits; origin's dev is a commit ahead of them. Each hook or filter run on the host leaves a
    mark."""

    def __init__(self, root: Path):
        self.root, self.host, self.origin, self.marks = root, root / "host", root / "origin.git", root / "marks"
        self.marks.mkdir()
        other = root / "other"
        subprocess.run(["git", "init", "-q", "-b", "dev", str(self.host)], check=True)
        self.ident(self.host)
        (self.host / "a.txt").write_text("a\n", encoding="utf-8")
        git(self.host, "add", "a.txt")
        git(self.host, "commit", "-q", "-m", "chore: seed")
        subprocess.run(["git", "clone", "-q", "--bare", str(self.host), str(self.origin)], check=True)
        git(self.host, "remote", "add", "origin", str(self.origin))
        git(self.host, "config", "core.hooksPath", "githooks")
        git(self.host, "config", "filter.mark.smudge", f"sh -c 'touch {self.marks.as_posix()}/host-filter; cat'")
        git(self.host, "config", "filter.mark.clean", "cat")
        subprocess.run(["git", "clone", "-q", str(self.origin), str(other)], check=True, capture_output=True)
        self.ident(other)
        git(other, "checkout", "-q", "-b", BRANCH)
        hook = '#!/bin/sh\ntouch "{marks}/host-{name}"\n'
        files = {**{f"githooks/{name}": hook.format(marks=self.marks.as_posix(), name=name)
                    for name in dispatch_push_guard.HOOK_NAMES},
                 ".gitattributes": "*.dat filter=mark\n", "b.dat": "b\n"}
        for name, text in files.items():
            (other / name).parent.mkdir(parents=True, exist_ok=True)
            (other / name).write_text(text, encoding="utf-8", newline="\n")
            if name.startswith("githooks/"):
                (other / name).chmod(0o755)
        git(other, "add", "-A")
        for name in dispatch_push_guard.HOOK_NAMES:
            git(other, "update-index", "--chmod=+x", f"githooks/{name}")
        git(other, "commit", "-q", "-m", "feat(x): add the job's scripts")
        self.first = git(other, "rev-parse", "HEAD")
        (other / "c.dat").write_text("c\n", encoding="utf-8", newline="\n")
        git(other, "add", "c.dat")
        git(other, "commit", "-q", "-m", "feat(x): add c")
        self.tip = git(other, "rev-parse", "HEAD")
        git(other, "push", "-q", "origin", BRANCH, f"{BRANCH}:{BATCH}", f"{BRANCH}:refs/pull/{PR}/head")
        git(other, "checkout", "-q", "dev")
        (other / "d.txt").write_text("d\n", encoding="utf-8")
        git(other, "add", "d.txt")
        git(other, "commit", "-q", "-m", "chore: trunk moves on")
        git(other, "push", "-q", "origin", "dev")
        git(self.host, "fetch", "-q", "origin")
        run_in = RunIn("distro", "job-distro", (), (root / "clones").as_posix(), user="job")
        self.cfg = make_config(root, run_in=run_in, warm_pool=None, repo=self.host, trunk="dev", area_trees=True)

    @staticmethod
    def ident(tree):
        for key, value in (("user.name", "Owner"), ("user.email", "owner@example.com"), ("core.autocrlf", "false")):
            git(tree, "config", key, value)

    def tree(self, path: Path, *how: str, start: str = "") -> Path:
        """A worktree made with no hook and no attributes, as an earlier round's would be with no guard in its config."""
        empty = self.root / "nohooks"
        empty.mkdir(exist_ok=True)
        git(self.host, "-c", f"core.hooksPath={empty.as_posix()}", "-c", f"attr.tree={dispatch_push_guard.EMPTY_TREE}",
            "worktree", "add", "-q", *how, str(path), start or self.tip)
        return path

    def rec(self, **kw) -> dict:
        return {"item": "x", "round": 2, "branch": BRANCH, "kind": "task", "pr": PR, "state": "ready", **kw}

    def marked(self):
        return sorted(p.name for p in self.marks.iterdir())


def merge_main(f: Fixture) -> Path:
    with mock.patch.object(dispatch_merge.stop_writes, "check"), \
            mock.patch.object(dispatch_merge.dispatch_end, "disarm_confirmed"):
        assert dispatch_merge.merge(f.cfg, None, f.rec()), "no trunk merge"
    return f.host


def safety_tree(f: Fixture) -> Path:
    with dispatch_safety_read.tree_at(f.cfg, PR, f.tip, subprocess.run) as tree:
        assert (tree / "c.dat").is_file()
    return f.host


def pr_watch_tree(f: Fixture) -> Path:
    path = f.root / "projects.json"
    entry = {"root": str(f.host), "worktrees": "../pr-watch", "dispatch": {"run_in": {"distro": {"wsl": "d", "user": "job"}}}}
    path.write_text(json.dumps({"projects": {"demo": entry}}), encoding="utf-8")
    return projects.load_project("demo", path).add_worktree(f.tip, "read")


def batch_member(f: Fixture) -> Path:
    return dispatch_job.make_worktree(f.cfg, f.rec(branch="dispatch/y", base=BATCH, round=1))


def fresh_retry(f: Fixture) -> Path:
    return dispatch_job.make_worktree(f.cfg, f.rec(branch="dispatch/y", base=BATCH, retry="fresh"))


def member_joined(f: Fixture) -> Path:
    before = f.tree(f.root / "trees" / "member", "--detach")
    tree = dispatch_job.make_worktree(f.cfg, f.rec(branch="dispatch/y", base=BATCH, round=1, prev_worktree=str(before)))
    assert tree == before, tree
    return tree


def fix_round_warm(f: Fixture) -> Path:
    before = f.tree(f.root / "trees" / "fix-1", "-b", BRANCH, start=f.first)
    tree = dispatch_job.make_worktree(f.cfg, f.rec(kind="fix", prev_worktree=str(before)))
    assert git(tree, "rev-parse", "HEAD") == f.tip
    return tree


def batch_round_warm(f: Fixture) -> Path:
    before = f.tree(f.root / "trees" / "fix-1", "--detach", start=f.first)
    tree = dispatch_job.make_worktree(f.cfg, f.rec(kind="fix", batch="b", prev_worktree=str(before)))
    assert git(tree, "rev-parse", "HEAD") == f.tip
    return tree


def area_retired(f: Fixture) -> Path:
    before = f.tree(dispatch_job.area_path(f.cfg, "core"), "-b", BRANCH)
    assert dispatch_job._retire(f.cfg, f.rec(), str(before), subprocess.run) is None
    return before


def area_removed(f: Fixture) -> Path:
    tree = f.tree(dispatch_job.area_path(f.cfg, "core"), "-b", BRANCH)
    dispatch_job.remove_worktree(f.cfg, f.rec(worktree=str(tree)))
    return tree


def slot_given_back(f: Fixture) -> Path:
    tree = f.tree(f.root / "trees" / "slot", "-b", BRANCH)
    with mock.patch.object(dispatch_job.dispatch_pool, "release"):
        dispatch_job.give_back(f.cfg, f.rec(), tree)
    return tree


PATHS = (merge_main, safety_tree, pr_watch_tree, batch_member, fresh_retry, member_joined, fix_round_warm, batch_round_warm,
         area_retired, area_removed, slot_given_back)


class SealedTests(unittest.TestCase):
    def fixture(self) -> Fixture:
        tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.addCleanup(tmp.cleanup)
        return Fixture(Path(tmp.name))

    def test_each_host_checkout_or_merge_of_a_jobs_commits_runs_no_hook_or_filter_they_name(self):
        """Each path the runner, a read or pr-watch takes over the job's commits leaves no mark on the host; each fails with
        its seal removed."""
        for path in PATHS:
            with self.subTest(path.__name__):
                f = self.fixture()
                self.assertEqual(f.marked(), [])
                path(f)
                self.assertEqual(f.marked(), [])

    def test_a_failed_sealed_checkout_leaves_no_worktree_registered_and_names_its_subcommand(self):
        """The worktree added with no checkout is removed again when the sealed checkout fails, and the failure, raised,
        names `checkout` and not `-c`."""
        real = subprocess.run

        def failing(argv, *a, **kw):
            if "checkout" in argv:
                if kw.get("check"):
                    raise subprocess.CalledProcessError(1, argv, b"", b"refused")
                return subprocess.CompletedProcess(argv, 1, "", "refused")
            return real(argv, *a, **kw)
        f = self.fixture()
        cases = (
            ("a fix round", lambda: dispatch_job.make_worktree(f.cfg, f.rec(kind="fix", round=3), failing),
             dispatch_job.Transient, "git checkout failed"),
            ("pr-watch", lambda: projects.Project(name="demo", root=f.host, worktrees=Path("../pr-watch"), run_in=True)
             .add_worktree(f.tip, "read"), projects.ProjectError, "git checkout --force failed"),
            ("a safety read", lambda: dispatch_safety_read.tree_at(f.cfg, PR, f.tip, failing).__enter__(), DispatchError,
             "git worktree add at"))
        for name, call, error, said in cases:
            with self.subTest(name), mock.patch.object(projects.subprocess, "run", side_effect=failing):
                with self.assertRaises(error) as caught:
                    call()
                self.assertIn(said, str(caught.exception))
                listed = git(f.host, "worktree", "list", "--porcelain")
                self.assertEqual(len([line for line in listed.splitlines() if line.startswith("worktree ")]), 1, listed)
