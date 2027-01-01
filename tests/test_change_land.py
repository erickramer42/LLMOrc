"""change-land over real temporary bare repositories: each land method, and each refusal row with and without its own check."""

import clean_env  # noqa: F401  # isort: skip
import contextlib
import os
import subprocess
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

from tasks import change_land as cl
from tasks import change_record as cr
from tasks import code_host, job_guard, local_ci, stop_writes
from tasks.projects import Project, TestRule

BRANCH, TRUNK = "dispatch/x", "dev"
TEST = TestRule(("python", "-m", "unittest"), 600)
SAFE_ERRORS = (cr.RecordError, stop_writes.WritesStopped, job_guard.JobRefused)


def git(root: Path, *args: str) -> str:
    out = subprocess.run(["git", "-C", str(root), *args], capture_output=True, text=True, encoding="utf-8", check=False,
                         env={**os.environ, **clean_env.GIT_WITHOUT_BACKGROUND_WORK})
    if out.returncode != 0:
        raise AssertionError(f"git {' '.join(args)}: {out.stderr}")
    return out.stdout.strip()


class Repo:
    """A bare origin with dev at BASE, the branch at HEAD one commit past it, and OTHER, a second commit on BASE the origin
    holds under refs/heads/other, for a trunk that moves; the clone is the project root, its record approved at HEAD."""

    def __init__(self, tmp: str, method: str = "ff"):
        top = Path(tmp)
        self.bare, self.clone, self.records, self.stop = top / "origin.git", top / "clone", top / "records", top / "stop"
        git(top, "init", "-q", "--bare", str(self.bare))
        git(top, "init", "-q", "-b", TRUNK, str(self.clone))
        for key, value in (("user.name", "t"), ("user.email", "t@example.org"), ("commit.gpgSign", "false")):
            git(self.clone, "config", key, value)
        git(self.clone, "remote", "add", "origin", str(self.bare))
        self.base = self.commit("a.txt", "base\n", "base")
        git(self.clone, "push", "-q", "origin", f"{self.base}:refs/heads/{TRUNK}")
        git(self.clone, "checkout", "-q", "-b", BRANCH)
        self.head = self.commit("b.txt", "change\n", "the change")
        git(self.clone, "push", "-q", "origin", f"{self.head}:refs/heads/{BRANCH}")
        git(self.clone, "checkout", "-q", "--detach", self.base)
        self.other = self.commit("c.txt", "trunk moved\n", "another landing")
        git(self.clone, "push", "-q", "origin", f"{self.other}:refs/heads/other")
        self.tree = git(self.clone, "rev-parse", f"{self.head}^{{tree}}")
        self.proj = self.project(method)
        self.hooks, self.calls, self.env = {}, [], {}
        cr.create(self.records, "plain", BRANCH, TRUNK, self.base, self.head, self.tree, "the change", "body")
        cr.record_result(self.records, "plain", 1, self.result())
        cr.approve(self.records, self.proj, 1, self.head, self.run)

    def commit(self, name: str, text: str, message: str) -> str:
        (self.clone / name).write_text(text, encoding="utf-8")
        git(self.clone, "add", name)
        git(self.clone, "commit", "-q", "-m", message)
        return git(self.clone, "rev-parse", "HEAD")

    def project(self, land: str, test: TestRule = TEST) -> Project:
        return Project(name="plain", root=self.clone, host=code_host.Host("git", str(self.bare), "none", land), test=test)

    def result(self, status: str = cr.PASSES) -> dict:
        return {"head": self.head, "tree": self.tree, "status": status, "exit": 0 if status == cr.PASSES else 1,
                "command_sha": local_ci.command_sha(TEST), "image": ""}

    def run(self, argv, **kw):
        """subprocess.run, with a hook before and after a git verb and one that rewrites a verb's arguments."""
        verb = argv[3]
        argv = self.hooks.get(f"argv:{verb}", lambda a: a)(list(argv))
        self.calls.append(argv[3:])
        self.hooks.get(f"before:{verb}", lambda: None)()
        out = subprocess.run(argv, **kw)
        self.hooks.get(f"after:{verb}", lambda: None)()
        return out

    def trunk(self) -> str:
        return git(self.bare, "rev-parse", f"refs/heads/{TRUNK}")

    def move_trunk(self, to: str) -> None:
        git(self.bare, "update-ref", f"refs/heads/{TRUNK}", to)

    def land(self, head: str = "") -> dict:
        return cl.land(self.records, self.proj, None, 1, head or self.head, self.run, stop=self.stop)

    def state(self) -> str:
        return cr.read(self.records, "plain", 1)["state"]


