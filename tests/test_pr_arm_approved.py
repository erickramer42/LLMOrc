"""Tests of arm on approval: pr-watch arms an approved, green, unheld non-safety pull request once, as the user's own login and on the dispatcher's action record, and never a safety, held, red, unapproved or draft one."""

import clean_env  # noqa: F401  # isort: skip
import json
import subprocess
import sys
import unittest
from datetime import datetime, timezone
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

TESTS = Path(__file__).resolve().parent
for p in (TESTS.parent, TESTS):
    if str(p) not in sys.path:
        sys.path.insert(0, str(p))

from tasks import (  # noqa: E402
    dispatch_acts,
    dispatch_config,
    dispatch_hand_read,
    dispatch_hold,
    dispatch_state,
    pr_arm_approved,
    pr_github,
    pr_hand_check,
    pr_sweep_hold,
    pr_watch,
)
from tasks.dispatch_config import HeadlessCheck  # noqa: E402
from test_pr_review import FakeGh, PullTestCase, blocker  # noqa: E402

SWEEP_BODY = "Nightly sweep branch `chore/llmorch-prune-tests-2026-12-29`.\n\n- test(recording): fold the cases"


class ArmGh(FakeGh):
    """FakeGh that also lists changed files, answers the arm mutation and reads the arm time back."""

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.armed, self.arm_took, self.files = [], True, ["core/a.cpp"]
        # trap: an arm time fixed at import reads as a stale read-back once a slow run puts the arm line more than SKEW_S after it
        self.armed_at = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
        self.pull.update(node_id="PR_node", auto_merge=None)

    def __call__(self, args, input=None, capture_output=True, env=None, check=False, timeout=None):
        path = args[-1]
        if path.partition("?")[0].endswith("/files"):
            listed = [{"filename": name} for name in self.files]
            return SimpleNamespace(returncode=0, stdout=json.dumps(listed).encode(), stderr=b"")
        if args[2] == "graphql" and "enablePullRequestAutoMerge" in args[4]:
            self.armed.append((args[4], args[-3], args[-1], env))
            if self.arm_took:
                self.pull["auto_merge"] = {"enabled_by": {"login": "the-owner"}, "merge_method": "squash"}
            body = {"data": {"enablePullRequestAutoMerge": {"pullRequest": {
                "autoMergeRequest": {"enabledAt": self.armed_at} if self.arm_took else None}}}}
            return SimpleNamespace(returncode=0, stdout=json.dumps(body).encode(), stderr=b"")
        if args[2] == "graphql" and "autoMergeRequest { enabledAt }" in args[4]:
            at = {"enabledAt": self.armed_at} if self.pull["auto_merge"] else None
            body = {"data": {"repository": {"pullRequest": {"autoMergeRequest": at}}}}
            return SimpleNamespace(returncode=0, stdout=json.dumps(body).encode(), stderr=b"")
        return super().__call__(args, input, capture_output, env, check, timeout)


class ArmCase(PullTestCase):

    def setUp(self):
        super().setUp()
        self.fake = ArmGh(self.head, self.main_tip)
        self.gh = pr_github.GitHub("owner/demo", token="t", run=self.fake)
        self.state = self.tmp / "dispatch-state"
        self.configure(worktrees="trees", dispatch={
            "client": "agent", "settings_flag": "--settings", "worktree_root": str(self.tmp / "trees"),
            "state_dir": str(self.state), "merge_method": "squash"})

    def watch(self):
        line, = pr_watch.watch_once(self.board, "demo", self.gh)
        return line

    def answered(self, items=()):
        """A pass submits the read and its answer is in; the next pass posts the approval, and arms when it may."""
        line = self.watch()
        self.assertRegex(line, r"^#5 submitted: read ")
        self.answer(line.split()[3], list(items))

    def approved_not_armed(self):
        """An approval posted while arming is on hold, so a test then changes one condition and runs a pass."""
        self.answered()
        with mock.patch.object(dispatch_hold, "arm_held", return_value="held by the project: setup"):
            self.assertIn("; not armed: arming held by the project: setup", self.watch())
        self.assertEqual([p["event"] for p in self.fake.posted], ["APPROVE"])

    def acts(self):
        return [a["action"] for a in dispatch_acts.read(self.state)] if dispatch_acts.path(self.state).exists() else []

    def never(self, why):
        line = self.watch()
        self.assertNotIn("; armed:", line)
        self.assertIn(why, line)
        self.assertEqual((self.fake.armed, self.acts()), ([], []))


