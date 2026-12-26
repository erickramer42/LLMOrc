"""Tests of the full read a safety or abi read in part queues (ADR-0013): its scoped diff, its answer merged into the review, one per head, and the reviewer's move turning red."""

import clean_env  # noqa: F401  # isort: skip
import json
import sys
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

TESTS = Path(__file__).resolve().parent
for p in (TESTS.parent, TESTS):
    if str(p) not in sys.path:
        sys.path.insert(0, str(p))

from llmorch.diff_reader import diff_paths  # noqa: E402
from tasks import kinds, pr_actions, pr_dismiss, pr_hand_check, pr_notify, pr_pair, pr_review, pr_rules, pr_watch  # noqa: E402
from tasks.board import TaskError  # noqa: E402
from tasks.pr_rules import SCOPED  # noqa: E402
from tasks.projects import load_project  # noqa: E402
from test_pr_pair import ALPHA, TEXT, item  # noqa: E402
from test_pr_review import NEW_LINE, PullTestCase, blocker  # noqa: E402
from test_pr_watch import TASK  # noqa: E402
from test_tasks import _git  # noqa: E402


class MergeTests(unittest.TestCase):

    def test_the_full_read_adds_its_findings_and_coverage_and_freezes_nothing(self):
        first = {"blockers": [], "concerns": [item(0, NEW_LINE)], "unverified": [], "note": "",
                 "partial": ["core/a.cpp"], "partial_any": ["README.md", "core/a.cpp"],
                 "unread": []}
        full = {"blockers": [], "concerns": [item(0, ALPHA)], "unverified": [], "note": "",
                "partial": [], "unread": []}
        views = {"ta": {"task_id": "ta", "state": "done", "result": first},
                 "tf": {"task_id": "tf", "state": "done", "worker": "lumo", "result": full}}
        got = pr_pair.view(SimpleNamespace(sent_item=lambda t, f: None),
                           SimpleNamespace(show=lambda head, path: TEXT),
                           {"task_id": "ta", "head": "h", "full_read": {"task_id": "tf"}},
                           views.get)
        result = got["result"]
        self.assertEqual([c["finding"] for c in result["concerns"]], [0, SCOPED])
        self.assertEqual((result["partial"], result["partial_any"]),
                         ([], ["README.md", "core/a.cpp"]))
        self.assertEqual((got["full_read"], pr_pair.workers(got)),
                         ({"task_id": "tf", "worker": "lumo"}, [None, "lumo"]))


