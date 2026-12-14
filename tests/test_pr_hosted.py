"""Tests of the hosted check of a pull request read's blockers (ADR-0091): supported, refuted, unclear, a failed call and the setting off, through pr-watch; no model."""

import json
import sys
from pathlib import Path
from unittest import mock

TESTS = Path(__file__).resolve().parent
for p in (TESTS.parent, TESTS):
    if str(p) not in sys.path:
        sys.path.insert(0, str(p))

import config  # noqa: E402
import hosted_check  # noqa: E402
from tasks import pr_hosted, pr_review, pr_watch  # noqa: E402
from tasks.pr_review import APPROVE, REQUEST_CHANGES  # noqa: E402
from test_hosted_check import GARBLED, REASON, TIMEOUT, Runner, cli  # noqa: E402
from test_pr_review import NEW_LINE, PullTestCase, blocker  # noqa: E402


class HostedCheckTests(PullTestCase):

    def watch(self, *answers, on=True):
        with mock.patch.object(config, "HOSTED_CHECK", on), \
                mock.patch.object(hosted_check, "run_cli", side_effect=Runner(*answers)) as run:
            line = pr_watch.watch_once(self.board, "demo", self.gh)[0]
        self.run_mock = run
        return line

    def record(self):
        path = pr_review.record_path(self.board, "owner/demo", 5, self.head)
        return json.loads(path.read_text(encoding="utf-8"))

    def blocked_read(self):
        rec = pr_review.submit(self.board, "demo", 5, self.gh)
        self.answer(rec["task_id"], [blocker()])

    def test_a_supported_blocker_holds_and_the_review_requests_changes(self):
        self.blocked_read()
        self.assertEqual(self.watch(cli("supported", quote=NEW_LINE, cost=0.05)),
                         f"#5 posted: {REQUEST_CHANGES} at {self.head[:12]}")
        body = self.fake.posted[-1]["body"]
        self.assertIn(f"holds: the hosted check supported it: {REASON}", body)
        item = self.record()["hosted"]["items"][0]
        self.assertEqual((item["finding"], item["verdict"], item["cost_usd"]), (0, "supported", 0.05))
        self.assertEqual(self.record()["hosted"]["summary"]["supported"], 1)

    def test_a_refuted_or_unclear_blocker_becomes_a_concern_and_is_never_dropped(self):
        for name in ("refuted", "unclear"):
            with self.subTest(name):
                self.setUp()
                self.blocked_read()
                self.assertEqual(self.watch(cli(name, quote=NEW_LINE)),
                                 f"#5 posted: {APPROVE} at {self.head[:12]}")
                body = self.fake.posted[-1]["body"]
                self.assertNotIn("Blockers:\n", body)
                self.assertIn("Concerns:\n\n- `core/a.cpp:", body)
                self.assertIn(f"kept as a concern: the hosted check answered {name}: {REASON}", body)
                self.assertEqual([s["severity"] for s in self.record()["standing"]], ["concern"])

    def test_a_failed_check_keeps_the_blocker_and_is_counted(self):
        for name, answers in (("a timeout", [TIMEOUT, TIMEOUT]), ("garbled", [GARBLED, GARBLED])):
            with self.subTest(name):
                self.setUp()
                self.blocked_read()
                self.assertEqual(self.watch(*answers),
                                 f"#5 posted: {REQUEST_CHANGES} at {self.head[:12]}")
                self.assertIn("holds: the hosted check gave no verdict (failed", self.fake.posted[-1]["body"])
                self.assertEqual(self.record()["hosted"]["summary"]["failed"], 1)

    def test_a_capped_check_keeps_the_blocker(self):
        self.blocked_read()
        with mock.patch.object(config, "HOSTED_CHECK_CAP_USD", 0.0):
            line = self.watch()
        self.assertEqual(line, f"#5 posted: {REQUEST_CHANGES} at {self.head[:12]}")
        self.assertEqual(self.run_mock.call_count, 0)
        self.assertEqual(self.record()["hosted"]["summary"]["skipped"], 1)

    def test_with_the_setting_off_no_call_is_made_and_the_record_has_no_check(self):
        self.blocked_read()
        self.assertEqual(self.watch(on=False), f"#5 posted: {REQUEST_CHANGES} at {self.head[:12]}")
        self.assertEqual(self.run_mock.call_count, 0)
        self.assertNotIn("hosted", self.record())
        self.assertNotIn("hosted check", self.fake.posted[-1]["body"])

    def test_a_blocker_with_a_row_is_not_checked_again(self):
        runner = Runner(cli("refuted", quote=NEW_LINE))
        record, saved = {}, []
        for _ in range(2):
            pr_hosted.step(record, [blocker()], lambda b: ("+" + NEW_LINE, ""),
                           lambda: saved.append(1), runner)
        self.assertEqual((len(runner.calls), len(record["hosted"]["items"]), len(saved)), (1, 1, 1))