class ArmTests(ArmCase):

    def test_an_approved_green_unheld_pull_request_is_armed_once_and_recorded(self):
        self.answered()
        self.assertEqual(self.watch(), f"#5 posted: APPROVE at {self.head[:12]}; armed: auto-merge armed at {self.head[:12]} on approval")
        self.assertEqual(len(self.fake.armed), 1)
        query, node, head, _ = self.fake.armed[0]
        self.assertIn("mergeMethod: SQUASH", query)
        self.assertEqual((node, head), ("id=PR_node", f"head={self.head}"))
        acts = dispatch_acts.read(self.state)
        self.assertEqual([(a["pr"], a["head"], a["action"]) for a in acts], [(5, self.head, "arm"), (5, self.head, "confirm")])
        self.assertEqual((acts[1]["ref"], acts[1]["at"]), (acts[0]["id"], self.fake.armed_at))
        self.assertEqual(dispatch_acts.who_armed(acts, 5, self.fake.armed_at), dispatch_acts.OURS)
        for _ in range(2):
            self.fake.pull["auto_merge"] = None
            self.assertNotIn("; armed:", self.watch())
        self.assertEqual((len(self.fake.armed), self.acts()), (1, ["arm", "confirm"]))

    def test_the_arm_runs_as_the_users_own_login_with_no_token(self):
        self.answered()
        with mock.patch.dict("os.environ", {"GH_TOKEN": "t", pr_github.TOKEN_VAR: "t"}):
            self.assertIn("; armed:", self.watch())
        env = self.fake.armed[0][3]
        self.assertEqual([k for k in env if k in pr_github.USER_DROPS], [])

    def test_a_failed_arm_that_did_not_take_is_voided_and_may_be_tried_again(self):
        self.fake.arm_took = False
        self.answered()
        self.assertIn("; not armed: GitHub did not arm auto-merge on #5", self.watch())
        self.assertEqual(self.acts(), ["arm", "void"])
        self.fake.arm_took = True
        self.assertIn("; armed:", self.watch())

    def test_a_project_with_no_dispatcher_is_never_armed(self):
        self.configure(dispatch=None)
        self.answered()
        self.assertEqual(self.watch(), f"#5 posted: APPROVE at {self.head[:12]}{pr_watch.READY}")
        self.assertEqual(self.fake.armed, [])

    def test_a_sweeps_pull_request_is_no_ready_to_merge_until_a_hand_check_stands_at_its_head(self):
        self.configure(dispatch=None)
        self.answered()
        self.fake.pull["body"] = SWEEP_BODY
        self.assertEqual(self.watch(), f"#5 posted: APPROVE at {self.head[:12]}")
        pr_hand_check.record(self.board, "owner/demo", 5, self.head, "read it", [])
        self.assertIn(pr_watch.READY, self.watch())