class FullReadTests(PullTestCase):

    def setUp(self):
        super().setUp()
        self.fake.pull["labels"] = [{"name": "safety"}]
        self.fake.pull["head"]["sha"] = self.head = self.commit_on(self.head, "README.md",
                                                                  "pr line\n")

    def watch(self):
        line, = pr_watch.watch_once(self.board, "demo", self.gh)
        return line

    def in_part(self, note, scope="1 files left unread or in part", unlabeled_read=False):
        """The pull request read with the note's marks, then its full read posted
        before the review (a delta read posts its COMMENT first); the full read's
        task id. With unlabeled_read the label is off while the read is posted
        and on again for its review, so the read is a delta."""
        if unlabeled_read:
            self.fake.pull["labels"] = []
        task_id = self.watch().split()[3]
        self.fake.pull["labels"] = [{"name": "safety"}]
        self.answer(task_id, [], note)
        line = self.watch()
        if unlabeled_read:
            self.assertEqual(line, f"#5 posted: COMMENT at {self.head[:12]}")
            line = self.watch()
        self.assertRegex(line, rf"^#5 submitted: full read {TASK} at {self.head[:12]} of {scope}$")
        self.assertEqual(pr_actions.classify(line[3:])[0], pr_actions.WORKER)
        return line.split()[4]

    def test_a_full_read_of_the_files_read_in_part_reads_their_diff_and_lifts_the_hold(self):
        full = self.in_part("Read core/a.cpp (full), README.md (part).")
        task = self.record(full)
        self.assertEqual((task["payload"]["whole"], task["diff"]["changed_files"]),
                         (["README.md"], 1))
        self.assertEqual(self.watch(), f"#5 waiting: full read {full} is open")
        self.assertEqual(self.board.claim(full, "lumo")["whole"], ["README.md"])
        self.board.submit_result(full, "lumo", [], "Read README.md (full).")
        self.assertEqual(self.watch(), f"#5 posted: APPROVE at {self.head[:12]}")
        self.assertIn(f"then the files read in part by `lumo` in full read {full}.",
                      self.fake.posted[-1]["body"])
        self.assertEqual(self.watch(), f"#5 reviewed: APPROVE at {self.head[:12]}")
        self.assertEqual([p["event"] for p in self.fake.posted], ["APPROVE"])
        payload = {**task["payload"], "whole": ["README.md", "NOTES.md"]}
        with self.assertRaisesRegex(TaskError, "whole names files the change does not have"):
            self.board.submit(kinds.LARGE_DIFF_READ, "demo", self.head, payload)

    def test_a_concern_from_the_full_read_is_a_follow_up_and_goes_to_no_owner(self):
        full = self.in_part("Read core/a.cpp (part), README.md (full).")
        self.answer(full, [blocker(severity="concern", claim="tick() drops a tick at 10.")])
        step = self.watch()
        self.assertEqual(step, f"#5 posted: APPROVE at {self.head[:12]}")
        self.assertIn("Follow-ups (these do not hold this review):\n\n- `core/a.cpp:2`: tick() drops a tick at 10.",
                      self.fake.posted[-1]["body"])
        steps = {5: {"head": self.head, "draft": False, "step": step[3:]}}
        pull = pr_actions.build(self.board, "demo", steps, [], None,
                                datetime.now(timezone.utc))["items"][0]
        self.assertNotEqual(pull["move"], pr_actions.OWNER)

    def test_a_full_read_in_part_again_leaves_the_reviewer_a_move_that_turns_red(self):
        full = self.in_part("Read core/a.cpp (full), README.md (part).")
        self.board.claim(full, "lumo")
        self.board.submit_result(full, "lumo", [], "Read README.md (part).")
        self.assertEqual(self.watch(), f"#5 posted: COMMENT at {self.head[:12]}")
        step = self.watch()
        self.assertEqual(step, f"#5 reviewed: COMMENT at {self.head[:12]}")
        record = json.loads(pr_review.record_path(self.board, "owner/demo", 5, self.head)
                            .read_text(encoding="utf-8"))
        self.assertEqual(record["review"]["read_in_part"], ["README.md"])
        steps = {5: {"head": self.head, "draft": False, "step": step[3:]}}
        later = datetime.now(timezone.utc) + timedelta(minutes=61)
        read = {"task_id": full, "pr": 5, "head": self.head, "poster": "pr-5", "side": None,
                "created_utc": record["created_utc"]}
        for reads, red in (([], True), ([read], False)):
            with self.subTest(reads=len(reads)):
                pull = pr_actions.build(self.board, "demo", steps, reads, None, later)["items"][0]
                self.assertEqual((pull["move"], pr_actions.is_red(pull, later)),
                                 (pr_actions.REVIEWER, red))

    def test_a_failed_full_read_is_not_read_again_at_the_head(self):
        full = self.in_part("Read core/a.cpp (full), README.md (part).")
        self.board.claim(full, "lumo")
        for _ in range(2):
            self.board.submit_result(full, "lumo", [], "")
        self.assertEqual(self.board.peek(full)["state"], "failed")
        self.assertEqual(self.watch(), f"#5 posted: COMMENT at {self.head[:12]}")
        self.assertEqual(self.watch(), f"#5 reviewed: COMMENT at {self.head[:12]}")
        self.assertEqual([p["event"] for p in self.fake.posted], ["COMMENT"])

    def test_a_labeled_pull_request_gets_a_full_read_per_push_and_an_unlabeled_one_a_delta(self):
        first = self.watch().split()[3]
        self.answer(first, [], "Read core/a.cpp (full), README.md (full).")
        self.assertEqual(self.watch(), f"#5 posted: APPROVE at {self.head[:12]}")
        for labels, kind in (([{"name": "safety"}], "full"), ([], "delta")):
            with self.subTest(kind):
                self.fake.pull["labels"] = labels
                self.fake.pull["head"]["sha"] = self.head = self.commit_on(
                    "fix", "README.md", f"push {kind}\n")
                read = self.watch().split()[3]
                self.assertEqual(self.record(read)["payload"]["base"] == self.base_of(first),
                                 kind == "full")
                self.answer(read, [], "Read core/a.cpp (full), README.md (full).")
                self.assertEqual(self.watch(), f"#5 posted: APPROVE at {self.head[:12]}")
                record = json.loads(pr_review.record_path(self.board, "owner/demo", 5, self.head)
                                    .read_text(encoding="utf-8"))
                self.assertEqual((record["read"], "full_read" in record), (kind, False))

    def test_a_labeled_delta_whose_full_read_is_over_the_cap_gets_one_comment_saying_so_and_no_retry(self):
        first = self.watch().split()[3]
        self.answer(first, [], "Read core/a.cpp (full), README.md (full).")
        self.assertEqual(self.watch(), f"#5 posted: APPROVE at {self.head[:12]}")
        self.fake.pull["head"]["sha"] = self.head = self.commit_on("fix", "README.md", "push\n")
        self.fake.pull["labels"] = []
        with mock.patch.object(kinds, "MAX_DIFF_LINES", 1):
            delta = self.watch().split()[3]
            self.fake.pull["labels"] = [{"name": "safety"}]
            self.answer(delta, [], "Read README.md (full).")
            self.assertEqual(self.watch(), f"#5 posted: COMMENT at {self.head[:12]}")
            checkouts = mock.Mock(wraps=pr_review._checkout)
            with mock.patch.object(pr_review, "_checkout", checkouts):
                self.assertRegex(self.watch(), r"^#5 posted: COMMENT at \w+, the full read cannot "
                                 r"run: \d+ changed lines in \d+ files, over the read cap of 1 lines")
                for _ in range(2):
                    self.assertRegex(self.watch(), r"^#5 reviewed: COMMENT")
            checkouts.assert_not_called()
        self.assertEqual([p["event"] for p in self.fake.posted], ["APPROVE", "COMMENT", "COMMENT"])
        self.assertIn("Split the change, or read it in full by hand.", self.fake.posted[-1]["body"])
        record = json.loads(pr_review.record_path(self.board, "owner/demo", 5, self.head)
                            .read_text(encoding="utf-8"))
        self.assertEqual((record["read"], record["review"]["event"], "full_read" in record),
                         ("delta", "COMMENT", False))
        self.assertIn("over the read cap", record["full_read_error"]["why"])

    def base_of(self, task_id):
        return self.record(task_id)["payload"]["base"]

    def test_the_full_read_s_blocker_holds_in_lines_the_delta_did_not_change(self):
        first = self.watch().split()[3]
        self.answer(first, [], "Read core/a.cpp (full), README.md (full).")
        self.assertEqual(self.watch(), f"#5 posted: APPROVE at {self.head[:12]}")
        self.fake.pull["head"]["sha"] = self.head = self.commit_on("fix", "README.md", "push\n")
        with mock.patch.object(pr_rules, "frozen", return_value={}):
            full = self.in_part("Read README.md (full).", "2 files changed, after a delta read",
                                unlabeled_read=True)
        record = json.loads(pr_review.record_path(self.board, "owner/demo", 5, self.head)
                            .read_text(encoding="utf-8"))
        self.assertEqual((record["read"], record.get("frozen_from")), ("delta", None))
        inbox = self.tmp / "coordinator.json"
        pr_notify.write_inbox(inbox, {pr_notify.SOCKET_VAR: "pipe", pr_notify.TOKEN_VAR: "t"},
                              datetime.now())
        self.configure(hand_check_blockers=True, notify={"inbox_file": str(inbox)})
        self.answer(full, [blocker(), blocker(finding=1, severity="concern",
                                              claim="tick() drops a tick at 10.")],
                    "Read core/a.cpp (full), README.md (full).")
        with mock.patch.object(pr_notify, "send"):
            self.assertEqual(self.watch(), f"#5 waiting: hand check of 1 blockers at "
                                           f"{self.head[:12]} (findings {SCOPED}); noted: "
                                           f"pr-watch demo: #5 {self.head[:8]} waits on a hand "
                                           f"check of findings {SCOPED} (pr-hand-check-waiting)")
        self.configure(notify=None)
        pr_hand_check.check_blocker(self.board, load_project("demo", self.projects), 5,
                                    self.head, SCOPED, pr_hand_check.CONFIRMED,
                                    "count stops at ten", NEW_LINE)
        self.assertEqual(self.watch(), f"#5 posted: REQUEST_CHANGES at {self.head[:12]} after "
                                       f"full read {full}")
        record = json.loads(pr_review.record_path(self.board, "owner/demo", 5, self.head)
                            .read_text(encoding="utf-8"))
        self.assertEqual([(f["finding"], f["why"]) for f in record["review"]["followups"]],
                         [(SCOPED + 1, "outside the change since the last read")])
        self.assertIn("- `core/a.cpp:2`: tick() stops at 10", self.fake.posted[-1]["body"])
        proj = load_project("demo", self.projects)
        self.assertEqual(record["labels"], [])
        self.assertFalse(pr_dismiss._no_blocker(self.board, proj, record,
                                                pr_pair.view(self.board, proj, record)))

    def fail(self, task_id):
        self.board.claim(task_id, "lumo")
        for _ in range(2):
            self.board.submit_result(task_id, "lumo", [], "")
        self.assertEqual(self.board.peek(task_id)["state"], "failed")

    def answer_twice(self, task_id, items, note):
        """The answer the board takes with a changed file still unnamed: its second attempt."""
        self.board.claim(task_id, "lumo")
        self.board.submit_result(task_id, "lumo", items, note)
        self.board.submit_result(task_id, "lumo", [], note)
        self.assertEqual(self.board.peek(task_id)["state"], "done")

    def test_a_full_read_puts_first_the_files_no_earlier_read_read_in_full(self):
        self.fail(self.in_part("Read README.md (full), core/a.cpp (part)."))
        self.assertEqual(self.watch(), f"#5 posted: COMMENT at {self.head[:12]}")
        root = self.tmp / "proj"
        _git(root, "checkout", "-q", "-B", "fix", self.head)
        (root / "zz.txt").write_text("a new file" + chr(10), encoding="utf-8")
        _git(root, "add", "zz.txt")
        _git(root, "commit", "-q", "-m", "a new file")
        self.fake.pull["head"]["sha"] = self.head = _git(root, "rev-parse", "HEAD")
        second = self.watch().split()[3]
        task = self.record(second)
        self.assertEqual(task["payload"]["first"], ["core/a.cpp", "zz.txt"])
        self.assertEqual(diff_paths(self.board._diff_text(task)),
                         ["core/a.cpp", "zz.txt", "README.md"])

    def test_a_read_that_leaves_files_unread_gets_a_follow_up_read_of_them_before_its_review(self):
        self.fake.pull["labels"] = []
        first = self.watch().split()[3]
        self.answer_twice(first, [], "Read core/a.cpp (full).")
        line = self.watch()
        self.assertRegex(line, rf"^#5 submitted: full read {TASK} at {self.head[:12]} of 1 files "
                               "left unread or in part$")
        self.assertEqual(self.record(line.split()[4])["payload"]["whole"], ["README.md"])
        self.assertEqual(self.fake.posted, [])

    def test_a_review_with_a_blocker_names_the_files_still_unread(self):
        self.fake.pull["labels"] = []
        first = self.watch().split()[3]
        self.answer_twice(first, [blocker()], "Read core/a.cpp (full).")
        self.fail(self.watch().split()[4])
        self.assertEqual(self.watch(), f"#5 posted: REQUEST_CHANGES at {self.head[:12]}")
        self.assertIn("The read does not name 1 changed files as read: `README.md`.",
                      self.fake.posted[-1]["body"])

    def test_a_push_or_a_hand_read_withdraws_an_open_full_read(self):
        full = self.in_part("Read core/a.cpp (full), README.md (part).")
        pr_review.review(self.board, "demo", 5, self.gh,
                         read_by_hand=(["README.md"], "read it whole at the head"))
        self.assertEqual(self.watch(), f"#5 reviewed: APPROVE at {self.head[:12]}")
        self.assertEqual(self.board.peek(full)["state"], "withdrawn")
        self.fake.pull["head"]["sha"] = self.head = self.commit_on("fix", "README.md", "push\n")
        full = self.in_part("Read core/a.cpp (full), README.md (part).")
        self.fake.pull["head"]["sha"] = self.commit_on("fix", "README.md", "a push\n")
        self.assertRegex(self.watch(), rf"\(withdrew {full}\)$")
        self.assertEqual(self.board.peek(full)["state"], "withdrawn")


class UnreadFirstTests(unittest.TestCase):
    def test_first_files_over_the_file_cap_are_left_out(self):
        changed = [f"f{i}.cpp" for i in range(kinds.MAX_DIFF_FILES + 2)]
        record = {"read": "full", "head": "0" * 40}
        for seen, want in ((changed[:1], None), (changed[:2], changed[2:])):
            with self.subTest(unread=len(changed) - len(seen)), \
                    mock.patch.object(pr_rules, "covered", return_value=set(seen)):
                got = pr_review._unread_first(None, None, [], record, changed)
                self.assertEqual(got.get("first"), want)


if __name__ == "__main__":
    unittest.main()