def orphan(repo: Repo) -> str:
    """A trunk rewritten to a commit that shares no history with the branch."""
    tree = git(repo.clone, "rev-parse", f"{repo.other}^{{tree}}")
    sha = git(repo.clone, "commit-tree", tree, "-m", "rewritten")
    git(repo.clone, "push", "-q", "origin", f"{sha}:refs/heads/rewritten")
    repo.move_trunk(sha)
    return sha


def with_tree_of_base(repo: Repo):
    """commit-tree handed the base's tree in place of the approved one, as a wrong landing commit would be."""
    base_tree = git(repo.clone, "rev-parse", f"{repo.base}^{{tree}}")
    return lambda argv: [base_tree if a == repo.tree else a for a in argv]


def moved_branch(repo: Repo) -> None:
    git(repo.clone, "checkout", "-q", "--detach", repo.head)
    sha = repo.commit("d.txt", "more\n", "more")
    git(repo.clone, "push", "-q", "origin", f"{sha}:refs/heads/{BRANCH}")


def unapproved(repo: Repo) -> None:
    cr.update(repo.records, "plain", 1, lambda rec: rec.update(state=cr.OPEN, approval=None))


def forced_push(trunk: str, tip: str, sha: str):
    return ["--porcelain", "origin", f"+{sha}:refs/heads/{trunk}"]


ROW_FIELDS = ("name", "method", "arrange: repo -> the trunk a safe refusal leaves", "(check in change_land, its stand-in)",
              "the words of the refusal")
ROWS = [
    ("a job calls it", "ff", lambda r: (r.env.update({job_guard.ENV: "x"}), r.base)[1],
     ("check_job", lambda *a: None), "never a dispatcher job's"),
    ("stop-writes on for the project", "ff", lambda r: (stop_writes.set_switch(True, "plain", "owner", r.stop), r.base)[1],
     (stop_writes, "check", lambda *a, **k: None), "STOP_WRITES.plain is set"),
    ("a hand-off project", "handoff", lambda r: r.base, ("check_kind", lambda p: p.host.land), "lands by 'handoff'"),
    ("not approved", "ff", lambda r: (unapproved(r), r.base)[1], ("check_approved", lambda *a: None),
     "is open, not approved"),
    ("a red result after the approval", "ff",
     lambda r: (cr.record_result(r.records, "plain", 1, r.result("fails")), r.base)[1],
     ("check_gates", lambda *a: None), "is 'fails', not passes"),
    ("a changed test command", "ff",
     lambda r: (setattr(r, "proj", r.project("ff", TestRule(("make", "check"), 600))), r.base)[1],
     ("check_fresh", lambda *a: None), "another test command"),
    ("a moved branch", "ff", lambda r: (moved_branch(r), r.base)[1], ("check_gates", lambda *a: None),
     "origin's dispatch/x is at"),
    ("a trunk moved before the read", "squash", lambda r: (r.move_trunk(r.other), r.other)[1],
     ("check_trunk_in_head", lambda *a: None), "merge dev into dispatch/x"),
    ("a non-ancestor trunk", "merge", lambda r: orphan(r), ("check_trunk_in_head", lambda *a: None),
     "merge dev into dispatch/x"),
    ("a landing commit of another tree", "squash", lambda r: (r.hooks.update({"argv:commit-tree": with_tree_of_base(r)}),
                                                              r.base)[1],
     ("check_landing", lambda *a: None), "not the approved"),
    ("a trunk moved between the read and the push", "ff",
     lambda r: (r.hooks.update({"before:push": lambda: r.move_trunk(r.other)}), r.other)[1],
     ("lease_args", forced_push), "the lease refused it"),
    ("a read-back mismatch", "ff", lambda r: (r.hooks.update({"after:push": lambda: r.move_trunk(r.other)}), r.other)[1],
     ("check_readback", lambda *a: None), "reads back as"),
]


def attempt(tmp: str, row: tuple, removed: bool):
    """(the refusal, or "" when it went through; the repo; the trunk a safe refusal leaves) of the row's arrangement."""
    _, method, arrange, check, _ = row
    owner, name, stand_in = check if len(check) == 3 else (cl, *check)
    repo = Repo(tmp, method)
    want = arrange(repo)
    with mock.patch.object(owner, name, stand_in) if removed else contextlib.nullcontext(), \
            mock.patch.dict(os.environ, repo.env):
        try:
            repo.land()
        except SAFE_ERRORS as exc:
            return str(exc), repo, want
    return "", repo, want


