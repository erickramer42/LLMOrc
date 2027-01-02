"""The scheduled tidy pass saves the local branches that hold work no remote has to one git bundle, proves it restores, and only then deletes them."""

import clean_env  # noqa: F401  # isort: skip
import sys
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from agent_tools import prune, tidy_schedule  # noqa: E402
from test_agent_prune import git, pull  # noqa: E402
from test_agent_tidy import DAY, LATER  # noqa: E402
from test_agent_tidy_schedule import NONE, ScheduleCase  # noqa: E402

FAR = "f" * 40


class BundleCase(ScheduleCase):
    def setUp(self):
        super().setUp()
        git(self.root, "push", "-q", "origin", "main:dev")
        git(self.root, "fetch", "-q", "origin")

    def ended(self, name, number=1):
        """A merged pull request's branch whose tip is not the pull request's head: one commit no remote has, no worktree."""
        _, head = self.branch(name, tree=False, push=False)
        self.pulls.append(pull(number, name, "MERGED", FAR))
        return head

    def bare(self, name, push=False):
        """A branch with no pull request and no worktree that the trunk does not hold."""
        return self.branch(name, tree=False, push=push)[1]

    def go(self, apply=True, now=LATER, run=None, holds=NONE):
        return tidy_schedule.run_pass(self.proj, apply, True, run or self.gh, now, self.client, holds, self.pulls)

    def bundles(self):
        folder = self.records / "prune" / "archive" / "havne" / "bundles"
        return sorted(folder.glob("*.bundle")) if folder.is_dir() else []

    def heads(self, bundle):
        return {row.split(" ", 1)[1]: row.split(" ", 1)[0] for row in git(self.root, "bundle", "list-heads", str(bundle)).splitlines()}

    def tip_time(self, name):
        return float(git(self.root, "log", "-1", "--format=%ct", f"refs/heads/{name}"))

    def failing(self, pred):
        def run(args, **kwargs):
            if pred(args):
                return SimpleNamespace(returncode=1, stdout=b"", stderr=b"disk full")
            return self.gh(args, **kwargs)
        return run


def fetches_bundle(args):
    return "fetch" in args and any(str(a).endswith(".bundle") for a in args)


def creates_bundle(args):
    return "bundle" in args and "create" in args


