"""A job's work reaches origin when it ends and when a sweep finds it dead, a pull request behind its trunk takes the trunk with no model, and the sweep's prune deletes only what loses no work (ADR-0143)."""

import clean_env  # noqa: F401  # isort: skip
import os
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from tasks import (  # noqa: E402
    dispatch,
    dispatch_end,
    dispatch_job,
    dispatch_merge,
    dispatch_prune,
    dispatch_run,
    dispatch_state,
    dispatch_strand,
    dispatch_unfinished,
    dispatch_unpushed,
    dispatch_wip,
)
from tasks.dispatch_hub import HubError  # noqa: E402
from tests.dispatch_fakes import FakeHub, make_config, raw_pull  # noqa: E402
from tests.test_dispatch_owns import job  # noqa: E402

BRANCH = "dispatch/x"
DAY = 86400


def git(where, *args: str) -> str:
    out = subprocess.run(["git", "-C", str(where), *args], capture_output=True, text=True, check=True)
    return out.stdout.strip()


def tried(where, *args: str) -> int:
    return subprocess.run(["git", "-C", str(where), *args], capture_output=True, text=True, check=False).returncode


class Repos(unittest.TestCase):
    mirrored = False

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.origin, self.backup, self.repo = self.root / "origin.git", self.root / "backup.git", self.root / "repo"
        for bare in (self.origin, self.backup):
            subprocess.run(["git", "init", "--bare", "-q", str(bare)], check=True)
        subprocess.run(["git", "init", "-q", "-b", "main", str(self.repo)], check=True)
        for key, value in (("user.name", "t"), ("user.email", "t@example.org"), ("commit.gpgsign", "false")):
            git(self.repo, "config", key, value)
        git(self.repo, "remote", "add", "origin", str(self.origin))
        git(self.repo, "remote", "add", "backup", str(self.backup))
        self.commit(self.repo, "a.txt", "one\n")
        git(self.repo, "push", "-q", "origin", "main")
        if self.mirrored:
            git(self.repo, "config", "precheck.mirror", "backup")
        self.cfg = make_config(self.root, repo=self.repo)
        self.state = patch_writes()
        self.addCleanup(self.state.stop)

    def commit(self, where, name: str, text: str = "t\n", message: str = "fix(x): work") -> str:
        (Path(where) / name).write_text(text, encoding="utf-8")
        git(where, "add", name)
        git(where, "commit", "-q", "-m", message)
        return git(where, "rev-parse", "HEAD")

    def tree(self, branch: str = BRANCH, name: str = "x") -> Path:
        path = self.root / "trees" / name
        git(self.repo, "worktree", "add", "-q", "-b", branch, str(path), "main")
        return path

    def holds(self, bare, branch: str = BRANCH) -> str:
        out = subprocess.run(["git", "-C", str(bare), "rev-parse", "--verify", "--quiet", branch], capture_output=True, text=True, check=False)
        return out.stdout.strip()


def patch_writes():
    patcher = mock.patch("tasks.stop_writes.reason", return_value=None)
    patcher.start()
    return patcher


