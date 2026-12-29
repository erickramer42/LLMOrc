"""Tests of the hold every arming, merging and ready road reads (ADR-0207): a person's hold read now, and a sweep's pull request until a hand check stands at its head."""

import clean_env  # noqa: F401  # isort: skip
import json
import sys
import tempfile
import unittest
from pathlib import Path

TESTS = Path(__file__).resolve().parent
for p in (TESTS.parent, TESTS):
    if str(p) not in sys.path:
        sys.path.insert(0, str(p))

from tasks import post_text, pr_hand_check, pr_sweep_hold  # noqa: E402

HEAD, OTHER = "a" * 40, "b" * 40
NIGHTLY = "Nightly sweep branch `chore/llmorch-prune-tests-2026-12-29`.\n\n- test(recording): fold the cases"
SCHEDULED = "Scheduled sweep branch `sweep/dead-code`.\n\n- chore: cut"
SWEEP_HELD = f"held: {pr_sweep_hold.SWEEP}"


class HoldTests(unittest.TestCase):

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.records = Path(tmp.name)

    def pull(self, body="", head=HEAD):
        return {"number": 5, "head": head, "body": body}

    def holds(self, text):
        (self.records / post_text.HOLDS).write_text(text, encoding="utf-8")

    def hand_check(self, head=HEAD, **given):
        out = {"repo": "o/demo", "pr": 5, "head": head, "body": "read it", "blockers": [], **given}
        where = pr_hand_check._file(self.records, "o/demo", 5, head)
        where.parent.mkdir(parents=True, exist_ok=True)
        where.write_text(json.dumps(out), encoding="utf-8")

    def why(self, pull):
        return pr_sweep_hold.why(self.records, "o/demo", "demo", pull)

    def test_a_sweeps_pull_request_holds_until_a_hand_check_with_a_body_stands_at_its_head(self):
        cases = [
            ("a nightly sweep's body", NIGHTLY, lambda: None, SWEEP_HELD),
            ("a scheduled sweep's body", SCHEDULED, lambda: None, SWEEP_HELD),
            ("a body that starts below a blank line", "\n" + NIGHTLY, lambda: None, SWEEP_HELD),
            ("a hand check at its head", NIGHTLY, lambda: self.hand_check(), ""),
            ("a hand check at another head", NIGHTLY, lambda: self.hand_check(OTHER), SWEEP_HELD),
            ("a hand check file holding only the blockers pr-watch holds", NIGHTLY,
             lambda: self.hand_check(body=None, held=[{"finding": 1}]), SWEEP_HELD),
            ("a hand check file that cannot be read", NIGHTLY,
             lambda: pr_hand_check._file(self.records, "o/demo", 5, HEAD).write_text("{", encoding="utf-8"), SWEEP_HELD),
            ("a pull request that is no sweep's", "Fix the arm.\n\nNightly sweep branch `x` is named below.", lambda: None, ""),
            ("no body", None, lambda: None, ""),
        ]
        for name, body, setup, said in cases:
            with self.subTest(name):
                pr_hand_check._file(self.records, "o/demo", 5, HEAD).unlink(missing_ok=True)
                setup()
                self.assertEqual(self.why(self.pull(body)), said)

    def test_a_hold_a_person_set_stops_every_pull_request_it_names_and_an_unreadable_file_stops_them_all(self):
        cases = [
            ("a hold on this pull request", '{"demo": {"5": "owner reads it first"}}', "held: owner reads it first"),
            ("a label's hold", '{"demo": {"5": "label hold"}}', "held: label hold"),
            ("a hold on another pull request", '{"demo": {"6": "no"}}', ""),
            ("a hold in another project", '{"other": {"5": "no"}}', ""),
            ("no entry for the project", "{}", ""),
            ("a file that is not JSON", "{", "JSONDecodeError"),
            ("a file that is not an object of projects", "[]", "AttributeError"),
        ]
        unread = "held: pr_holds.json cannot be read ({}), so no pull request is armed or merged"
        cases = [(name, text, unread.format(said) if said.endswith("Error") else said) for name, text, said in cases]
        for name, text, said in cases:
            with self.subTest(name):
                self.holds(text)
                self.assertEqual(self.why(self.pull()), said)

    def test_a_hold_file_is_read_at_each_call_not_once(self):
        self.assertEqual(self.why(self.pull()), "")
        self.holds('{"demo": {"5": "owner reads it first"}}')
        self.assertEqual(self.why(self.pull()), "held: owner reads it first")
        self.holds("{}")
        self.assertEqual(self.why(self.pull()), "")

    def test_a_persons_hold_is_named_before_a_sweeps_and_a_hand_check_lifts_only_the_sweeps(self):
        self.holds('{"demo": {"5": "owner reads it first"}}')
        self.hand_check()
        self.assertEqual(self.why(self.pull(NIGHTLY)), "held: owner reads it first")


if __name__ == "__main__":
    unittest.main()
