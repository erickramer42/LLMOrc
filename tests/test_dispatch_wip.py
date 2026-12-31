"""A job that ends with work commits it to its job branch, mirrored to the backup remote and pushed to origin; a hook that refuses the commit leaves the tree as it was, and a resumed round is told of the commit."""

import clean_env  # noqa: F401  # isort: skip
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from tasks import dispatch_job, dispatch_retry, dispatch_run, dispatch_unpushed, dispatch_wip  # noqa: E402
from tests.dispatch_fakes import FakeHub, make_config, raw_pull  # noqa: E402
from tests.test_dispatch_owns import Base, job  # noqa: E402

BRANCH = "dispatch/x"
REFUSE = "#!/bin/sh\necho refused by the hook >&2\nexit 1\n"
COMMIT_MSG = "#!/bin/sh\ngrep -Eq '^(feat|fix|chore)[(]' \"$1\" || { echo 'subject is not type(scope)' >&2; exit 1; }\n"
PRE_COMMIT = ("#!/bin/sh\nif git diff --cached | grep -q SECRET; then echo 'personal data staged' >&2; exit 1; fi\n"
              "[ \"$LLMORCH_WIP_COMMIT\" = 1 ] || { echo 'lint: unfinished code' >&2; exit 1; }\n")


def git(where: Path, *args: str) -> str:
    out = subprocess.run(["git", "-C", str(where), *args], capture_output=True, text=True, check=True)
    return out.stdout.strip()