class LandTests(unittest.TestCase):
    def test_each_method_lands_the_approved_tree_on_the_tip_read_under_a_full_lease(self):
        for method in ("ff", "squash", "merge"):
            with self.subTest(method), tempfile.TemporaryDirectory() as tmp:
                repo = Repo(tmp, method)
                rec = repo.land()
                landed = repo.trunk()
                self.assertEqual((rec["state"], rec["landed"]["commit"], rec["landed"]["trunk_was"]),
                                 (cr.LANDED, landed, repo.base))
                self.assertEqual(cr.read(repo.records, "plain", 1)["landed"]["commit"], landed)
                self.assertEqual(git(repo.bare, "rev-parse", f"{landed}^{{tree}}"), repo.tree)
                parents = git(repo.bare, "rev-list", "--parents", "-n", "1", landed).split()[1:]
                self.assertEqual(parents, {"ff": [repo.base], "squash": [repo.base], "merge": [repo.base, repo.head]}[method])
                self.assertEqual(landed == repo.head, method == "ff")
                pushes = [c for c in repo.calls if c[0] == "push"]
                self.assertEqual(pushes, [["push", "--porcelain", f"--force-with-lease=refs/heads/{TRUNK}:{repo.base}",
                                           "origin", f"{landed}:refs/heads/{TRUNK}"]])
                self.assertEqual(cr.LocalHub(repo.records, "plain", repo.clone, run=repo.run).merge_sha(1), landed)
                with self.assertRaisesRegex(cr.RecordError, "is landed, not approved"):
                    repo.land()

    def test_each_refusal_leaves_the_trunk_and_the_record_and_fails_with_its_check_removed(self):
        for row in ROWS:
            with self.subTest(row[0]), tempfile.TemporaryDirectory() as tmp:
                why, repo, want = attempt(tmp, row, removed=False)
                self.assertIn(row[4], why)
                self.assertEqual(repo.trunk(), want)
                self.assertNotEqual(repo.state(), cr.LANDED)
                self.assertEqual([c for c in repo.calls if c[0] == "push"] != [],
                                 row[0] in ("a trunk moved between the read and the push", "a read-back mismatch"))
            with self.subTest(row[0], removed=row[3][-2]), tempfile.TemporaryDirectory() as tmp:
                why, repo, want = attempt(tmp, row, removed=True)
                self.assertNotIn(row[4], why)
                self.assertTrue(repo.state() == cr.LANDED or repo.trunk() != want, why)

    def test_a_lease_refusal_keeps_the_approval_and_a_read_back_mismatch_stops_writes(self):
        with tempfile.TemporaryDirectory() as tmp:
            why, repo, _ = attempt(tmp, ROWS[-2], removed=False)
            self.assertIn("stays approved: run it again", why)
            self.assertEqual((repo.state(), stop_writes.reason("plain", records=repo.stop)), (cr.APPROVED, None))
            repo.hooks.clear()
            self.assertRaisesRegex(cr.RecordError, "merge dev into", repo.land)
        with tempfile.TemporaryDirectory() as tmp:
            _, repo, _ = attempt(tmp, ROWS[-1], removed=False)
            self.assertEqual(repo.state(), cr.APPROVED)
            self.assertIn("STOP_WRITES.plain is set", stop_writes.reason("plain", records=repo.stop) or "")


class CommandTests(unittest.TestCase):
    def test_the_command_lands_and_a_refusal_exits_one_with_the_record_kept(self):
        with tempfile.TemporaryDirectory() as tmp:
            repo = Repo(tmp)
            board = SimpleNamespace(dir=repo.records / "tasks", projects_file=None)
            args = SimpleNamespace(command="change-land", project="plain", number=1, head=repo.head[:12])
            with mock.patch.object(cl, "load_project", return_value=repo.proj), \
                    mock.patch.object(local_ci, "git_project", return_value=(repo.proj, None)), \
                    mock.patch("builtins.print") as said:
                self.assertEqual(cl.command(board, args, repo.run), 1)
                args.head = repo.head
                self.assertEqual(cl.command(board, args, repo.run), 0)
            text = "\n".join(str(c.args[0]) for c in said.call_args_list)
            self.assertIn("refused: --head takes a full", text)
            self.assertIn(f"moved from {repo.base} to {repo.head} (ff)", text)
            self.assertEqual(repo.trunk(), repo.head)


if __name__ == "__main__":
    unittest.main()