class NeverArmedTests(ArmCase):

    def test_a_safety_label_is_never_armed(self):
        self.approved_not_armed()
        self.fake.pull["labels"] = [{"name": "safety"}]
        self.never("; not armed: it is a safety pull request")

    def test_an_abi_label_is_never_armed(self):
        self.approved_not_armed()
        self.fake.pull["labels"] = [{"name": "abi"}]
        self.never("; not armed: it is a safety pull request")

    def test_a_change_to_a_safety_file_is_never_armed(self):
        self.approved_not_armed()
        cfg = dispatch_config.load("demo", self.projects)._replace(safety_globs=("core/**",))
        with mock.patch.object(dispatch_config, "load", return_value=cfg):
            self.never("; not armed: it changes a safety file")
            self.fake.files = []
            self.fake.files = None
            self.fake.files = ["core/a.cpp"]

    def test_a_red_head_is_never_armed(self):
        self.approved_not_armed()
        self.fake.status["statuses"] = [{"context": "ci-result", "state": "failure"}]
        self.never("; not armed: the checks at")

    def test_a_pending_head_is_never_armed(self):
        self.approved_not_armed()
        self.fake.status["statuses"] = [{"context": "ci-result", "state": "pending"}]
        self.never("; not armed: the checks at")

    def test_a_held_pull_request_is_never_armed(self):
        self.approved_not_armed()
        job = {**dispatch_state.new_record("x", "task", "do it", "sonnet", "high", False, None), "state": "ready", "pr": 5,
               "head": self.head, "pre_read": {"state": "findings", "head": self.head,
                                               "findings": [{"file": "core/a.cpp", "line": 3, "severity": "blocker"}]}}
        dispatch_state.write(self.state, job)
        self.never("; not armed: held: the pre-read at")
        with mock.patch.object(pr_arm_approved, "_why_not", return_value=""):
            self.never("; not armed: held: the pre-read at")
        dispatch_state.write(self.state, {**job, "state": "dropped"})
        pr_watch.hold(self.board, "demo", 5, "owner reads it first")
        self.never("#5 held: owner reads it first")

    def test_an_unapproved_pull_request_is_never_armed(self):
        self.answered([blocker()])
        self.never("#5 posted: REQUEST_CHANGES")
        self.assertEqual([p["event"] for p in self.fake.posted], ["REQUEST_CHANGES"])

    def test_a_draft_is_never_armed(self):
        self.approved_not_armed()
        self.fake.pull["draft"] = True
        self.never("")

    def test_a_hold_on_arming_is_kept(self):
        self.answered()
        with mock.patch.object(dispatch_hold, "arm_held", return_value="held by the project: night run"):
            self.never("; not armed: arming held by the project: night run")

    def test_an_arm_the_dispatcher_cannot_record_is_not_made(self):
        self.answered()
        with mock.patch.object(dispatch_acts, "record", side_effect=OSError("disk full")):
            self.assertIn("; not armed: the arm could not be put on the dispatcher's action record: disk full", self.watch())
        self.assertEqual(self.fake.armed, [])

    def test_a_head_that_moved_while_checked_is_not_armed(self):
        self.approved_not_armed()
        real = pr_github.GitHub.pull

        def pull(gh, number):
            return {**real(gh, number), "head": "f" * 40}
        with mock.patch.object(pr_github.GitHub, "pull", autospec=True, side_effect=pull):
            self.never("; not armed: the pull request moved while it was checked")

    def test_a_refused_arm_reads_the_state_again_and_only_an_open_or_unread_one_is_merge_ready(self):
        self.approved_not_armed()
        real = pr_github.GitHub.pull

        def gone(**now):
            return lambda gh, number: {**real(gh, number), **now}

        def unread(gh, number):
            raise pr_github.TaskError("gh: HTTP 502")
        for what, read, ready in [("merged", gone(state="closed", merged=True), False),
                                  ("closed", gone(state="closed", merged=False), False),
                                  ("open", gone(state="open", merged=False), True),
                                  ("unreadable", unread, True)]:
            with self.subTest(what), mock.patch.object(pr_github.GitHub, "pull", autospec=True, side_effect=read) as pull, \
                    mock.patch.object(dispatch_hold, "arm_held", return_value="held by the project: setup"):
                line = self.watch()
                self.assertIn("; not armed: arming held by the project: setup", line)
                self.assertEqual(pr_watch.READY in line, ready)
                self.assertEqual([c.args[1] for c in pull.call_args_list], [5])


CLEAN_REFUSAL = b"gh: Pull request Pull request is in clean status"