class Strand(Repos):
    mirrored = True

    def kept(self, tree, changes, hub=None, **rec):
        record = job(branch=BRANCH, worktree=str(tree), **rec)
        return dispatch_run._kept(self.cfg, hub or FakeHub(raw_pull()), record, changes, tree, subprocess.run)

    def test_a_held_job_whose_commit_was_never_pushed_has_it_pushed_to_origin_and_mirrored(self):
        tree = self.tree()
        head = self.commit(tree, "w.txt")
        out = self.kept(tree, {"state": "held"}, safety=True, pr=7)
        self.assertEqual((self.holds(self.origin), self.holds(self.backup), out["rescued"]), (head, head, head))

    def test_a_failed_job_with_no_commit_past_the_trunk_pushes_nothing_to_origin(self):
        out = self.kept(self.tree(), {"state": "failed"})
        self.assertEqual((self.holds(self.origin), "rescued" in out), ("", False))

    def test_an_armed_pull_request_is_unarmed_before_the_push_and_drafted_while_the_head_is_a_wip_commit(self):
        tree = self.tree()
        (tree / "w.txt").write_text("w\n", encoding="utf-8")
        hub = FakeHub(raw_pull(armed=True))
        out = self.kept(tree, {"state": "stopped", "stop": "wall"}, hub, pr=7)
        self.assertEqual(self.holds(self.origin), out["wip"])
        self.assertLess(hub.calls.index("disarm 7"), hub.calls.index("draft 7"))
        self.assertTrue(hub.pulls[7]["isDraft"] and hub.pulls[7]["autoMergeRequest"] is None)

    def test_a_real_commit_is_pushed_with_its_pull_request_unarmed_and_left_ready(self):
        tree = self.tree()
        self.commit(tree, "w.txt")
        hub = FakeHub(raw_pull(armed=True))
        self.kept(tree, {"state": "blocked"}, hub, pr=7)
        self.assertIn("disarm 7", hub.calls)
        self.assertNotIn("draft 7", hub.calls)

    def test_an_unfinished_job_gets_a_draft_only_at_the_head_it_pushed_and_only_when_no_pull_request_is_open(self):
        """The 12-31 Havne jobs stopped or blocked with their branch on GitHub and no pull request: the runner opens the
        draft, never armed, through the body checks, saying the job did not finish; a remote head that is not the
        worktree's, or an open pull request, opens nothing."""
        rows = [("a stopped job with its head pushed", "stopped", False, (), True),
                ("a blocked job with its head pushed", "blocked", False, (), True),
                ("a remote head that differs", "stopped", True, (), False),
                ("an open pull request", "stopped", False, ("open",), False)]
        for name, state, moved, pulls, opened in rows:
            with self.subTest(name):
                slug = name.replace(" ", "-")
                branch = f"dispatch/{slug}"
                tree = self.tree(branch, slug)
                head = self.commit(tree, "w.txt", message="fix(x): half the work")
                git(tree, "push", "-q", "origin", f"HEAD:refs/heads/{branch}")
                if moved:
                    head = self.commit(tree, "v.txt", message="fix(x): more work")
                (tree / dispatch_unpushed.BODY_FILE).write_text("The first half of the change.\n", encoding="utf-8")
                hub = FakeHub(*[raw_pull(number=3, branch=branch)] * len(pulls))
                hub.text_check = True
                rec = job(branch=branch, worktree=str(tree), intent="open an unfinished job's draft")
                out = dispatch_run._kept(self.cfg, hub, rec, {"state": state, "stop": "wall"}, tree, subprocess.run)
                created = [c for c in hub.calls if c.startswith("create")]
                self.assertEqual((created, [c for c in hub.calls if c.startswith("arm")]), ([f"create {branch}"] if opened else [], []))
                if not opened:
                    self.assertNotIn("unfinished_pr", out)
                    continue
                number = out["unfinished_pr"]
                pull = hub.pulls[number]
                self.assertEqual((out["pr"], pull["isDraft"], pull["autoMergeRequest"], out["head"]), (number, True, None, head))
                self.assertEqual(pull["body"], "Design intent: open an unfinished job's draft\n\n"
                                 + dispatch_unfinished.LINE.format(ended=state, head=head[:7]) + "\n\nThe first half of the change.\n")
                self.assertEqual(hub.titles, ["fix(x): half the work"])
                self.assertIn(f"draft #{number} opened at {head[:7]}: the job did not finish", out["note"])

    def test_a_pull_request_that_cannot_be_unarmed_is_not_pushed_to(self):
        tree = self.tree()
        self.commit(tree, "w.txt")
        out = self.kept(tree, {"state": "blocked"}, FakeHub(raw_pull(armed=True), disarm_works=False), pr=7)
        self.assertIn("not pushed", out["rescue_failed"])
        self.assertEqual(self.holds(self.origin), "")


