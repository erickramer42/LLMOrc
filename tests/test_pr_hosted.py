"""Tests of the hosted check of a pull request read's blockers (ADR-0091): supported, refuted, unclear, a failed call and the setting off, through pr-watch; no model."""

import clean_env  # noqa: F401  # isort: skip
import itertools
import json
import sys
import unittest
from pathlib import Path
from unittest import mock

TESTS = Path(__file__).resolve().parent
for p in (TESTS.parent, TESTS):
    if str(p) not in sys.path:
        sys.path.insert(0, str(p))

from llmorch import config, decisions, hosted_check  # noqa: E402
from tasks import pr_armed_approval, pr_hand_check, pr_hosted, pr_review, pr_rules, pr_watch  # noqa: E402
from tasks.board import DONE  # noqa: E402
from tasks.pr_review import REQUEST_CHANGES  # noqa: E402
from tasks.projects import load_project  # noqa: E402
from test_hosted_check import CLI_ERROR, GARBLED, REASON, TIMEOUT, Runner, cli  # noqa: E402
from test_pr_review import NEW_LINE, PullTestCase, blocker  # noqa: E402
from test_tasks import _git  # noqa: E402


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

    def test_an_unclear_blocker_stays_a_blocker(self):
        self.blocked_read()
        self.assertEqual(self.watch(cli("unclear", quote=NEW_LINE)),
                         f"#5 posted: {REQUEST_CHANGES} at {self.head[:12]}")
        body = self.fake.posted[-1]["body"]
        self.assertIn("Blockers:\n", body)
        self.assertIn(f"holds: the hosted check answered unclear, and only a sound refuted answer demotes "
                      f"a blocker: {REASON}", body)
        self.assertEqual([s["severity"] for s in self.record()["standing"]], ["blocker"])

    def test_a_sound_refuted_blocker_is_demoted_to_a_concern(self):
        self.blocked_read()
        self.assertEqual(self.watch(cli("refuted", quote=NEW_LINE)),
                         f"#5 posted: {pr_review.APPROVE} at {self.head[:12]}")
        body = self.fake.posted[-1]["body"]
        self.assertNotIn("Blockers:\n", body)
        self.assertIn(f"kept as a concern: the hosted check refuted it: {REASON}", body)
        self.assertEqual(self.record()["standing"], [])
        self.assertEqual([f["why"] for f in self.record()["review"]["followups"]], [pr_rules.NO_HOLD])
        item = self.record()["hosted"]["items"][0]
        self.assertEqual((item["version"], item["verdict"], item["demoted"]),
                         (hosted_check.HOSTED_CHECK_VERSION, "refuted", True))
        self.assertFalse(pr_hosted.needs_review(self.record()))

    def test_only_a_current_refuted_row_demotes(self):
        b = blocker()
        view = {"state": DONE, "result": {"blockers": [b], "concerns": []}}
        now = hosted_check.HOSTED_CHECK_VERSION
        for name, row, demoted in (
                *[(v, {"version": v, "verdict": "refuted", "demoted": True}, False)
                  for v in hosted_check.OLDER_VERSIONS],
                ("current refuted", {"version": now, "verdict": "refuted", "demoted": True}, True),
                ("current refuted with the decisions suffix",
                 {"version": now + hosted_check.DECISIONS_SUFFIX, "verdict": "refuted", "demoted": True},
                 True),
                ("current refuted, not marked demoted", {"version": now, "verdict": "refuted", "demoted": False},
                 False),
                ("current unclear marked demoted", {"version": now, "verdict": "unclear", "demoted": True}, False),
                ("current supported", {"version": now, "verdict": "supported", "demoted": False}, False),
                ("current unverified", {"version": now, "verdict": "unverified", "demoted": False}, False),
                ("a standing row", {"version": now, "verdict": "refuted", "demoted": True, "standing": True},
                 False)):
            with self.subTest(name):
                row = {"finding": b["finding"], "reason": REASON, **row}
                out, rows = pr_hosted.apply({"hosted": {"items": [row]}}, view, {})
                if demoted:
                    self.assertEqual(out["result"], {"blockers": [], "concerns": [{**b, "severity": "concern"}]})
                    self.assertEqual(rows["hosted"][0]["demoted"], True)
                else:
                    self.assertEqual(out, view)
                self.assertEqual(len(rows["hosted"]), 0 if row.get("standing") else 1)
                self.assertEqual(pr_hosted.stale(row), not demoted and row["version"] in hosted_check.OLDER_VERSIONS)

    def old_demotion(self, **row):
        path = pr_review.record_path(self.board, "owner/demo", 5, self.head)
        record = self.record()
        record["review"]["event"] = pr_review.APPROVE
        record["standing"] = [{**s, "severity": "concern"} for s in record["standing"]]
        record["hosted"]["items"] = [{**i, "version": "hc2", "verdict": "refuted", "demoted": True, **row}
                                     for i in record["hosted"]["items"]]
        pr_review._save(path, record)
        return record

    def test_a_review_posted_on_a_pre_hc5_demotion_is_read_as_a_blocker_and_reviewed_again(self):
        self.blocked_read()
        self.watch(cli("supported", quote=NEW_LINE))
        raw = self.old_demotion()
        self.assertEqual([s["severity"] for s in pr_hosted.restored(raw)["standing"]], ["blocker"])
        self.assertEqual([s["severity"] for _, r in pr_rules.pr_records(self.board, "owner/demo", 5)
                          for s in r["standing"]], ["blocker"])
        proj = pr_review.github_project(self.board, "demo")
        self.assertIn("reviewed again", pr_armed_approval._blocked(self.board, proj, raw))
        self.assertEqual(self.watch(cli("supported", quote=NEW_LINE)),
                         f"#5 posted: {REQUEST_CHANGES} at {self.head[:12]}")
        record = self.record()
        self.assertEqual((record["review"]["hosted_restored"], [s["severity"] for s in record["standing"]],
                          record["hosted"]["items"][0]["was_demoted"]),
                         (hosted_check.HOSTED_CHECK_VERSION, ["blocker"], "hc2"))
        self.assertEqual(self.watch(cli("supported", quote=NEW_LINE)),
                         f"#5 reviewed: {REQUEST_CHANGES} at {self.head[:12]}")
        self.assertEqual([p["event"] for p in self.fake.posted], [REQUEST_CHANGES] * 2)

    def test_an_approval_on_a_pre_hc5_demotion_carries_to_no_later_head(self):
        self.blocked_read()
        self.watch(cli("supported", quote=NEW_LINE))
        approved = self.old_demotion()
        self.assertTrue(pr_hosted.unsettled(approved))
        self.assertEqual(pr_rules.plan(None, [approved], "f" * 40, lambda r: DONE)["read"], "full")
        self.move_main("merge")
        self.assertRegex(self.watch(cli("supported", quote=NEW_LINE)), r"^#5 submitted: read \S+ at ")
        self.assertEqual((self.record()["read"], [p["event"] for p in self.fake.posted]),
                         ("full", [REQUEST_CHANGES]))

    def move_main(self, how):
        root, h1 = self.tmp / "proj", self.head
        _git(root, "checkout", "-q", "-B", "main2", self.main_tip)
        (root / "OTHER.md").write_text("main moves again\n", encoding="utf-8")
        _git(root, "add", "OTHER.md")
        _git(root, "commit", "-qm", "main moves again")
        self.fake.pull["base"]["sha"] = main2 = _git(root, "rev-parse", "HEAD")
        _git(root, "checkout", "-q", "-B", "fix", h1)
        _git(root, *(("merge", "-q", "--no-edit") if how == "merge" else ("rebase", "-q")), main2)
        self.fake.pull["head"]["sha"] = self.head = _git(root, "rev-parse", "HEAD")
        message = "merge main" if how == "merge" else "Count ticks"
        self.fake.commits = ([*self.fake.commits] if how == "merge" else []) + [
            {"sha": self.head, "commit": {"message": message}}]

    def test_a_rebase_keeps_a_settled_review_with_its_rows_and_reads_an_unsettled_one_again(self):
        self.blocked_read()
        self.watch(cli("supported", quote=NEW_LINE))
        rows = self.record()["hosted"]
        self.move_main("rebase")
        self.assertRegex(self.watch(cli("supported", quote=NEW_LINE)), rf"^#5 {REQUEST_CHANGES} kept, no new read")
        self.assertEqual(self.record()["hosted"], rows)
        self.setUp()
        self.blocked_read()
        self.watch(cli("supported", quote=NEW_LINE))
        self.old_demotion()
        record = self.record()
        record["review"]["event"] = pr_review.COMMENT
        pr_review._save(pr_review.record_path(self.board, "owner/demo", 5, self.head), record)
        for listed in self.fake.threads["pulls/5/reviews"]:
            listed["state"] = "COMMENTED"
        self.move_main("rebase")
        self.assertRegex(self.watch(cli("supported", quote=NEW_LINE)), r"^#5 submitted: read \S+ at ")
        self.assertEqual(self.record()["read"], "full")

    def test_a_blocker_a_person_refuted_after_the_hosted_row_stays_refuted(self):
        self.configure(hand_check_blockers=True)
        self.blocked_read()
        self.watch(cli("supported", quote=NEW_LINE))
        record = self.record()
        record["review"] = {"event": pr_review.APPROVE, "id": 1, "posted_utc": "2026-12-01T00:00:00Z", "body": "old"}
        record["standing"] = [{"finding": 0, "severity": "concern", "file": "core/a.cpp", "quote": NEW_LINE,
                               "claim": blocker()["claim"]}]
        record["hosted"]["items"] = [{**i, "version": "hc2", "verdict": "refuted", "demoted": True}
                                     for i in record["hosted"]["items"]]
        pr_review._save(pr_review.record_path(self.board, "owner/demo", 5, self.head), record)
        self.watch(cli("unclear", quote=NEW_LINE))
        pr_hand_check.check_blocker(self.board, load_project("demo", self.projects), 5, self.head, 0,
                                    pr_hand_check.REFUTED, "count is bounded by the guard", NEW_LINE)
        self.assertEqual(self.watch(cli("unclear", quote=NEW_LINE)),
                         f"#5 posted: {pr_review.APPROVE} at {self.head[:12]}")
        record = self.record()
        self.assertEqual(pr_hosted.restored(record)["standing"], [])
        self.assertFalse(pr_hosted.unsettled(record))
        proj = pr_review.github_project(self.board, "demo")
        self.assertEqual(pr_armed_approval._blocked(self.board, proj, record), "")

    def test_a_review_replacing_a_restored_one_is_marked_so_it_posts_once(self):
        stamps = (f"2026-12-24T12:{n // 60:02d}:{n % 60:02d}Z" for n in itertools.count())
        with mock.patch.object(pr_review, "_now", side_effect=stamps):
            self.blocked_read()
            self.watch(cli("supported", quote=NEW_LINE))
            self.old_demotion()
            self.watch(cli("supported", quote=NEW_LINE))
            out = pr_review.review(self.board, "demo", 5, self.gh, refuted={0: "the cap is the spec"})
            self.assertEqual((out["review"]["event"], out["review"].get("hosted_restored")),
                             (pr_review.APPROVE, hosted_check.HOSTED_CHECK_VERSION))
            self.assertRegex(self.watch(cli("supported", quote=NEW_LINE)),
                             rf"^#5 reviewed: {pr_review.APPROVE} at {self.head[:12]} \(dismissed \d+\)$")
        self.assertEqual([p["event"] for p in self.fake.posted], [REQUEST_CHANGES] * 2 + [pr_review.APPROVE])
        self.assertEqual(pr_hosted.decided(self.record()), {0})

    def test_only_a_persons_refutation_of_that_finding_keeps_an_old_demotion_undone(self):
        text = {n: pr_hosted.text_of(dict(blocker(), claim=f"claim {n}")) for n in range(6)}
        record = {"review": {"event": pr_review.APPROVE, "hand_checks": [
                      {"finding": 0, "verdict": "refuted", "source": "hand"},
                      {"finding": 1, "verdict": "refuted", "source": "settled"},
                      {"finding": 2, "verdict": "refuted"}, {"finding": 5, "verdict": "confirmed", "source": "hand"}],
                  "refuted": [{"finding": 3, "source": "hand"}, {"finding": 4, "by": "task_x", "source": "hand"}]},
                  "hosted": {"items": [{"finding": n, "blocker": text[n], "demoted": True} for n in range(6)]},
                  "standing": [dict(blocker(), claim=f"claim {n}", severity="concern") for n in range(6)]}
        self.assertEqual(pr_hosted.decided(record), {0, 3})
        self.assertEqual([s["severity"] for s in pr_hosted.restored(record)["standing"]],
                         ["concern", "blocker", "blocker", "concern", "blocker", "blocker"])

    def test_hosted_rows_that_cannot_say_where_a_concern_came_from_get_the_head_reviewed_again(self):
        for name, record in (("no demoted flag", {"hosted": {"items": [{"finding": 0, "version": "hc2"}]}}),
                             ("no items", {"hosted": {"items": None}}),
                             ("a demotion with no blocker text", {"hosted": {"items": [{"demoted": True}]}})):
            with self.subTest(name):
                self.assertTrue(pr_hosted.needs_review({**record, "review": {"event": pr_review.APPROVE}}))
        self.assertFalse(pr_hosted.needs_review({"review": {"event": pr_review.APPROVE}}))
        self.blocked_read()
        self.watch(cli("supported", quote=NEW_LINE))
        self.old_demotion(demoted=None)
        self.assertEqual(self.watch(cli("supported", quote=NEW_LINE)),
                         f"#5 posted: {REQUEST_CHANGES} at {self.head[:12]}")
        self.assertRegex(self.watch(), rf"^#5 reviewed: {REQUEST_CHANGES} at {self.head[:12]}")

    def test_a_failed_check_holds_the_review_until_its_tries_are_spent_then_keeps_the_blocker(self):
        for name, answers in (("a timeout", [TIMEOUT, TIMEOUT]), ("garbled", [GARBLED, GARBLED])):
            with self.subTest(name):
                self.setUp()
                self.blocked_read()
                for _ in range(config.HOSTED_CHECK_RETRIES):
                    self.assertEqual(self.watch(*answers),
                                     f"#5 waiting: hosted check of 1 blockers at {self.head[:12]}")
                    self.assertEqual(self.fake.posted, [])
                self.assertEqual(self.watch(*answers),
                                 f"#5 posted: {REQUEST_CHANGES} at {self.head[:12]}")
                self.assertIn("holds: the hosted check gave no verdict (failed", self.fake.posted[-1]["body"])
                hosted = self.record()["hosted"]
                self.assertEqual(hosted["summary"]["failed"], 1)
                self.assertEqual(hosted["items"][0]["attempts"], 1 + config.HOSTED_CHECK_RETRIES)

    def test_a_retried_check_that_answers_decides_the_review(self):
        self.blocked_read()
        self.assertEqual(self.watch(TIMEOUT, TIMEOUT),
                         f"#5 waiting: hosted check of 1 blockers at {self.head[:12]}")
        self.assertEqual(self.watch(cli("refuted", quote=NEW_LINE)),
                         f"#5 posted: {pr_review.APPROVE} at {self.head[:12]}")
        item = self.record()["hosted"]["items"][0]
        self.assertEqual((item["verdict"], item["demoted"], item["attempts"], item["calls"]), ("refuted", True, 2, 3))

    def test_a_capped_check_keeps_the_blocker(self):
        self.blocked_read()
        with mock.patch.object(config, "HOSTED_CHECK_CAP_USD", 0.0):
            line = self.watch()
        self.assertEqual(line, f"#5 posted: {REQUEST_CHANGES} at {self.head[:12]}")
        self.assertEqual(self.run_mock.call_count, 0)
        self.assertEqual(self.record()["hosted"]["summary"]["skipped"], 1)

    def test_the_review_does_not_post_while_the_step_leaves_a_blocker_waiting(self):
        self.blocked_read()
        with mock.patch.object(pr_hosted, "step", return_value=[blocker()]):
            self.assertEqual(self.watch(), f"#5 waiting: hosted check of 1 blockers at {self.head[:12]}")
        self.assertEqual((self.fake.posted, self.run_mock.call_count), ([], 0))
        self.assertEqual(self.watch(cli("supported", quote=NEW_LINE)),
                         f"#5 posted: {REQUEST_CHANGES} at {self.head[:12]}")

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

    def test_the_projects_decisions_ride_in_each_check_and_are_named_in_the_entry(self):
        section = decisions.SECTION.format(fence="f", body="[a] b", note="")
        runner, record = Runner(cli("refuted", quote=NEW_LINE)), {}
        pr_hosted.step(record, [blocker()], lambda b: ("+" + NEW_LINE, ""), lambda: None, runner,
                       decided=decisions.Decisions(section, {"shown": 1}))
        self.assertTrue(runner.calls[0][0].endswith(section))
        self.assertEqual(record["hosted"]["decisions"], {"shown": 1})
        self.assertEqual(record["hosted"]["items"][0]["version"],
                         hosted_check.HOSTED_CHECK_VERSION + decisions.SUFFIX)