class SaveTests(BundleCase):
    def test_both_kinds_of_branch_go_to_one_bundle_and_origin_keeps_its_copy(self):
        ended = self.ended("feat/ended")
        bare = self.bare("feat/bare", push=True)
        lines, _ = self.go(apply=False)
        self.assertEqual([r for r in lines if r.startswith("remove")], [
            r for r in lines if r.startswith("remove branch")], lines)
        text = "\n".join(lines)
        self.assertIn("remove branch feat/ended: pull request #1 is merged, its tip is not the pull request's head", text)
        self.assertIn("remove branch feat/bare: no pull request on this branch, 30 days old", text)
        self.assertEqual((self.bundles(), self.local_has("feat/ended"), self.local_has("feat/bare")), ([], True, True))
        lines, failed = self.go()
        self.assertEqual((failed, self.local_has("feat/ended"), self.local_has("feat/bare")), (0, False, False))
        self.assertEqual(len(self.bundles()), 1, lines)
        self.assertEqual(self.heads(self.bundles()[0]), {"refs/heads/feat/ended": ended, "refs/heads/feat/bare": bare})
        self.assertTrue(self.origin_has("feat/bare"))
        self.assertIn("saved 2 branches", "\n".join(lines))
        self.assertIn("scheduled remove branch feat/ended", self.log_text())

    def test_a_dispatch_worktree_landed_through_its_items_pull_request_is_bundled_before_its_tree_goes(self):
        folder, head = self.branch("dispatch/w")
        self.pulls.append(pull(3, "dispatch/batch", "MERGED", FAR))
        rec = {"item": "w", "round": 0, "state": "batched", "branch": "dispatch/w", "pr": 3}
        with mock.patch.object(prune.Landing, "records", return_value=[rec]):
            lines, failed = self.go()
        self.assertEqual((failed, self.local_has("dispatch/w"), folder.exists()), (0, False, False), lines)
        self.assertEqual([self.heads(b) for b in self.bundles()], [{"refs/heads/dispatch/w": head}])

    def test_the_bundle_leaves_out_what_origin_dev_holds_and_a_tip_on_dev_is_no_failed_backup(self):
        on_dev = self.bare("feat/ondev")
        git(self.root, "push", "-q", "origin", f"{on_dev}:refs/heads/dev")
        git(self.root, "fetch", "-q", "origin")
        lines, failed = self.go()
        self.assertEqual((failed, self.local_has("feat/ondev"), self.bundles()), (0, False, []), lines)
        self.assertIn(f"deleted branch feat/ondev at {on_dev[:8]}, its tip is on origin/dev", "\n".join(lines))
        fresh = self.bare("feat/fresh")
        lines, failed = self.go()
        self.assertEqual((failed, self.local_has("feat/fresh")), (0, False))
        [bundle] = self.bundles()
        self.assertEqual(self.heads(bundle), {"refs/heads/feat/fresh": fresh})
        git(self.root, "bundle", "verify", str(bundle))

    def test_a_tip_must_be_old_enough_by_its_commit_date_and_tidy_branch_days_moves_the_line(self):
        self.ended("feat/ended")
        self.bare("feat/bare")
        base = self.tip_time("feat/bare")
        for days, gone in ((6.5, False), (7.5, True)):
            with self.subTest(days=days):
                lines, failed = self.go(now=base + days * DAY)
                self.assertEqual((failed, self.local_has("feat/ended"), self.local_has("feat/bare")), (0, not gone, not gone))
                if not gone:
                    self.assertIn("kept 2 branches: 2 under the age limit", lines[1])
                    self.assertIn("keep branch feat/bare: no pull request on this branch; kept: 6 days old, under 7", "\n".join(lines))
        self.assertEqual(len(self.bundles()), 1)
        self.write_lanes(tidy={"branch_days": 2})
        self.ended("feat/second", 2)
        lines, _ = self.go(now=self.tip_time("feat/second") + 1 * DAY)
        self.assertTrue(self.local_has("feat/second"))
        self.go(now=self.tip_time("feat/second") + 3 * DAY)
        self.assertFalse(self.local_has("feat/second"))

    def test_no_origin_dev_means_no_bundle_and_every_branch_stays(self):
        self.ended("feat/ended")
        git(self.root, "update-ref", "-d", "refs/remotes/origin/dev")
        lines, failed = self.go()
        self.assertEqual((failed, self.local_has("feat/ended"), self.bundles()), (0, True, []))
        self.assertIn("kept 1 branch: 1 no origin/dev", lines[1])


class FailureTests(BundleCase):
    def test_a_bundle_that_fails_to_write_or_to_restore_deletes_nothing_and_leaves_no_file(self):
        for stage, pred in (("write", creates_bundle), ("restore", fetches_bundle)):
            with self.subTest(stage):
                self.ended("feat/ended")
                self.bare("feat/bare")
                lines, failed = self.go(run=self.failing(pred))
                self.assertEqual((failed, self.local_has("feat/ended"), self.local_has("feat/bare"), self.bundles()),
                                 (2, True, True, []), lines)
                self.assertIn("failed branch feat/ended: git ", "\n".join(lines))
                self.assertIn("kept", lines[-1])
                git(self.root, "branch", "-D", "feat/ended", "feat/bare")
                self.pulls.clear()

    def test_a_tip_that_moved_after_the_save_is_kept_and_the_rest_go(self):
        self.ended("feat/ended")
        self.bare("feat/bare")
        moved = git(self.root, "rev-parse", "main")
        done = []

        def run(args, **kwargs):
            answer = self.gh(args, **kwargs)
            if fetches_bundle(args) and not done:
                done.append(1)
                git(self.root, "update-ref", "refs/heads/feat/ended", moved)
            return answer

        lines, failed = self.go(run=run)
        self.assertEqual((failed, git(self.root, "rev-parse", "feat/ended"), self.local_has("feat/bare")), (0, moved, False), lines)
        self.assertIn("skipped branch feat/ended: its tip moved after the save, kept", "\n".join(lines))
        [bundle] = self.bundles()
        self.assertIn("refs/heads/feat/ended", self.heads(bundle))

    def test_a_tip_that_moved_since_the_plan_is_skipped_before_anything_is_saved(self):
        self.ended("feat/ended")
        answer = tidy_schedule.plan(self.proj, self.gh, LATER, self.pulls, self.client, NONE)
        git(self.root, "update-ref", "refs/heads/feat/ended", git(self.root, "rev-parse", "main"))
        lines, failed = tidy_schedule.apply(self.proj, answer, self.gh, LATER, self.client, NONE, self.pulls)
        self.assertEqual((failed, self.bundles()), (0, []))
        self.assertTrue(any("feat/ended" in row for row in lines), lines)
        self.assertTrue(self.local_has("feat/ended"))


    def test_a_worktree_opened_on_the_branch_after_the_plan_keeps_it(self):
        self.ended("feat/ended")
        self.bare("feat/bare")
        answer = tidy_schedule.plan(self.proj, self.gh, LATER, self.pulls, self.client, NONE)
        late = self.dir / "late-tree"
        git(self.root, "worktree", "add", "-q", str(late), "feat/ended")
        lines, failed = tidy_schedule.apply(self.proj, answer, self.gh, LATER, self.client, NONE, self.pulls)
        self.assertEqual((failed, self.local_has("feat/ended"), self.local_has("feat/bare")), (0, True, False), lines)
        self.assertEqual(git(late, "rev-parse", "--abbrev-ref", "HEAD"), "feat/ended")
        self.assertIn("skipped branch feat/ended: a worktree has it checked out, kept", "\n".join(lines))