class Scratch(Repos):
    """A job's untracked `.dispatch-*` file at its worktree's root, a commit message file, is no uncommitted work."""

    def kept(self, tree, changes, **rec):
        return dispatch_run._kept(self.cfg, FakeHub(raw_pull()), job(branch=BRANCH, worktree=str(tree), **rec), changes, tree, subprocess.run)

    def test_only_an_untracked_dispatch_file_at_the_root_is_not_work(self):
        self.commit(self.repo, ".dispatch-tracked.txt", "t\n")
        (self.repo / "sub").mkdir()
        cases = (("a message file", {".dispatch-commit.txt": "m\n"}, False),
                 ("the body file", {".dispatch-body.md": "b\n"}, False),
                 ("two of them", {".dispatch-commit.txt": "m\n", ".dispatch-msg": "m\n"}, False),
                 ("one and another file", {".dispatch-commit.txt": "m\n", "stray.txt": "s\n"}, True),
                 ("a nested one", {"sub/.dispatch-commit.txt": "m\n"}, True),
                 ("a name past the prefix", {"dispatch-commit.txt": "m\n"}, True),
                 ("a tracked one changed", {".dispatch-tracked.txt": "changed\n"}, True))
        for name, files, work in cases:
            with self.subTest(name):
                for rel, text in files.items():
                    (self.repo / rel).write_text(text, encoding="utf-8")
                self.assertEqual(dispatch_unpushed.changed(self.repo), work)
                git(self.repo, "checkout", "-q", "--", ".dispatch-tracked.txt")
                for rel in files:
                    if rel != ".dispatch-tracked.txt":
                        (self.repo / rel).unlink()

    def test_a_round_with_only_a_scratch_file_ends_as_its_draft_with_the_file_removed_and_the_body_file_kept(self):
        for name, safety in (("a task", False), ("a safety task", True)):
            with self.subTest(name):
                tree = self.tree(f"dispatch/{name.replace(' ', '-')}", name.replace(" ", "-"))
                self.commit(tree, "w.txt")
                for file in (".dispatch-commit.txt", ".dispatch-body.md"):
                    (tree / file).write_text("m\n", encoding="utf-8")
                out = self.kept(tree, {"state": "draft"}, pr=7, safety=safety)
                self.assertEqual(out, {})
                self.assertEqual(git(tree, "status", "--porcelain", "--untracked-files=all"), "?? .dispatch-body.md")
                self.assertFalse(dispatch_job.dirty(tree))

    def test_a_scratch_file_beside_other_work_is_removed_and_the_work_is_committed_without_it(self):
        tree = self.tree()
        for file in (".dispatch-commit.txt", "w.txt"):
            (tree / file).write_text("m\n", encoding="utf-8")
        out = self.kept(tree, {"state": "draft"}, pr=7)
        self.assertEqual((out["state"], git(tree, "show", "--name-only", "--format=", "HEAD"), (tree / ".dispatch-commit.txt").exists()),
                         ("stopped", "w.txt", False))

    def test_a_wip_stop_commit_holds_no_untracked_scratch_file_that_was_not_removed_but_a_tracked_one_changed(self):
        """`save` alone, as the sweep's save of a lost round and a file `clear` could not remove run it."""
        self.commit(self.repo, ".dispatch-tracked.txt", "t\n")
        for name, files, held in (("work and a message file", {"w.txt": "w\n", ".dispatch-commit.txt": "m\n", ".dispatch-body.md": "b\n"}, "w.txt"),
                                  ("a tracked one changed", {".dispatch-tracked.txt": "changed\n", "w.txt": "w\n", ".dispatch-commit.txt": "m\n"},
                                   ".dispatch-tracked.txt\nw.txt")):
            with self.subTest(name):
                tree = self.tree(f"dispatch/{name.replace(' ', '-')}", name.replace(" ", "-"))
                for rel, text in files.items():
                    (tree / rel).write_text(text, encoding="utf-8")
                out = dispatch_wip.save(self.cfg, job(branch=BRANCH, worktree=str(tree)), {"state": "lost"}, tree)
                self.assertEqual((out.get("wip_kind"), git(tree, "show", "--name-only", "--format=", "HEAD")), ("lost", held), out)
                self.assertTrue((tree / ".dispatch-commit.txt").exists())

    def test_a_lost_rounds_scratch_file_stays_until_its_pass_is_otherwise_established(self):
        tree = self.tree()
        (tree / ".dispatch-commit.txt").write_text("m\n", encoding="utf-8")
        (tree / "w.txt").write_text("w\n", encoding="utf-8")
        self.assertIsNone(dispatch_strand.kept_pass(self.cfg, tree, job(branch=BRANCH, worktree=str(tree), started="2026-01-01T00:00:00+00:00")))
        self.assertTrue((tree / ".dispatch-commit.txt").exists())