class Clock:
    def __init__(self):
        self.now = 0.0

    def __call__(self):
        return self.now


class TickRunner(Runner):
    """A Runner whose each call takes secs on the clock."""

    def __init__(self, clock, secs, *replies):
        super().__init__(*replies)
        self.clock, self.secs = clock, secs

    def __call__(self, system, user):
        self.clock.now += self.secs
        return super().__call__(system, user)


def source(b):
    if b["claim"] == "unreadable":
        raise OSError("gone")
    return "+" + NEW_LINE, ""


def run_step(record, blockers, replies, clock=None, secs=0.0, budget=1000.0, src=source):
    clock = clock or Clock()
    runner = TickRunner(clock, secs, *replies)
    left = pr_hosted.step(record, blockers, src, lambda: None, runner, clock, budget)
    return runner, left


FAIL = [TIMEOUT, TIMEOUT]
OK = [cli("supported", quote=NEW_LINE)]
REFUTE = [cli("refuted", quote=NEW_LINE)]
UNSOUND = cli("supported", quote="not in the diff at all")


class RetryTests(unittest.TestCase):

    def test_each_step_retries_a_failed_or_skipped_row_until_a_verdict_or_the_tries_end(self):
        bad = blocker(claim="unreadable")
        cases = [
            ("failed then supported", blocker(), [FAIL, OK], 2, "supported", 2, []),
            ("failed twice then refuted", blocker(), [FAIL, FAIL, REFUTE], 3, "refuted", 3, []),
            ("failed on every try", blocker(), [FAIL, FAIL, FAIL, []], 4, "failed", 3, []),
            ("a cli error then supported", blocker(), [[CLI_ERROR, CLI_ERROR], OK], 2, "supported", 2, []),
            ("material unreadable on every try", bad, [[], [], [], []], 4, "skipped", 3, []),
            ("supported is not retried", blocker(), [OK, []], 2, "supported", 1, []),
            ("refuted is not retried", blocker(), [REFUTE, []], 2, "refuted", 1, []),
            ("unverified is not retried", blocker(), [[UNSOUND, UNSOUND], []], 2, "unverified", 1, []),
        ]
        for name, b, replies, steps, verdict, attempts, waiting in cases:
            with self.subTest(name):
                record, calls = {}, 0
                for r in replies[:steps]:
                    runner, left = run_step(record, [b], r)
                    calls += len(runner.calls)
                item = record["hosted"]["items"][0]
                self.assertEqual((item["verdict"], item["attempts"]), (verdict, attempts))
                self.assertEqual(left, waiting)
                self.assertEqual(len(record["hosted"]["items"]), 1)

    def test_a_stored_row_of_an_older_version_decides_nothing_and_is_checked_again(self):
        b = blocker()
        for version in ("hc1", "hc2", "hc2" + decisions.SUFFIX, "hc3"):
            with self.subTest(version):
                old = {"finding": b["finding"], "version": version, "blocker": pr_hosted.text_of(b),
                       "verdict": "refuted", "demoted": True, "quote": "not in the diff",
                       "reason": "it might be fine", "calls": 1, "cost_usd": 0.04, "secs": 1.0, "attempts": 1}
                record = {"hosted": {"version": version, "items": [dict(old)], "spent_usd": 0.04}}
                view = {"state": DONE, "result": {"blockers": [b], "concerns": []}}
                got, rows = pr_hosted.apply(record, view, {})
                self.assertEqual((len(got["result"]["blockers"]), len(got["result"]["concerns"])), (1, 0))
                self.assertEqual(rows["hosted"][0]["verdict"], "stale")
                self.assertIn(version, pr_hosted.line(rows["hosted"][0]))
                self.assertEqual(pr_hosted.waiting(record["hosted"], [b]), [b])
                runner, left = run_step(record, [b], OK)
                item = record["hosted"]["items"][0]
                self.assertEqual((len(runner.calls), item["version"], item["verdict"], item["attempts"], left),
                                 (1, hosted_check.HOSTED_CHECK_VERSION, "supported", 1, []))
                self.assertEqual(record["hosted"]["version"], hosted_check.HOSTED_CHECK_VERSION)
                got, _ = pr_hosted.apply(record, view, {})
                self.assertEqual(len(got["result"]["blockers"]), 1)

    def test_a_row_still_waiting_is_returned_and_one_with_no_tries_left_is_not(self):
        record = {}
        _, left = run_step(record, [blocker()], FAIL)
        self.assertEqual(left, [blocker()])
        run_step(record, [blocker()], FAIL)
        _, left = run_step(record, [blocker()], FAIL)
        self.assertEqual(left, [])
        runner, left = run_step(record, [blocker()], [])
        self.assertEqual((runner.calls, left), ([], []))

    def test_the_retries_setting_bounds_the_tries(self):
        for retries, attempts in ((0, 1), (1, 2), (4, 5)):
            with self.subTest(retries), mock.patch.object(config, "HOSTED_CHECK_RETRIES", retries):
                record = {}
                for _ in range(8):
                    run_step(record, [blocker()], FAIL)
                self.assertEqual(record["hosted"]["items"][0]["attempts"], attempts)

    def test_a_retry_adds_to_the_row_cost_and_calls_and_the_summary_counts_the_row_once(self):
        record = {}
        err = {**CLI_ERROR, "total_cost_usd": 0.07}
        run_step(record, [blocker()], [err, err])
        run_step(record, [blocker()], [cli("refuted", quote=NEW_LINE, cost=0.05)])
        item = record["hosted"]["items"][0]
        self.assertEqual((item["calls"], item["cost_usd"]), (3, 0.19))
        summary = record["hosted"]["summary"]
        self.assertEqual((summary["refuted"], summary["failed"], summary["cost_usd"]), (1, 0, 0.19))
        self.assertEqual(record["hosted"]["spent_usd"], 0.19)

    def test_new_blockers_are_checked_before_retries(self):
        record = {}
        run_step(record, [blocker(finding=0)], FAIL)
        runner, left = run_step(record, [blocker(finding=0), blocker(finding=1)], [OK[0], OK[0]],
                                budget=0.5, secs=1.0)
        self.assertEqual([i["finding"] for i in record["hosted"]["items"]], [0, 1])
        self.assertEqual((len(runner.calls), [b["finding"] for b in left]), (1, [0]))

    def test_a_capped_row_waits_for_the_spend_to_allow_and_costs_no_try(self):
        record = {}
        with mock.patch.object(config, "HOSTED_CHECK_CAP_USD", 0.0):
            runner, left = run_step(record, [blocker()], [])
            self.assertEqual((runner.calls, left), ([], []))
            runner, left = run_step(record, [blocker()], [])
        item = record["hosted"]["items"][0]
        self.assertEqual((item["verdict"], item["attempts"], runner.calls, left), ("skipped", 0, [], []))
        with mock.patch.object(config, "HOSTED_CHECK_CAP_USD", 1.0):
            runner, left = run_step(record, [blocker()], OK)
        item = record["hosted"]["items"][0]
        self.assertEqual((item["verdict"], item["attempts"], len(runner.calls), left),
                         ("supported", 1, 1, []))

    def test_a_cap_reached_by_spend_is_not_retried_whatever_the_tries_left(self):
        record = {}
        with mock.patch.object(config, "HOSTED_CHECK_CAP_USD", 0.05):
            run_step(record, [blocker(finding=0)], [cli("supported", quote=NEW_LINE, cost=0.06)])
            run_step(record, [blocker(finding=0), blocker(finding=1)], [])
            runner, left = run_step(record, [blocker(finding=0), blocker(finding=1)], [])
        self.assertEqual((runner.calls, left), ([], []))
        self.assertEqual([i["verdict"] for i in record["hosted"]["items"]], ["supported", "skipped"])