class GuardTests(BundleCase):
    def test_each_present_guard_keeps_a_branch_the_bundle_would_take_and_the_pass_counts_them_by_reason(self):
        self.ended("feat/ok")
        self.bare("feat/keep-me")
        self.bare("feat/stash")
        self.bare("feat/job")
        self.bare("feat/doing7")
        head = self.bare("feat/openhead")
        reopened = self.ended("feat/reopened", 2)
        self.pulls += [pull(9, "elsewhere", "OPEN", head), pull(10, "feat/reopened", "OPEN", reopened)]
        self.branch("feat/tree", push=False)
        self.bare("dev")
        self.roadmap([{"id": "doing7", "state": "doing", "lane": "zz"}])
        self.write_lanes(tidy={"keep": ["feat/keep-*"]})
        holds = tidy_schedule.Holds([{"item": "A", "branch": "feat/job", "state": "running"}], [],
                                    ["WIP on feat/stash: abc1234 work"])
        lines, failed = self.go(holds=holds)
        self.assertEqual(failed, 0)
        kept = ("feat/keep-me", "feat/stash", "feat/job", "feat/doing7", "feat/openhead", "feat/reopened", "feat/tree", "dev")
        self.assertEqual({n: self.local_has(n) for n in ("feat/ok", *kept)}, {"feat/ok": False, **{n: True for n in kept}})
        [bundle] = self.bundles()
        self.assertEqual(list(self.heads(bundle)), ["refs/heads/feat/ok"])
        self.assertEqual(lines[1], "kept 8 branches: 2 open pull request, 1 dispatch job, 1 doing roadmap item, "
                                   "1 main, dev or a base, 1 no pull request, trunk lacks it, 1 stash, 1 tidy.keep")


class OriginGoneTests(BundleCase):
    def test_an_origin_branch_github_already_deleted_counts_as_done_and_the_stale_ref_goes(self):
        folder, head = self.branch("feat/m")
        self.pulls = [pull(1, "feat/m", "MERGED", head)]
        git(self.origin, "update-ref", "-d", "refs/heads/feat/m")
        self.assertTrue(git(self.root, "for-each-ref", "refs/remotes/origin/feat/m"))
        lines, failed = self.go()
        self.assertEqual((failed, folder.exists(), self.local_has("feat/m")), (0, False, False), lines)
        self.assertIn("origin/feat/m was already gone from origin", "\n".join(lines))
        self.assertEqual(git(self.root, "for-each-ref", "refs/remotes/origin/feat/m"), "")

    def test_an_origin_branch_that_moved_still_fails_the_lease_and_stays(self):
        folder, head = self.branch("feat/m")
        self.pulls = [pull(1, "feat/m", "MERGED", head)]
        other = self.dir / "other"
        git(self.dir, "clone", "-q", str(self.origin), str(other))
        git(other, "checkout", "-q", "feat/m")
        git(other, "commit", "-q", "--allow-empty", "-m", "more")
        git(other, "push", "-q", "origin", "feat/m")
        lines, failed = self.go()
        self.assertEqual((failed, self.origin_has("feat/m")), (1, True), lines)


if __name__ == "__main__":
    unittest.main()
