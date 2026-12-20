"""A push to an open pull request's branch registers its CI waiter (ADR-0085); payloads are the committed push fixtures, no network."""

import clean_env  # noqa: F401  # isort: skip
import json
import sys
import unittest
from datetime import datetime, timezone
from pathlib import Path
from unittest import mock

TESTS = Path(__file__).resolve().parent
for p in (TESTS.parent, TESTS):
    if str(p) not in sys.path:
        sys.path.insert(0, str(p))

from tasks import gh_webhook, lane_route, pr_ci, pr_notify  # noqa: E402
from test_gh_webhook import ReceiverCase, event_of, fixture  # noqa: E402
from test_main_ci import T0, A, C  # noqa: E402

REGISTER = gh_webhook.REGISTER


def open_pull(branch: str = "feat/x", head: str = C) -> dict:
    return {"number": 256, "state": "open", "head": {"ref": branch, "sha": head}, "base": {"ref": "main", "sha": A}}


class PushRouteTests(unittest.TestCase):

    def test_a_push_asks_for_a_registration_only_for_a_live_branch(self):
        cases = [
            ("a branch push", "push_branch", [(REGISTER, ("feat/x", C))]),
            ("a push to main", "push_main", []),
            ("a branch deleted", "push_branch_deleted", []),
            ("a tag", "push_tag", []),
        ]
        for what, name, want in cases:
            with self.subTest(what):
                self.assertEqual(gh_webhook.route(event_of(name), fixture(name)), want)


class PushRegisterTests(ReceiverCase):

    def setUp(self):
        super().setUp()
        self.gh.open_pulls = [open_pull()]

    def waiters(self) -> list:
        where = pr_ci.waiters_path(self.board, "demo")
        return [json.loads(x) for x in where.read_text(encoding="utf-8").splitlines()] if where.is_file() else []

    def push(self, receiver, name: str = "push_branch", delivery: str = "d-1") -> list:
        status, why = self.deliver(receiver, name, delivery)
        return receiver.drain() if (status, why) == (202, "queued") else [f"{status} {why}"]

    def test_a_push_to_an_open_pull_requests_branch_registers_the_inbox_once_per_head(self):
        receiver = self.receiver()
        self.assertEqual(self.push(receiver), [f"registered: CI of feat/x@{C[:12]}"])
        self.assertEqual(self.push(receiver, delivery="d-2"), [])
        [line] = self.waiters()
        self.assertEqual((line["session"], line["branch"], line["sha"]), (str(self.inbox), "feat/x", C))

    def test_a_push_registers_the_lane_holding_the_branch_when_its_file_exists_else_the_project_inbox(self):
        for what, saved in (("a lane file", True), ("a lane whose file is gone", False)):
            with self.subTest(what):
                self.setUp()
                lane = self.tmp / "havne4.json"
                want = lane if saved else self.inbox
                if saved:
                    pr_notify.write_inbox(lane, {pr_notify.SOCKET_VAR: "pipe-lane", pr_notify.TOKEN_VAR: "tok"}, T0)
                with mock.patch.object(lane_route, "inbox_of", return_value={"feat/x": lane}.get):
                    self.push(self.receiver())
                self.assertEqual([w["session"] for w in self.waiters()], [str(want)])

    def test_a_push_nothing_waits_on_registers_nothing(self):
        cases = [
            ("a branch with no open pull request", [], "push_branch", [""]),
            ("an open pull request on another branch", [open_pull("feat/y")], "push_branch", [""]),
            ("an open pull request already at another head", [open_pull(head=A)], "push_branch", [""]),
            ("a push to main", [open_pull("main")], "push_main", ["200 ignored"]),
            ("a deleted branch", [open_pull()], "push_branch_deleted", ["200 ignored"]),
            ("a tag", [open_pull()], "push_tag", ["200 ignored"]),
        ]
        for what, pulls, name, want in cases:
            with self.subTest(what):
                self.gh.open_pulls = pulls
                got = self.push(self.receiver(), name, delivery=what)
                self.assertEqual(got, [x for x in want if x])
                self.assertEqual(self.waiters(), [])

    def test_a_project_with_no_inbox_says_so(self):
        self.projects.write_text(json.dumps({"projects": {"demo": {"root": ".", "github": "o/demo"}}}), encoding="utf-8")
        self.assertEqual(self.push(self.receiver()),
                         ["error: webhook register feat/x: project 'demo' has no notify.inbox_file"])

    def test_the_lane_session_and_the_push_register_one_waiter_per_head_in_either_order(self):
        lane = self.tmp / "lane.inbox.json"
        pr_notify.write_inbox(lane, {pr_notify.SOCKET_VAR: "pipe-lane", pr_notify.TOKEN_VAR: "tok"}, T0)
        own = pr_ci.waiter(str(lane), "feat/x", C, None, datetime.now(timezone.utc))
        receiver = self.receiver()
        pr_ci.register(self.board, "demo", own)
        self.assertEqual(self.push(receiver), [])
        self.assertEqual([w["session"] for w in self.waiters()], [str(lane)])
        pr_ci.waiters_path(self.board, "demo").write_text("", encoding="utf-8")
        self.assertEqual(self.push(receiver, delivery="d-2"), [f"registered: CI of feat/x@{C[:12]}"])
        pr_ci.register(self.board, "demo", own)
        kept, lines = pr_ci.latest(self.waiters(), self.inbox)
        self.assertEqual(([w["session"] for w in kept], lines), ([str(lane)], []))


if __name__ == "__main__":
    unittest.main()