class Sweep(Repos):
    mirrored = True

    def run_sweep(self, *records):
        said = []
        found = dispatch_strand.sweep(self.cfg, list(records), FakeHub(raw_pull()), said.append)
        return found, said

    def dead(self, tree, **kw):
        rec = job(branch=BRANCH, state="lost", fault="lost", worktree=str(tree), runner_pid=999999, **kw)
        dispatch_state.write(self.cfg.state_dir, rec)
        return rec

    def test_a_dead_job_with_a_commit_origin_lacks_is_pushed_and_the_rescue_is_recorded_once(self):
        tree = self.tree()
        head = self.commit(tree, "w.txt")
        rec = self.dead(tree)
        found, said = self.run_sweep(rec)
        self.assertEqual((self.holds(self.origin), self.holds(self.backup), rec["rescued"], len(found)), (head, head, head, 1))
        self.assertIn("rescued", said[0])
        self.assertEqual(dispatch_state.read_all(self.cfg.state_dir)[0]["rescued"], head)
        with mock.patch.object(dispatch_strand, "push") as again:
            self.run_sweep(rec)
        again.assert_not_called()

    def test_a_lost_job_whose_head_it_pushed_has_no_pull_request_gets_its_draft_once(self):
        tree = self.tree()
        head = self.commit(tree, "w.txt")
        git(tree, "push", "-q", "origin", f"HEAD:refs/heads/{BRANCH}")
        rec = self.dead(tree)
        hub, said = FakeHub(), []
        dispatch_strand.sweep(self.cfg, [rec], hub, said.append)
        self.assertEqual((rec["unfinished_pr"], hub.pulls[1]["isDraft"], [c for c in hub.calls if c.startswith(("create", "arm"))]),
                         (1, True, [f"create {BRANCH}"]))
        self.assertIn(dispatch_unfinished.LINE.format(ended="lost", head=head[:7]), hub.pulls[1]["body"])
        self.assertIn(f"x: draft #1 opened at {head[:7]}", said[0])
        dispatch_strand.sweep(self.cfg, [rec], FakeHub(), said.append)
        self.assertEqual(len(said), 1)

    def test_a_lost_jobs_tree_with_changes_is_committed_then_pushed(self):
        tree = self.tree()
        (tree / "w.txt").write_text("w\n", encoding="utf-8")
        rec = self.dead(tree)
        self.run_sweep(rec)
        self.assertEqual(git(self.origin, "log", "-1", "--format=%s", BRANCH), "wip(x): stopped at lost")

    def test_a_job_with_a_live_process_or_a_pushed_head_is_left_alone(self):
        tree = self.tree()
        self.commit(tree, "w.txt")
        live = job(branch=BRANCH, state="running", worktree=str(tree), runner_pid=os.getpid())
        with mock.patch("tasks.dispatch_state.runner_alive", return_value=True):
            self.assertEqual(self.run_sweep(live)[0], [])
        self.assertEqual(self.holds(self.origin), "")
        git(tree, "push", "-q", "origin", f"HEAD:refs/heads/{BRANCH}")
        self.assertEqual(self.run_sweep(self.dead(tree))[0], [])

    def test_a_head_whose_hook_on_push_failed_at_the_rounds_end_is_never_pushed_past_its_hook(self):
        tree = self.tree()
        head = self.commit(tree, "w.txt")
        rec = self.dead(tree, round_push_failed=head)
        rec.update(state="blocked", fault=None)
        self.assertEqual((self.run_sweep(rec), self.holds(self.origin)), (([], []), ""))

    def test_a_push_that_failed_is_tried_again_by_the_next_sweep(self):
        tree = self.tree()
        head = self.commit(tree, "w.txt")
        rec = self.dead(tree)
        good = git(self.repo, "remote", "get-url", "origin")
        git(self.repo, "remote", "set-url", "origin", str(self.root / "missing.git"))
        found, said = self.run_sweep(rec)
        self.assertEqual((found, "rescue_seen" in rec, "not rescued" in said[0]), ([], False, True))
        git(self.repo, "remote", "set-url", "origin", good)
        found, _ = self.run_sweep(rec)
        self.assertEqual((len(found), self.holds(self.origin), "rescue_failed" in rec), (1, head, False))

    def test_the_fill_path_sweeps_dead_jobs_and_runs_the_prune_at_most_once_in_its_window(self):
        tree = self.tree()
        head = self.commit(tree, "w.txt")
        rec = self.dead(tree)
        said = []
        with mock.patch.object(dispatch_prune, "apply") as prune:
            for _ in range(2):
                dispatch._settle_records(self.cfg, [rec], FakeHub(raw_pull()), None, said.append, subprocess.run)
        self.assertEqual(self.holds(self.origin), head)
        prune.assert_called_once()


