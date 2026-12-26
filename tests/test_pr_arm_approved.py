"""Tests of arm on approval: pr-watch arms an approved, green, unheld non-safety pull request once, as the user's own login and on the dispatcher's action record, and never a safety, held, red, unapproved or draft one."""

import clean_env  # noqa: F401  # isort: skip
import json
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

from tasks import dispatch_acts, dispatch_config, dispatch_hold, pr_github, pr_watch  # noqa: E402
from test_pr_review import FakeGh, PullTestCase, blocker  # noqa: E402


def now_at() -> str:
    """GitHub's arm time for an arm taken now: a fixed time goes stale once the clock passes it by SKEW_S."""
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


class ArmGh(FakeGh):
    """FakeGh that also lists changed files, answers the arm mutation with the time it took and reads that time back."""

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.armed, self.arm_took, self.files, self.armed_at = [], True, ["core/a.cpp"], now_at()
        self.pull.update(node_id="PR_node", auto_merge=None)

    def __call__(self, args, input=None, capture_output=True, env=None, check=False, timeout=None):
        path = args[-1]
        if path.partition("?")[0].endswith("/files"):
            listed = [{"filename": name} for name in self.files]
            return SimpleNamespace(returncode=0, stdout=json.dumps(listed).encode(), stderr=b"")
        if args[2] == "graphql" and "enablePullRequestAutoMerge" in args[4]:
            self.armed.append((args[4], args[-3], args[-1], env))
            if self.arm_took:
                self.armed_at = now_at()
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


if __name__ == "__main__":
    unittest.main()
