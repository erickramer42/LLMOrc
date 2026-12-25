"""A hand check posted on a job pull request starts the next fix round with no person's command, once per review, and the one round past fix_rounds after red rounds."""

import clean_env  # noqa: F401  # isort: skip
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from agent_tools import review  # noqa: E402
from tasks import dispatch, dispatch_hc, dispatch_m68, dispatch_state  # noqa: E402
from tests.dispatch_fakes import FakeHub, make_config, raw_pull  # noqa: E402

HEAD = "a" * 40
REVIEW = {"id": 31, "state": "COMMENTED", "body": "Bound the footer to the tile width.", "at": "2026-12-24T12:00:00Z", "comments": []}
EARLIER = ("2026-12-24T05:00:00-06:00", "2026-12-24T05:30:00-06:00")


def record(kind: str, rnd: int, **kw) -> dict:
    rec = dispatch_state.new_record("x", kind, "do x", "sonnet", "high", False, None, rnd)
    rec.update({"pr": 7, "head": HEAD, "lane": "dispatch1", "state": "ready", "started": EARLIER[0], "ended": EARLIER[1],
                "client_started": True, **kw})
    return rec


class HandCheckRoute(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.cfg = make_config(Path(self.tmp.name), owner="owner1")
        self.said = []
        self.popen = mock.Mock(return_value=SimpleNamespace(pid=4242))
        for target, value in (("tasks.stop_writes.reason", None), ("tasks.dispatch_end.held_items", [])):
            patcher = mock.patch(target, return_value=value)
            patcher.start()
            self.addCleanup(patcher.stop)
        patcher = mock.patch.object(review, "posted", return_value=[])
        patcher.start()
        self.addCleanup(patcher.stop)

    def keep(self, *records):
        for rec in records:
            dispatch_state.write(self.cfg.state_dir, rec)

    def event(self, reviews, labels=()):
        hub = FakeHub(raw_pull(labels=labels))
        hub.person[7] = reviews
        dispatch.handle_pull(self.cfg, 7, self.said.append, hub, lambda key, text: text, self.popen)

    def fixes(self):
        return sorted((r for r in dispatch_state.read_all(self.cfg.state_dir) if r["kind"] == "fix"), key=lambda r: r["round"])

    def test_a_posted_review_starts_the_next_round_marked_as_the_hand_checks_and_only_once(self):
        self.keep(record("task", 0))
        self.event([REVIEW])
        new = self.fixes()[-1]
        self.assertEqual((new["started_by"], new["hand_reviews"], new.get("fix_asked"), "owner_note" in new),
                         ("hand-check", ["31"], None, False), new)
        self.assertTrue(new["due"].startswith(dispatch_hc.PERSON))
        self.assertIn("on a posted hand check", self.said[-1])
        new.update(state="ready", ended=EARLIER[1])
        self.keep(new)
        self.event([REVIEW])
        self.assertEqual(len(self.fixes()), 1)
        self.assertEqual(self.fixes()[-1]["state"], "held")
        self.assertIn("each review at the head already started a round", self.said[-1])
        self.assertEqual(self.popen.call_count, 1)

    def test_a_review_that_cannot_be_the_hand_checks_starts_no_round(self):
        cases = [
            ("a safety pull request", [REVIEW], ("safety",), "the owner's"),
            ("a review with no submit time", [{**REVIEW, "at": None}], (), "could not be read"),
            ("a review submitted while a round ran", [{**REVIEW, "at": "2026-12-24T11:10:00Z"}], (), "is the hand checker's"),
        ]
        for name, reviews, labels, why in cases:
            with self.subTest(name):
                for path in dispatch_state.jobs_dir(self.cfg.state_dir).glob("*.json"):
                    path.unlink()
                self.keep(record("task", 0))
                self.event(reviews, labels)
                self.assertEqual(self.fixes(), [])
                self.assertIn(why, self.said[-1])
                self.assertEqual(dispatch_state.read_all(self.cfg.state_dir)[0]["state"], "held")

    def test_a_job_blocked_at_the_cap_after_red_rounds_takes_one_round_past_it(self):
        for name, first_due, starts in (("both rounds red", "red", True), ("a round on a review", "held", False)):
            with self.subTest(name):
                for path in dispatch_state.jobs_dir(self.cfg.state_dir).glob("*.json"):
                    path.unlink()
                self.keep(record("task", 0), record("fix", 1, due=first_due),
                          record("fix", 2, due="red", state="blocked", stop="fix_rounds", note="red after 2 fix rounds"))
                self.event([REVIEW])
                fixes = self.fixes()
                self.assertEqual(len(fixes), 3 if starts else 2, self.said)
                if starts:
                    self.assertEqual((fixes[-1]["extra_round"], fixes[-1]["started_by"]), (True, "hand-check"))
                    fixes[-1].update(state="blocked", stop="fix_rounds", hand_reviews=["31"])
                    self.keep(fixes[-1])
                    self.event([REVIEW, {**REVIEW, "id": 32}])
                    self.assertEqual(len(self.fixes()), 3, self.said)

    def test_m68_reports_a_hand_check_round_and_never_counts_it(self):
        rounds = [record("task", 0, state="merged"), record("fix", 1, state="merged", started_by="hand-check", extra_round=True)]
        sample = dispatch_m68.Sample(["x"], 1, None)
        self.assertEqual(dispatch_m68.record_steps("x", rounds), [])
        self.assertEqual(dispatch_m68.hand_line({"x": rounds}, sample),
                         "fix rounds a posted hand check started, not counted under M-68: 1: x round 1")


if __name__ == "__main__":
    unittest.main()