class Merging(Repos):
    def setUp(self):
        super().setUp()
        tree = self.tree()
        self.commit(tree, "w.txt")
        git(tree, "push", "-q", "origin", f"HEAD:refs/heads/{BRANCH}")
        self.notify = mock.Mock(return_value="")
        self.popen = mock.Mock()
        self.hub = FakeHub(raw_pull(mergeable="CONFLICTING"))
        for target, kw in (("tasks.dispatch_end.held_items", {"return_value": []}), ("tasks.dispatch_run.start_gate", {"return_value": None})):
            patcher = mock.patch(target, **kw)
            patcher.start()
            self.addCleanup(patcher.stop)
        patcher = mock.patch("tasks.dispatch_run.spawn", return_value=4242)
        self.spawned = patcher.start()
        self.addCleanup(patcher.stop)

    def fix(self, problem: str = "conflict"):
        rec = job(branch=BRANCH, pr=7, head=self.holds(self.origin), state="held")
        return rec, dispatch_run.start_fix(self.cfg, self.hub, rec, [rec], problem, self.notify, self.popen)

    def test_a_branch_behind_the_trunk_takes_it_by_a_merge_pushed_with_no_model_and_no_fix_round(self):
        self.commit(self.repo, "t.txt", "trunk\n", "chore(x): trunk")
        git(self.repo, "push", "-q", "origin", "main")
        rec, said = self.fix()
        self.spawned.assert_not_called()
        self.assertIn("no model", said)
        self.assertEqual(tried(self.origin, "merge-base", "--is-ancestor", "main", BRANCH), 0)
        self.assertEqual(git(self.origin, "rev-list", "--count", "--merges", BRANCH), "1")
        self.assertEqual(rec["merged_main"], self.holds(self.origin))
        self.assertEqual([r for r in dispatch_state.read_all(self.cfg.state_dir) if r["kind"] == "fix"], [])

    def test_the_pull_request_the_merge_unarmed_is_armed_again_by_the_event_handler_when_green_and_never_when_wip_or_safety(self):
        self.commit(self.repo, "t.txt", "trunk\n", "chore(x): trunk")
        git(self.repo, "push", "-q", "origin", "main")
        self.hub = FakeHub(raw_pull(armed=True, mergeable="CONFLICTING", head=self.holds(self.origin)))
        rec = job(branch=BRANCH, pr=7, head=self.holds(self.origin), state="armed")
        self.assertIn("no model", dispatch_run.start_fix(self.cfg, self.hub, rec, [rec], "conflict", self.notify, self.popen))
        self.assertEqual(rec["state"], "ready")
        for label, pull, safety in (("green", {}, False), ("draft", {"isDraft": True}, False), ("safety", {}, True)):
            with self.subTest(label), mock.patch("tasks.dispatch_hold.arm_held", return_value=None):
                self.hub.pulls[7].update({"autoMergeRequest": None, "mergeable": "MERGEABLE", "headRefOid": rec["head"], "isDraft": False, **pull})
                self.hub.calls.clear()
                dispatch_end.handle(self.cfg, self.hub, {**rec, "safety": safety}, [])
                self.assertEqual("arm 7" in self.hub.calls, label == "green")

    def test_no_trunk_merge_is_pushed_to_an_approved_green_mergeable_pull_request(self):
        """Havne #577 and #584 (12-27): a pull request that could merge now took a trunk merge and its CI began again."""
        self.commit(self.repo, "t.txt", "trunk\n", "chore(x): trunk")
        git(self.repo, "push", "-q", "origin", "main")
        head = self.holds(self.origin)
        records = self.root / "records"
        with mock.patch("tasks.dispatch_end.records_dir", return_value=records):
            path = dispatch_end.pr_review.record_path(dispatch_end.Board(records / "tasks"), self.cfg.github, 7, head)
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text('{"review": {"event": "APPROVE"}}', encoding="utf-8")
            self.hub.pulls[7].update(mergeable="MERGEABLE", mergeStateStatus="CLEAN", headRefOid=head)
            rec, said = self.fix("red")
            self.assertIn("approved, green and mergeable", said)
            self.assertEqual((self.holds(self.origin), "merged_main" in rec), (head, False))
            self.spawned.assert_not_called()
            for state, review in (("BLOCKED", "APPROVE"), ("CLEAN", "COMMENT")):
                with self.subTest(state=state, review=review):
                    self.hub.pulls[7]["mergeStateStatus"] = state
                    path.write_text('{"review": {"event": "%s"}}' % review, encoding="utf-8")
                    rec, said = self.fix("red")
                    self.assertIn("no model", said)
                    git(self.repo, "fetch", "-q", "origin")
                    git(self.repo, "push", "-q", "-f", "origin", f"{head}:refs/heads/{BRANCH}")
            path.write_text("{not json", encoding="utf-8")
            self.hub.pulls[7]["mergeStateStatus"] = "CLEAN"
            rec, said = self.fix("red")
            self.assertIn("cannot be read", said)
            self.assertEqual(self.holds(self.origin), head)

    def test_no_fix_round_starts_for_an_approved_green_mergeable_pull_request_that_holds_the_trunk_head(self):
        """The clean check runs whatever behind() says: a branch already at the trunk's head takes no fix round either."""
        head = self.holds(self.origin)
        records = self.root / "records"
        with mock.patch("tasks.dispatch_end.records_dir", return_value=records):
            path = dispatch_end.pr_review.record_path(dispatch_end.Board(records / "tasks"), self.cfg.github, 7, head)
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text('{"review": {"event": "APPROVE"}}', encoding="utf-8")
            self.hub.pulls[7].update(mergeable="MERGEABLE", mergeStateStatus="CLEAN", headRefOid=head)
            for problem in ("red", "conflict"):
                with self.subTest(problem):
                    rec, said = self.fix(problem)
                    self.assertIn("it can merge now and waits for arm on approval or a person", said)
                    self.assertNotIn("merged_main", rec)
                    self.spawned.assert_not_called()
            self.hub.pulls[7]["mergeStateStatus"] = "BLOCKED"
            rec, said = self.fix("red")
            self.assertNotIn("approved, green and mergeable", said)
            self.spawned.assert_called()

    def test_a_real_conflict_is_still_a_model_fix_round_and_the_branch_is_untouched(self):
        self.commit(self.repo, "w.txt", "other\n", "chore(x): clash")
        git(self.repo, "push", "-q", "origin", "main")
        before = self.holds(self.origin)
        rec, said = self.fix()
        self.spawned.assert_called_once()
        self.assertEqual(self.holds(self.origin), before)
        self.assertIn("fix job 1", said)

    def test_a_branch_not_behind_goes_to_the_model_round(self):
        self.fix()
        self.spawned.assert_called_once()

    def test_a_round_that_only_merged_the_trunk_is_told_apart_and_is_not_counted(self):
        tree = self.root / "trees" / "x"
        before = git(tree, "rev-parse", "HEAD")
        self.commit(self.repo, "t.txt", "trunk\n", "chore(x): trunk")
        git(self.repo, "push", "-q", "origin", "main")
        git(tree, "fetch", "-q", "origin")
        git(tree, "merge", "-q", "--no-edit", "origin/main")
        self.assertTrue(dispatch_merge.trunk_only(self.cfg, tree, before))
        self.commit(tree, "own.txt")
        self.assertFalse(dispatch_merge.trunk_only(self.cfg, tree, before))
        rows = [dispatch_state.new_record("x", "fix", "t", "sonnet", "high", False, None, n) for n in (1, 2)]
        for row in rows:
            row.update(client_started=True)
        rows[1]["merge_main"] = True
        self.assertEqual(dispatch_state.fix_rounds_run(rows, "x"), 1)