class CleanGh(ArmGh):
    """ArmGh whose arm GitHub refuses as clean, as it does when every requirement is already met, and which answers
    `gh pr merge`: refused when --match-head-commit names a head that is no longer the pull request's."""

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.arm_error, self.merges, self.merge_error = CLEAN_REFUSAL, [], None
        self.move_after_arm = self.move_at_merge = None
        self.lands_then = self.on_arm = None

    def __call__(self, args, input=None, capture_output=True, env=None, check=False, timeout=None):
        if args[1:3] == ["pr", "merge"]:
            self.merges.append((args, env))
            if self.lands_then:
                self.pull.update(state="closed", merged_at="2026-12-28T03:14:20Z")
                if self.lands_then == "timeout":
                    raise subprocess.TimeoutExpired(args, timeout or 1)
                return SimpleNamespace(returncode=1, stdout=b"", stderr=b"gh: HTTP 502")
            if self.move_at_merge:
                self.pull["head"]["sha"] = self.move_at_merge
            wanted = args[args.index("--match-head-commit") + 1]
            if self.merge_error or wanted != self.pull["head"]["sha"]:
                why = self.merge_error or b"gh: Head branch was modified. Review and try the merge again."
                return SimpleNamespace(returncode=1, stdout=b"", stderr=why)
            self.pull.update(state="closed", merged_at="2026-12-28T03:14:20Z")
            return SimpleNamespace(returncode=0, stdout=b"", stderr=b"")
        if args[2] == "graphql" and "enablePullRequestAutoMerge" in args[4] and self.arm_error:
            self.armed.append((args[4], args[-3], args[-1], env))
            if self.move_after_arm:
                self.pull["head"]["sha"] = self.move_after_arm
            if self.on_arm:
                self.on_arm()
            return SimpleNamespace(returncode=1, stdout=b"", stderr=self.arm_error)
        return super().__call__(args, input, capture_output, env, check, timeout)