class Stopped(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.origin, self.backup, self.tree = self.root / "origin.git", self.root / "backup.git", self.root / "tree"
        for bare in (self.origin, self.backup):
            subprocess.run(["git", "init", "--bare", "-q", str(bare)], check=True)
        subprocess.run(["git", "init", "-q", "-b", BRANCH, str(self.tree)], check=True)
        for key, value in (("user.name", "t"), ("user.email", "t@example.org"), ("commit.gpgsign", "false")):
            git(self.tree, "config", key, value)
        git(self.tree, "remote", "add", "origin", str(self.origin))
        git(self.tree, "remote", "add", "backup", str(self.backup))
        (self.tree / "a.txt").write_text("one\n", encoding="utf-8")
        git(self.tree, "add", "a.txt")
        git(self.tree, "commit", "-q", "-m", "chore(x): start")
        git(self.tree, "push", "-q", "origin", "HEAD:refs/heads/main")
        git(self.tree, "fetch", "-q", "origin")
        (self.tree / "a.txt").write_text("two\n", encoding="utf-8")
        (self.tree / "new.txt").write_text("new\n", encoding="utf-8")
        (self.tree / dispatch_job.BODY_FILE).write_text("body\n", encoding="utf-8")
        self.cfg = make_config(self.root, repo=self.tree)

    def mirror(self):
        git(self.tree, "config", dispatch_wip.MIRROR_KEY, "backup")

    def kept(self, changes, **rec):
        return dispatch_run._kept(self.cfg, FakeHub(), job(branch=BRANCH, **rec), changes, self.tree, subprocess.run)

    def test_each_budget_kind_commits_the_work_and_mirrors_it_and_pushes_it_to_origin(self):
        for kind in dispatch_wip.KINDS:
            with self.subTest(kind):
                self.setUp()
                self.mirror()
                with mock.patch.object(dispatch_job, "keep_worktree") as lock:
                    out = self.kept({"state": "stopped", "stop": kind, "note": "n"})
                lock.assert_called()
                self.assertEqual(git(self.tree, "log", "-1", "--format=%s"), f"wip(x): stopped at {kind}")
                self.assertEqual((out["wip"], out["wip_kind"]), (git(self.tree, "rev-parse", "HEAD"), kind))
                self.assertEqual(git(self.tree, "status", "--porcelain"), f"?? {dispatch_job.BODY_FILE}")
                self.assertEqual(git(self.backup, "rev-parse", BRANCH), out["wip"])
                self.assertEqual(out["wip_mirror"], "backup")
                self.assertEqual(git(self.origin, "rev-parse", BRANCH), out["wip"])
                self.assertEqual(out["rescued"], out["wip"])
                self.assertEqual(out["state"], "unfinished")

    def test_no_backup_remote_means_a_commit_pushed_to_origin_only(self):
        out = self.kept({"state": "stopped", "stop": "wall"})
        self.assertEqual((bool(out["wip"]), "wip_mirror" in out), (True, False))
        self.assertEqual(git(self.origin, "rev-parse", BRANCH), out["wip"])

    def test_a_backup_push_that_fails_is_recorded_and_origin_still_holds_the_commit(self):
        self.mirror()
        git(self.tree, "remote", "set-url", "backup", str(self.root / "missing.git"))
        out = self.kept({"state": "stopped", "stop": "wall"})
        self.assertTrue(out["wip"] and out["wip_mirror"].startswith("failed:"))
        self.assertEqual(git(self.origin, "rev-parse", BRANCH), out["wip"])

    def test_the_stop_writes_switch_holds_both_pushes_but_not_the_local_commit(self):
        self.mirror()
        with mock.patch("tasks.stop_writes.reason", return_value="a person set it"):
            out = self.kept({"state": "stopped", "stop": "wall"})
        self.assertTrue(out["wip"] and "a person set it" in out["wip_mirror"])
        self.assertIn("a person set it", out["rescue_failed"])
        self.assertEqual(git(self.backup, "branch", "--list"), "")
        self.assertEqual(git(self.origin, "branch", "--list", BRANCH), "")

    def test_a_hook_that_refuses_the_commit_is_recorded_and_the_tree_stays_as_it_is(self):
        self.mirror()
        hook = self.tree / ".git" / "hooks" / "pre-commit"
        hook.write_text(REFUSE, encoding="utf-8")
        hook.chmod(0o755)
        before = git(self.tree, "rev-parse", "HEAD")
        out = self.kept({"state": "stopped", "stop": "tokens", "note": "tokens: over"}, pr=7)
        self.assertEqual(git(self.tree, "rev-parse", "HEAD"), before)
        left = git(self.tree, "status", "--porcelain", "--untracked-files=all")
        self.assertTrue("M a.txt" in left and "?? new.txt" in left)
        self.assertIn("refused by the hook", out["wip_refused"])
        self.assertIn("the work stays uncommitted", out["note"])
        self.assertNotIn("wip", out)
        self.assertEqual(git(self.backup, "rev-parse", BRANCH), before)

    def own_hooks(self, leak=False):
        """A commit-msg hook that takes only type(scope) subjects, and a pre-commit hook that refuses unfinished code unless the
        runner's WIP variable is set and, always, a staged line holding SECRET."""
        for name, text in (("commit-msg", COMMIT_MSG), ("pre-commit", PRE_COMMIT)):
            hook = self.tree / ".git" / "hooks" / name
            hook.write_text(text, encoding="utf-8", newline="\n")
            hook.chmod(0o755)
        if leak:
            (self.tree / "a.txt").write_text("SECRET\n", encoding="utf-8")

    def try_commit(self, subject, env):
        git(self.tree, "add", "-A", "--", ".", f":(exclude){dispatch_job.BODY_FILE}")
        out = subprocess.run(["git", "-C", str(self.tree), "commit", "-q", "-m", subject], capture_output=True, text=True,
                             check=False, env={**os.environ, **env})
        return out.returncode, out.stderr

    def test_the_runners_wip_commit_passes_the_subject_check_and_the_lint_and_a_jobs_own_commit_does_not(self):
        self.own_hooks()
        out = self.kept({"state": "stopped", "stop": "wall"})
        self.assertEqual(git(self.tree, "log", "-1", "--format=%s"), "wip(x): stopped at wall")
        self.assertEqual(out["wip"], git(self.tree, "rev-parse", "HEAD"))
        self.assertNotIn("wip_refused", out)
        (self.tree / "more.txt").write_text("m\n", encoding="utf-8")
        for subject, env, said in (("wip(x): stopped at wall", {}, "unfinished code"), ("fix(x): more", {}, "unfinished code"),
                                   ("wip(x): stopped at wall", {dispatch_wip.LINT_ENV: "1"}, "not type(scope)")):
            with self.subTest(subject, env=env):
                code, err = self.try_commit(subject, env)
                self.assertEqual(code, 1)
                self.assertIn(said, err)
        self.assertEqual(git(self.tree, "log", "-1", "--format=%s"), "wip(x): stopped at wall")

    def test_the_wip_commit_still_stops_at_a_guard_that_does_not_read_the_lint_variable(self):
        self.own_hooks(leak=True)
        before = git(self.tree, "rev-parse", "HEAD")
        out = self.kept({"state": "stopped", "stop": "wall"})
        self.assertIn("personal data", out["wip_refused"])
        self.assertEqual(git(self.tree, "rev-parse", "HEAD"), before)
        self.assertNotIn("wip", out)

    def test_the_wip_hooks_pass_one_wip_subject_alone_and_hand_every_other_message_to_the_tree_hook(self):
        self.own_hooks()
        folder = dispatch_wip.commit_hooks(self.tree, subprocess.run)
        self.assertEqual(folder.resolve(), (self.tree / ".git" / dispatch_wip.HOOKS).resolve())  # trap: git names the long form of an 8.3 temp path
        hook = (self.tree / ".git" / dispatch_wip.HOOKS / "commit-msg").as_posix()
        for message, code in [("wip(x): stopped at wall\n", 0), ("wip(a.b/c-d): stopped at question\n# comment\n", 0),
                              ("wip(x): stopped at wall\n\nmore\n", 1), ("wip(x y): stopped at wall\n", 1),
                              ("wip(x): stopped at Wall\n", 1), ("wip(x): stopped at wall now\n", 1), ("fix(x): stopped at wall\n", 0),
                              ("fix\n", 1), ("", 1)]:
            with self.subTest(message):
                note = self.root / "msg.txt"
                note.write_text(message, encoding="utf-8", newline="\n")
                self.assertEqual(subprocess.run(["sh", hook, str(note)], capture_output=True, check=False).returncode, code)

    def test_every_end_that_strands_work_commits_it_and_a_report_job_or_a_clean_tree_commits_nothing(self):
        before = git(self.tree, "rev-parse", "HEAD")
        self.assertNotIn("wip", self.kept({"state": "stopped", "stop": "wall"}, report=True))
        self.assertEqual(git(self.tree, "rev-parse", "HEAD"), before)
        for state in ("held", "blocked", "failed", "lost", "question"):
            with self.subTest(state):
                self.setUp()
                out = self.kept({"state": state, "note": "n"})
                self.assertEqual(git(self.tree, "log", "-1", "--format=%s"), f"wip(x): stopped at {state}")
                self.assertEqual(git(self.origin, "rev-parse", BRANCH), out["wip"])
        self.setUp()
        before = git(self.tree, "rev-parse", "HEAD")
        git(self.tree, "add", "-A", "--", ".", f":(exclude){dispatch_job.BODY_FILE}")
        git(self.tree, "commit", "-q", "-m", "chore(x): all")
        self.assertEqual(dispatch_wip.save(self.cfg, job(branch=BRANCH), {"stop": "wall"}, self.tree), {})

    def test_the_wip_commit_counts_as_work_until_a_real_commit_lies_over_it(self):
        out = self.kept({"state": "stopped", "stop": "wall"})
        self.assertTrue(out["wip"])
        self.assertEqual((dispatch_unpushed.changed(self.tree), dispatch_job.dirty(self.tree)), (False, True))
        git(self.tree, "fetch", "-q", "origin")
        self.assertTrue(dispatch_job.dirty(self.tree))
        (self.tree / "more.txt").write_text("m\n", encoding="utf-8")
        git(self.tree, "add", "more.txt")
        git(self.tree, "commit", "-q", "-m", "fix(x): more")
        self.assertFalse(dispatch_job.dirty(self.tree))

    def test_a_fix_round_that_pushed_nothing_over_the_wip_commit_is_never_armed_and_is_stopped_on_it(self):
        out = self.kept({"state": "stopped", "stop": "wall"})
        head = git(self.tree, "rev-parse", "HEAD")
        rec = job(kind="fix", pr=7, head=head, branch=BRANCH, worktree=str(self.tree), wip=out["wip"], retry="reuse")
        hub = FakeHub(raw_pull(head=head, draft=False))
        with mock.patch.object(dispatch_run.dispatch_end, "others", return_value=[]):
            changes = dispatch_run._finish(self.cfg, hub, rec, None, subprocess.run)
        self.assertNotIn("arm 7", hub.calls)
        self.assertEqual(changes["state"], "draft")
        kept = dispatch_run._kept(self.cfg, hub, rec, changes, self.tree, subprocess.run)
        self.assertEqual((kept["state"], kept["stop"]), ("stopped", dispatch_job.KEPT_STOP))

    def test_a_safety_job_stopped_with_a_pull_request_is_still_never_continued(self):
        out = self.kept({"state": "stopped", "stop": "wall"}, safety=True, pr=7)
        self.assertTrue(out["wip"])
        rec = job(state="stopped", stop="wall", pr=7, safety=True, worktree=str(self.tree), wip=out["wip"])
        self.assertEqual(dispatch_retry.paused([rec]), [])


class Resumed(Base):
    def test_the_continued_round_carries_the_commit_and_its_brief_names_it(self):
        sha = "b" * 40
        rec = job(state="stopped", stop="wall", worktree=str(self.tree), wip=sha)
        new = self.retry([rec])[-1]
        self.assertEqual((new["continued"], new["wip"]), ("wall", sha))
        self.assertIn(dispatch_job.WIP_NOTE, dispatch_job.continued_note(new))
        self.assertNotIn(dispatch_job.WIP_NOTE, dispatch_job.continued_note({"continued": "wall"}))
        fix = job(kind="fix", pr=7, continued="wall", wip=sha)
        self.assertIn(dispatch_job.WIP_NOTE, dispatch_job.fix_lead(self.cfg, fix)[0])
        with mock.patch.object(dispatch_retry, "_ahead", return_value=True):
            self.assertEqual(len(dispatch_retry.paused([rec])), 1)

    def test_a_job_with_a_pull_request_stopped_on_a_budget_is_continued_once_as_a_fix_round_with_the_commit(self):
        sha = "b" * 40
        rec = job(kind="fix", round=1, state="stopped", stop="wall", pr=7, head="a" * 40, worktree=str(self.tree), wip=sha)
        recs = self.retry([rec], FakeHub(raw_pull(armed=True)))
        self.assertEqual((recs[-1]["kind"], recs[-1]["continued"], recs[-1]["wip"], self.popen.call_count), ("fix", "wall", sha, 1))
        self.assertEqual(dispatch_retry.paused(recs), [])

    def test_a_manual_resume_carries_the_commit_and_its_brief_names_it(self):
        sha = "b" * 40
        rec = job(state="unfinished", stop="wall", worktree=str(self.tree), wip=sha)
        self.keep(rec)
        dispatch_retry.resume(self.cfg, "x", [rec], self.popen, self.git())
        new = self.disk()[-1]
        self.assertEqual((new["retry"], new["wip"]), ("reuse", sha))
        with mock.patch("agent_tools.brief.build", side_effect=lambda proj, lane, task_file: Path(task_file).read_text(encoding="utf-8")), \
                mock.patch.object(dispatch_job, "unwritten", return_value=[]):
            text = dispatch_job.footer(None, self.cfg, new, "dispatch1", self.tree, run=self.git(dirty=False))
        self.assertIn(dispatch_job.WIP_NOTE, text)


if __name__ == "__main__":
    unittest.main()