class Prune(Repos):
    mirrored = True

    def setUp(self):
        super().setUp()
        self.hub = FakeHub()
        self.said = []

    def branch(self, name: str = "b", commits: int = 1, push: bool = True, back: bool = False, local: bool = True):
        branch = f"dispatch/{name}"
        tree = self.tree(branch, name)
        for n in range(commits):
            self.commit(tree, f"{name}{n}.txt")
        if push:
            git(tree, "push", "-q", "origin", f"HEAD:refs/heads/{branch}")
        if back:
            git(tree, "push", "-q", "backup", f"HEAD:refs/heads/{branch}")
        return branch, tree

    def record(self, branch: str, tree, state: str = "failed", **kw):
        return job(branch=branch, worktree=str(tree), state=state, **kw)

    def judge(self, rec=None, now=None, days=None):
        if days:
            self.cfg = self.cfg._replace(branch_keep_days=days)
        verdicts = dispatch_prune.plan(self.cfg, [rec] if rec else [], self.hub, now=now)
        return {v.branch: v for v in verdicts}

    def test_a_merged_pull_request_deletes_the_branch_its_worktree_and_the_local_branch(self):
        branch, tree = self.branch()
        rec = self.record(branch, tree, state="merged", pr=7)
        merged = raw_pull(state="MERGED", branch=branch, head=git(tree, "rev-parse", "HEAD"))
        verdicts = dispatch_prune.apply(self.cfg, [rec], FakeHub(merged), self.said.append)
        self.assertEqual([v.delete for v in verdicts], [True])
        self.assertEqual((self.holds(self.origin, branch), tree.exists(), tried(self.repo, "rev-parse", "--verify", "--quiet", branch)), ("", False, 1))

    def test_a_merged_jobs_worktree_that_held_only_its_commit_message_file_is_removed(self):
        branch, tree = self.branch()
        (tree / ".dispatch-commit.txt").write_text("fix(x): work\n", encoding="utf-8")
        rec = self.record(branch, tree, state="merged", pr=7)
        self.assertEqual(dispatch_run._kept(self.cfg, FakeHub(), rec, {"state": "draft"}, tree, subprocess.run), {})
        merged = raw_pull(state="MERGED", branch=branch, head=git(tree, "rev-parse", "HEAD"))
        dispatch_prune.apply(self.cfg, [rec], FakeHub(merged), self.said.append)
        self.assertEqual((tree.exists(), self.holds(self.origin, branch)), (False, ""))

    def test_a_closed_or_absent_pull_request_with_every_commit_on_the_trunk_deletes_it(self):
        branch, tree = self.branch(commits=0)
        git(tree, "push", "-q", "origin", f"HEAD:refs/heads/{branch}")
        verdicts = dispatch_prune.apply(self.cfg, [self.record(branch, tree)], self.hub, self.said.append)
        self.assertTrue(verdicts[0].delete, verdicts[0].why)
        self.assertEqual(self.holds(self.origin, branch), "")

    def test_a_branch_the_backup_holds_is_deleted_only_once_its_last_commit_is_old_enough(self):
        branch, tree = self.branch(back=True)
        rec = self.record(branch, tree)
        fresh = self.judge(rec, days=7)[branch]
        self.assertFalse(fresh.delete)
        self.assertIn("branch_keep_days 7", fresh.why)
        old = self.judge(rec, now=time.time() + 8 * DAY, days=7)[branch]
        self.assertTrue(old.delete, old.why)

    def test_a_stand_in_for_an_unreadable_record_keeps_its_branch(self):
        branch, tree = self.branch(commits=0)
        git(tree, "push", "-q", "origin", f"HEAD:refs/heads/{branch}")
        stand_in = self.record(branch, tree, state="unreadable")
        verdict = self.judge(stand_in)[branch]
        self.assertFalse(verdict.delete)
        self.assertIn("live job", verdict.why)
        self.assertNotEqual(self.holds(self.origin, branch), "")

    def test_the_keeps_each_say_why(self):
        live, live_tree = self.branch("live", back=True)
        opened, opened_tree = self.branch("opened", back=True)
        nobackup, nobackup_tree = self.branch("nobackup")
        unknown, _ = self.branch("unknown", back=True)
        self.hub = FakeHub(raw_pull(number=9, branch=opened))
        records = [self.record(live, live_tree, state="running"), self.record(opened, opened_tree, pr=9),
                   self.record(nobackup, nobackup_tree)]
        far = time.time() + 30 * DAY
        said = {v.branch: v for v in dispatch_prune.plan(self.cfg, records, self.hub, now=far)}
        self.assertEqual({k: v.delete for k, v in said.items()}, {live: False, opened: False, nobackup: False, unknown: False})
        self.assertIn("live job", said[live].why)
        self.assertIn("open pull request #9", said[opened].why)
        self.assertIn("backup remote does not hold its head", said[nobackup].why)
        self.assertIn("no job record", said[unknown].why)

    def test_a_repository_with_no_mirror_keeps_every_branch_that_has_a_commit_off_the_trunk(self):
        branch, tree = self.branch(back=True)
        git(self.repo, "config", "--unset", "precheck.mirror")
        said = self.judge(self.record(branch, tree), now=time.time() + 30 * DAY)[branch]
        self.assertFalse(said.delete)
        self.assertIn("no backup remote", said.why)

    def test_an_unreadable_pull_request_state_and_a_dirty_worktree_and_unpushed_local_work_keep_the_branch(self):
        branch, tree = self.branch(back=True)
        rec = self.record(branch, tree)
        far = time.time() + 30 * DAY
        with mock.patch.object(self.hub, "for_branch", side_effect=HubError("down")):
            self.assertIn("cannot be read", self.judge(rec, now=far)[branch].why)
        (tree / "dirty.txt").write_text("d\n", encoding="utf-8")
        dirty = dispatch_prune.apply(self.cfg, [rec], self.hub, self.said.append, now=far)[0]
        self.assertEqual((dirty.delete, dirty.why), (False, "kept: its worktree holds work"))
        self.assertNotEqual(self.holds(self.origin, branch), "")
        (tree / "dirty.txt").unlink()
        self.commit(tree, "late.txt")
        self.assertFalse(self.judge(rec, now=far)[branch].delete)

    def test_a_merged_branch_with_a_local_commit_origin_and_the_backup_lack_is_kept(self):
        branch, tree = self.branch(back=True)
        self.commit(tree, "late.txt")
        rec = self.record(branch, tree, state="merged", pr=7)
        self.hub = FakeHub(raw_pull(state="MERGED", branch=branch, head=git(self.repo, "rev-parse", f"origin/{branch}")))
        said = self.judge(rec)[branch]
        self.assertFalse(said.delete)
        self.assertIn("local branch", said.why)

    def test_a_merged_branch_with_commits_pushed_after_the_merge_is_kept_unless_the_backup_holds_them(self):
        branch, tree = self.branch(back=True)
        merged_head = git(tree, "rev-parse", "HEAD")
        self.commit(tree, "after.txt")
        git(tree, "push", "-q", "origin", f"HEAD:refs/heads/{branch}")
        rec = self.record(branch, tree, state="merged", pr=7)
        self.hub = FakeHub(raw_pull(state="MERGED", branch=branch, head=merged_head))
        kept = self.judge(rec)[branch]
        self.assertEqual((kept.delete, kept.why), (False, "kept: commits after the merge"))
        git(tree, "push", "-q", "backup", f"HEAD:refs/heads/{branch}")
        self.assertTrue(self.judge(rec)[branch].delete)

    def test_a_branch_gone_from_origin_after_the_first_fetch_is_pruned_and_only_dispatch_refs_of_origin_are(self):
        branch, tree = self.branch(back=True)
        git(self.repo, "push", "-q", "origin", "main:refs/heads/other/x")
        git(self.repo, "fetch", "-q", "origin")
        git(self.repo, "fetch", "-q", "backup")
        refs = {"origin": f"refs/remotes/origin/{branch}", "other": "refs/remotes/origin/other/x", "backup": f"refs/remotes/backup/{branch}"}
        for name in refs.values():
            self.assertEqual(tried(self.repo, "rev-parse", "--verify", "--quiet", name), 0, name)
        git(self.origin, "branch", "-D", branch)
        git(self.origin, "branch", "-D", "other/x")
        git(self.backup, "branch", "-D", branch)
        calls = []

        def run(cmd, **kw):
            calls.append(cmd)
            return subprocess.run(cmd, **kw)

        verdicts = dispatch_prune.apply(self.cfg, [self.record(branch, tree)], self.hub, self.said.append, run=run)
        self.assertEqual((verdicts, self.said, [c for c in calls if "--delete" in c]), ([], [], []))
        self.assertEqual({k: tried(self.repo, "rev-parse", "--verify", "--quiet", v) for k, v in refs.items()}, {"origin": 1, "other": 0, "backup": 0})
        git(self.repo, "config", "fetch.prune", "true")
        self.assertEqual(dispatch_prune.plan(self.cfg, [], self.hub), [])
        self.assertEqual({k: tried(self.repo, "rev-parse", "--verify", "--quiet", v) for k, v in refs.items()}, {"origin": 1, "other": 0, "backup": 0})

    def test_a_failed_remote_delete_says_the_end_of_gits_error_behind_a_long_warning(self):
        branch, tree = self.branch(commits=0)
        git(tree, "push", "-q", "origin", f"HEAD:refs/heads/{branch}")
        hook = self.origin / "hooks" / "pre-receive"
        hook.write_text(f"#!/bin/sh\necho 'LONGWARN {'w' * 400}' >&2\nexit 1\n", encoding="utf-8", newline="\n")
        hook.chmod(0o755)
        verdict = dispatch_prune.apply(self.cfg, [self.record(branch, tree)], self.hub, self.said.append)[0]
        self.assertFalse(verdict.delete)
        self.assertIn("kept: the remote branch delete failed: ", verdict.why)
        self.assertIn("failed to push some refs", verdict.why)
        self.assertNotIn("LONGWARN", verdict.why)

    def test_the_dry_run_deletes_nothing_and_the_stop_switch_holds_the_apply(self):
        branch, tree = self.branch(commits=0)
        git(tree, "push", "-q", "origin", f"HEAD:refs/heads/{branch}")
        rec = self.record(branch, tree)
        lines = []
        dispatch_prune.report(dispatch_prune.plan(self.cfg, [rec], self.hub), lines.append)
        self.assertNotEqual(self.holds(self.origin, branch), "")
        self.assertIn("would delete", lines[0])
        with mock.patch("tasks.stop_writes.check", side_effect=dispatch_prune.stop_writes.WritesStopped("stopped")):
            held = dispatch_prune.apply(self.cfg, [rec], self.hub, self.said.append)
        self.assertEqual((held[0].delete, self.holds(self.origin, branch) != ""), (False, True))


if __name__ == "__main__":
    unittest.main()