class CleanMergeTests(ArmCase):
    """GitHub refuses an arm with `Pull request is in clean status` when the pull request could merge now (Havne #577 and
    #584, 12-27): where the arm step would have armed, it merges at the head it checked, recorded like an arm."""

    def setUp(self):
        super().setUp()
        self.fake = CleanGh(self.head, self.main_tip)
        self.gh = pr_github.GitHub("owner/demo", token="t", run=self.fake)

    def test_a_clean_refusal_merges_where_the_arm_would_have_armed_and_never_otherwise(self):
        self.approved_not_armed()
        moved = "f" * 40
        safety_files = dispatch_config.load("demo", self.projects)._replace(safety_globs=("core/**",))
        rows = [
            ("a safety label", lambda: self.fake.pull.update(labels=[{"name": "safety"}]),
             lambda: self.fake.pull.update(labels=[]), "; not armed: it is a safety pull request", 0, []),
            ("a safety file", lambda: self.cfg_patch(safety_files), self.cfg_unpatch,
             "; not armed: it changes a safety file", 0, []),
            ("a held pull request", lambda: pr_watch.hold(self.board, "demo", 5, "owner reads it first"),
             lambda: pr_watch.hold(self.board, "demo", 5, None), "#5 held: owner reads it first", 0, []),
            ("arm on hold", lambda: self.hold_patch("held by the project: release"), self.hold_unpatch,
             "; not armed: arming held by the project: release", 0, []),
            ("a sweep's pull request with no hand check", lambda: self.fake.pull.update(body=SWEEP_BODY),
             lambda: self.fake.pull.update(body=""), f"; not armed: held: {pr_sweep_hold.SWEEP}", 0, []),
            ("a hold set while the arm was refused",
             lambda: setattr(self.fake, "on_arm", lambda: pr_watch.hold(self.board, "demo", 5, "owner reads it first")),
             lambda: (setattr(self.fake, "on_arm", None), pr_watch.hold(self.board, "demo", 5, None)),
             "; not merged: GitHub refused the arm as clean, and the pull request is held: owner reads it first", 0,
             ["arm", "void"]),
            ("a red head", lambda: self.fake.status.update(statuses=[{"context": "ci-result", "state": "failure"}]),
             lambda: self.fake.status.update(statuses=[{"context": "ci-result", "state": "success"}]),
             "; not armed: the checks at", 0, []),
            ("another arm refusal", lambda: setattr(self.fake, "arm_error", b"gh: Resource not accessible"),
             lambda: setattr(self.fake, "arm_error", CLEAN_REFUSAL), "; not armed: gh api graphql arm #5 failed", 0,
             ["arm", "void"]),
            ("the head moved after the arm call", lambda: setattr(self.fake, "move_after_arm", moved),
             lambda: self.unmove("move_after_arm"),
             "; not merged: GitHub refused the arm as clean, and the pull request moved while it was checked", 0,
             ["arm", "void"]),
            ("the head moved between the read and the merge", lambda: setattr(self.fake, "move_at_merge", moved),
             lambda: self.unmove("move_at_merge"), "; not merged: GitHub refused the arm as clean; gh pr merge #5 failed: "
             "gh: Head branch was modified", 1, ["arm", "void", "merge", "void"]),
            ("a gh error on the merge", lambda: setattr(self.fake, "merge_error", b"gh: HTTP 502"),
             lambda: setattr(self.fake, "merge_error", None), "; not merged: GitHub refused the arm as clean; "
             "gh pr merge #5 failed: gh: HTTP 502", 1, ["arm", "void", "merge", "void"]),
            ("the clean refusal", lambda: None, lambda: None,
             f"; merged: GitHub refused the arm as clean, so {self.head[:12]} merged now with squash on approval", 1,
             ["arm", "void", "merge"]),
        ]
        for what, change, undo, says, merges, lines in rows:
            with self.subTest(what):
                before, self.fake.merges = len(self.acts()), []
                change()
                try:
                    line = self.watch()
                finally:
                    undo()
                self.assertIn(says, line)
                self.assertEqual(len(self.fake.merges), merges)
                self.assertEqual(self.acts()[before:], lines)
                self.assertEqual(self.fake.pull["state"], "closed" if what == "the clean refusal" else "open")
        args, env = self.fake.merges[0]
        self.assertEqual(args, ["gh", "pr", "merge", "5", "--repo", "owner/demo", "--squash", "--match-head-commit", self.head])
        self.assertEqual([k for k in env if k in pr_github.USER_DROPS], [])
        acts = dispatch_acts.read(self.state)
        self.assertEqual((acts[-1]["action"], acts[-1]["head"]), ("merge", self.head))
        self.assertNotIn(pr_watch.READY, line)

    def test_a_sweeps_pull_request_merges_on_approval_only_once_a_hand_check_stands_at_its_head(self):
        """Havne #611 (12-29): a nightly sweep's pull request was approved at 11:39:54 and merged by this road at 11:40:03,
        the arm refused as clean, with no hand check and no hold on it."""
        self.approved_not_armed()
        self.fake.pull["body"] = SWEEP_BODY
        for what, check in (("no hand check", None), ("a hand check at another head", "f" * 40)):
            with self.subTest(what):
                if check:
                    pr_hand_check.record(self.board, "owner/demo", 5, check, "read it", [])
                self.assertIn(f"; not armed: held: {pr_sweep_hold.SWEEP}", self.watch())
                self.assertEqual((self.fake.merges, self.acts(), self.fake.pull["state"]), ([], [], "open"))
        pr_hand_check.record(self.board, "owner/demo", 5, self.head, "read it", [])
        self.assertIn(f"; merged: GitHub refused the arm as clean, so {self.head[:12]} merged now with squash", self.watch())
        self.assertEqual((len(self.fake.merges), self.acts(), self.fake.pull["state"]), (1, ["arm", "void", "merge"], "closed"))

    def landed(self, then):
        self.approved_not_armed()
        self.fake.lands_then = then
        line = self.watch()
        self.assertEqual((len(self.fake.merges), self.acts()), (1, ["arm", "void", "merge"]), line)
        self.assertNotIn(pr_watch.READY, line)
        return line

    def test_a_gh_error_after_which_github_reads_it_merged_is_a_merge(self):
        line = self.landed("error")
        self.assertIn(f"; merged: GitHub refused the arm as clean, so {self.head[:12]} merged now with squash", line)
        path = pr_watch.pr_review.record_path(self.board, "owner/demo", 5, self.head)
        self.assertEqual(json.loads(path.read_text(encoding="utf-8"))["merged_on_approval"]["head"], self.head)

    def test_a_timeout_whose_read_back_cannot_run_leaves_the_merge_line_live_and_says_so(self):
        line = self.landed("timeout")
        self.assertIn("; merge unread: GitHub refused the arm as clean; ", line)
        self.assertIn("whether it merged cannot be read", line)

    def cfg_patch(self, cfg):
        self._cfg = mock.patch.object(dispatch_config, "load", return_value=cfg)
        self._cfg.start()

    def cfg_unpatch(self):
        self._cfg.stop()

    def hold_patch(self, why):
        self._hold = mock.patch.object(dispatch_hold, "arm_held", return_value=why)
        self._hold.start()

    def hold_unpatch(self):
        self._hold.stop()

    def unmove(self, name):
        setattr(self.fake, name, None)
        self.fake.pull["head"]["sha"] = self.head