class BudgetTests(unittest.TestCase):

    def blockers(self, n):
        return [blocker(finding=i, claim=f"claim {i}") for i in range(n)]

    def test_a_step_starts_no_blocker_once_its_budget_is_spent(self):
        for n, secs, budget, checked in ((3, 400, 600, 2), (3, 400, 400, 1), (3, 400, 1200, 3),
                                         (3, 1, 1000, 3), (3, 400, 1, 1)):
            with self.subTest(n=n, secs=secs, budget=budget):
                record = {}
                runner, left = run_step(record, self.blockers(n), [OK[0]] * n, secs=secs, budget=budget)
                self.assertEqual(len(runner.calls), checked)
                self.assertEqual([b["finding"] for b in left], list(range(checked, n)))
                self.assertEqual(len(record["hosted"]["items"]), checked)

    def test_blockers_past_the_budget_are_checked_by_later_steps_and_none_is_dropped(self):
        record, clock = {}, Clock()
        waits = []
        for _ in range(4):
            _, left = run_step(record, self.blockers(5), [OK[0]] * 5, clock, 400, 600)
            waits.append(len(left))
        self.assertEqual(waits, [3, 1, 0, 0])
        self.assertEqual(sorted(i["finding"] for i in record["hosted"]["items"]), [0, 1, 2, 3, 4])

    def test_the_budget_is_counted_from_each_steps_start_not_the_clock_s_zero(self):
        clock = Clock()
        clock.now = 10_000.0
        runner, left = run_step({}, self.blockers(2), [OK[0]] * 2, clock, 0.0, 600)
        self.assertEqual((len(runner.calls), left), (2, []))

    def test_the_setting_is_the_default_budget(self):
        clock = Clock()
        runner = TickRunner(clock, 400.0, OK[0], OK[0])
        with mock.patch.object(config, "HOSTED_CHECK_STEP_BUDGET_S", 100.0):
            left = pr_hosted.step({}, self.blockers(2), source, lambda: None, runner, clock)
        self.assertEqual((len(runner.calls), len(left)), (1, 1))