class HandCheckCase(ArmCase):
    """coordination.coordinator_hand_check on: an approval alone arms and merges nothing (Havne, 12-31: two approved
    non-safety pull requests armed and merged with no hand check at their heads)."""

    def setUp(self):
        super().setUp()
        self.configure(coordination={"lane_prefix": "lane", "coordinator": "lane1", "state_dir": str(self.tmp),
                                     "coordinator_hand_check": True})
        self.held = f"held: {pr_arm_approved.HAND_CHECK} {self.head[:12]} (pr-hand-check)"


class HandCheckArmTests(HandCheckCase):

    def test_an_approved_green_head_is_armed_only_once_a_hand_check_stands_at_that_head(self):
        self.approved_not_armed()
        for what, at in (("no hand check", None), ("a hand check at an older head", "f" * 40)):
            with self.subTest(what):
                if at:
                    pr_hand_check.record(self.board, "owner/demo", 5, at, "read it", [])
                self.never(f"; not armed: {self.held}")
        pr_hand_check.record(self.board, "owner/demo", 5, self.head, "read it", [])
        self.assertIn(f"; armed: auto-merge armed at {self.head[:12]} on approval", self.watch())
        self.assertEqual(self.acts(), ["arm", "confirm"])


class HandCheckMergeTests(HandCheckCase):

    def setUp(self):
        super().setUp()
        self.fake = CleanGh(self.head, self.main_tip)
        self.gh = pr_github.GitHub("owner/demo", token="t", run=self.fake)

    def test_a_clean_refusal_merges_only_where_a_hosted_hand_read_at_that_head_counts_as_the_hand_check(self):
        self.approved_not_armed()
        cfg = dispatch_config.load("demo", self.projects)._replace(headless_check=HeadlessCheck("opus", one_in=5, first=0))
        read = {"model": "opus", "state": "done", "findings": [], "dropped": 0, "pr": 5}
        serious = [{"severity": dispatch_hand_read.SERIOUS, "claim": "it drops a row"}]
        rows = [
            ("no hand check", None, {}, f"no headless read at {self.head[:7]} yet"),
            ("a hosted read at an older head", "f" * 40, {}, f"no headless read at {self.head[:7]} yet"),
            ("a hosted read with a serious finding", self.head, {"findings": serious},
             f"the read at {self.head[:7]} has 1 serious finding(s)"),
        ]
        with mock.patch.object(dispatch_config, "load", return_value=cfg):
            for what, at, kw, why in rows:
                with self.subTest(what):
                    if at:
                        dispatch_hand_read._write(dispatch_hand_read.read_path(cfg, 5, at), {**read, "head": at, **kw})
                    self.never(f"; not armed: {self.held}; headless hand check: {why}")
                    self.assertEqual((self.fake.merges, self.fake.pull["state"]), ([], "open"))
            dispatch_hand_read._write(dispatch_hand_read.read_path(cfg, 5, self.head), {**read, "head": self.head})
            line = self.watch()
        self.assertIn(f"; merged: GitHub refused the arm as clean, so {self.head[:12]} merged now with squash", line)
        self.assertEqual((len(self.fake.merges), self.acts(), self.fake.pull["state"]), (1, ["arm", "void", "merge"], "closed"))


if __name__ == "__main__":
    unittest.main()
