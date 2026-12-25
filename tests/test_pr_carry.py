"""Tests of an approval carried across merges of main (ADR-0095) on a scratch clone and a fake gh."""

import clean_env  # noqa: F401  # isort: skip
import sys
import unittest
from pathlib import Path
from unittest import mock

TESTS = Path(__file__).resolve().parent
for p in (TESTS.parent, TESTS):
    if str(p) not in sys.path:
        sys.path.insert(0, str(p))

from tasks import kinds, pr_carry, pr_moves, pr_reapprove, pr_review, pr_watch  # noqa: E402
from tasks.board import OPEN  # noqa: E402
from tasks.pr_github import NotGreen  # noqa: E402
from tasks.pr_review import APPROVE, REQUEST_CHANGES  # noqa: E402
from test_pr_review import PullTestCase, blocker  # noqa: E402
from test_tasks import _git  # noqa: E402

MAIN_LINE = "void tick() { count += 1; }"
RESOLVED = "void tick() { if (count < 10) count += 1; }"
SAFETY = [{"name": "safety"}]


class CarryTests(PullTestCase):
    """An approval at self.head, then a later head built on the scratch clone."""

    def setUp(self):
        super().setUp()
        self.root = self.tmp / "proj"
        rec = pr_review.submit(self.board, "demo", 5, self.gh)
        self.answer_decided(rec["task_id"], [blocker(severity="concern")])
        self.assertEqual(pr_review.review(self.board, "demo", 5, self.gh)["review"]["event"],
                         APPROVE)
        self.approval = self.fake.posted[-1]

    def write(self, path, text):
        target = self.root / path
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(text, encoding="utf-8")
        _git(self.root, "add", path)

    def commit(self, start, files):
        _git(self.root, "checkout", "-q", "-B", "fix", start)
        for path, text in files.items():
            self.write(path, text)
        _git(self.root, "commit", "-qm", "a push")
        return _git(self.root, "rev-parse", "HEAD")

    def merge(self, ours, theirs, files=None):
        """A merge commit of theirs into ours, git's clean merge or, given
        files, with those files written over it: a resolution by hand."""
        _git(self.root, "checkout", "-q", "-B", "fix", ours)
        _git(self.root, "merge", "-q", "--no-edit", "-X", "ours", theirs)
        for path, text in (files or {}).items():
            self.write(path, text)
        if files:
            _git(self.root, "commit", "-q", "--amend", "--no-edit")
        return _git(self.root, "rev-parse", "HEAD")

    def main_conflicting(self, start=None):
        """main with line 2 of core/a.cpp changed against the pull request's."""
        return self.commit(start or self.main_tip, {"core/a.cpp": f"int count = 0;\n{MAIN_LINE}\n"})

    def resolved_then_docs(self):
        main = self.main_conflicting()
        merged = self.merge(self.head, main, {"core/a.cpp": f"int count = 0;\n{RESOLVED}\n"})
        return self.commit(merged, {"docs/a.md": "A.\n"}), main

    def push(self, head, base=None, labels=()):
        self.fake.pull["head"]["sha"] = head
        self.fake.pull["base"]["sha"] = base or self.main_tip
        self.fake.pull["labels"] = list(labels)

    def resolution(self, labels=(), start=None):
        self.configure(worktrees="trees")
        main = self.main_conflicting(start)
        head = self.merge(self.head, main, {"core/a.cpp": f"int count = 0;\n{RESOLVED}\n"})
        self.push(head, main, labels)
        with self.assertRaises(pr_reapprove.Resolution) as caught:
            pr_reapprove.reapprove(self.board, "demo", 5, self.gh)
        return head, pr_reapprove.submit_resolution(self.board, "demo", 5, self.gh,
                                                    caught.exception)

    def test_heads_the_approval_carries_to_are_approved_at_once(self):
        docs = {"docs/guide.md": "Guide.\n", "changelog.d/5.md": "Bounded ticks.\n"}
        cases = [
            ("a clean merge on a safety pull request",
             lambda: self.merge(self.head, self.main_tip), SAFETY,
             "are 1 merges whose git show --remerge-diff names no file outside"),
            ("a push of docs and changelog fragments alone",
             lambda: self.commit(self.head, docs), (),
             "are changes to changelog.d/5.md, docs/guide.md alone"),
            ("a docs push and a clean merge",
             lambda: self.merge(self.commit(self.head, docs), self.main_tip), (),
             "are 1 merges whose git show --remerge-diff names no file outside docs/**, "
             "changelog.d/** and changes to changelog.d/5.md, docs/guide.md alone"),
        ]
        for name, build, labels, why in cases:
            with self.subTest(name):
                head = build()
                self.push(head, labels=labels)
                out = pr_reapprove.reapprove(self.board, "demo", 5, self.gh)
                self.assertEqual((out["review"]["event"], out["reapproved_from"]),
                                 (APPROVE, self.head))
                self.assertEqual(out["carried"]["rule"], pr_carry.CLEAN)
                self.assertEqual(out["route"]["reader"], "none")
                body = self.fake.posted[-1]["body"]
                self.assertIn(f"Re-approved {head[:12]}: the approval at {self.head[:12]} "
                              "carries, as the commits since it that main lacks " + why, body)
                pr_review.record_path(self.board, "owner/demo", 5, head).unlink()

    def test_heads_the_approval_does_not_carry_to_take_the_normal_read(self):
        cases = [
            ("a pull request commit changed", lambda: (self.commit(
                self.head, {"core/b.cpp": "int b;\n"}), None),
             "commit [0-9a-f]{12} changes core/b.cpp"),
            ("a resolution before the head", self.resolved_then_docs,
             "a merge other than the head resolved conflicts in core/a.cpp"),
            ("an unresolvable base", lambda: (self.merge(self.head, self.main_tip), "f" * 40),
             "the approval does not carry: git rev-parse"),
        ]
        for name, build, message in cases:
            with self.subTest(name):
                head, base = build()
                self.push(head, base, SAFETY)
                with self.assertRaisesRegex(pr_reapprove.NotEligible, message):
                    pr_reapprove.reapprove(self.board, "demo", 5, self.gh)
        self.assertEqual(len(self.fake.posted), 1)

    def test_a_red_or_pending_head_or_a_contested_review_at_the_approval_stops_the_carry(self):
        head = self.merge(self.head, self.main_tip)
        self.push(head, labels=SAFETY)
        mine, stale = self.approval["commit_id"], {"review_id": 7, "state": "approved",
                                                   "dismissal_message": None}
        human = {"id": 90, "user": {"login": "someone"}, "commit_id": mine}
        cases = [
            ("red", {"state": "failure"}, [], [], NotGreen),
            ("pending", {"state": "pending"}, [], [], NotGreen),
            ("changes requested", None, [dict(human, state="CHANGES_REQUESTED")], [],
             "review 90 requests changes at"),
            ("dismissed by hand", None, [dict(human, state="DISMISSED")],
             [{"event": "review_dismissed", "dismissed_review": dict(
                 stale, review_id=90, dismissal_message="no", dismissal_commit_id=None)}],
             "review 90 at [0-9a-f]{12} was dismissed by hand"),
            ("dismissed with no event", None, [dict(human, state="DISMISSED")], [],
             "was dismissed with no dismissal on the timeline"),
        ]
        for name, status, reviews, events, raised in cases:
            with self.subTest(name):
                self.fake.status = {"statuses": [dict({"context": "ci-result"}, **(
                    status or {"state": "success"}))]}
                self.fake.threads["pulls/5/reviews"][1:] = reviews
                self.fake.threads["issues/5/timeline"][:] = events
                with (self.assertRaises(raised) if isinstance(raised, type) else
                      self.assertRaisesRegex(pr_reapprove.NotEligible, raised)):
                    pr_reapprove.reapprove(self.board, "demo", 5, self.gh)
        self.assertEqual(len(self.fake.posted), 1)
        self.fake.status = {"statuses": [{"context": "ci-result", "state": "success"}]}
        self.fake.threads["pulls/5/reviews"][0]["state"] = "DISMISSED"
        self.fake.threads["pulls/5/reviews"][1:] = []
        self.fake.threads["issues/5/timeline"][:] = [{"event": "review_dismissed",
                                                      "dismissed_review": dict(
                                                          stale, dismissal_commit_id=head)}]
        self.assertEqual(pr_reapprove.reapprove(self.board, "demo", 5, self.gh)["review"]["event"],
                         APPROVE)

    def test_a_conflicted_merge_gets_a_read_of_its_resolution_alone_ahead_of_other_reads(self):
        other = self.board.submit("large_diff_read", "demo", self.head, {"base": self.base},
                                  caller="pr-6")["task_id"]
        head, rec = self.resolution(SAFETY)
        self.assertEqual((rec["read"], rec["carry"]["from"], rec["carry"]["resolved"]),
                         ("delta", self.head, ["core/a.cpp"]))
        self.assertEqual(rec["route"], {"class": "labeled", "reader": "any", "model": None})
        diff = self.record(rec["task_id"])["diff"]
        text = (self.board.dir / diff["path"]).read_text(encoding="utf-8")
        self.assertIn(f"+{RESOLVED}", text)
        self.assertIn("-<<<<<<<", text)
        self.assertNotIn("NOTES.md", text)
        self.assertEqual([r["task_id"] for r in self.board.list(state=OPEN, worker="lumo")][:2],
                         [rec["task_id"], other])
        self.answer(rec["task_id"], [], note="Read core/a.cpp (full).")
        out = pr_review.review(self.board, "demo", 5, self.gh)
        self.assertEqual(out["review"]["event"], APPROVE)
        self.assertIn(f"Carried from the approval at {self.head[:12]}: the merge at {head[:12]} "
                      "resolved conflicts in core/a.cpp, and this read of only its resolution "
                      "hunks holds no blocker.", out["review"]["body"])

    def test_a_resolution_read_over_the_cap_is_cut_by_moves_or_posted_as_before(self):
        cut = {"payload": {"files": {}, "blocks": [], "context": 3, "unmatched": 1},
               "record": {"unmatched": 1, "read_lines": 2, "read_files": 1, "blocks": []}}
        for name, found in (("a plan brings it under the cap", cut), ("no plan does", None)):
            with self.subTest(name), mock.patch.object(kinds, "MAX_DIFF_LINES", 0),                     mock.patch.object(pr_moves, "plan", return_value=found),                     mock.patch.object(type(self.board), "submit",
                                      return_value={"task_id": "t"}) as submit:
                _, rec = self.resolution()
                sent = submit.call_args.args[3]
                self.assertEqual(sent.get("moves"), found and found["payload"])
                self.assertEqual(rec.get("moves"), found and found["record"])
                pr_review.record_path(self.board, "owner/demo", 5, rec["head"]).unlink()

    def test_a_resolution_of_concern_files_alone_is_read_and_its_blocker_holds(self):
        head, rec = self.resolution(start=self.base)
        self.answer(rec["task_id"], [blocker(quote=RESOLVED, claim="tick() can pass 10.")])
        out = pr_review.review(self.board, "demo", 5, self.gh)
        self.assertEqual(out["review"]["event"], REQUEST_CHANGES)
        self.assertNotIn("Carried from", out["review"]["body"])

    def test_a_review_contested_before_the_carried_approval_posts_brings_a_full_read(self):
        wordy = blocker(severity="concern", quote=RESOLVED, claim="a robust bound on the ticks.")
        for name, items in (("clean", []), ("held for its text, then released", [wordy])):
            with self.subTest(name):
                self.doCleanups()
                self.setUp()
                head, rec = self.resolution()
                self.answer(rec["task_id"], items, note="Read core/a.cpp (full).")
                if items:
                    self.assertIn("held: text check: the APPROVE review",
                                  pr_watch.watch_once(self.board, "demo", self.gh)[0])
                    pr_watch.hold(self.board, "demo", 5, None)
                self.fake.threads["pulls/5/reviews"].append(
                    {"id": 90, "user": {"login": "someone"}, "commit_id": self.head,
                     "state": "CHANGES_REQUESTED"})
                line = pr_watch.watch_once(self.board, "demo", self.gh)[0]
                self.assertRegex(line, rf"^#5 submitted: read task_\S+ at {head[:12]}.*, replacing "
                                       rf"{rec['task_id']} \(the approval at {self.head[:12]} no longer "
                                       "carries: review 90 requests changes")
                self.assertEqual(len(self.fake.posted), 1)

    def test_pr_watch_posts_the_resolution_read_at_once(self):
        self.configure(worktrees="trees")
        main = self.main_conflicting()
        head = self.merge(self.head, main, {"core/a.cpp": f"int count = 0;\n{RESOLVED}\n"})
        self.push(head, main)
        line = pr_watch.watch_once(self.board, "demo", self.gh)[0]
        self.assertRegex(line, rf"^#5 submitted: resolution read task_\S+ at {head[:12]}, "
                               rf"carrying the approval at {self.head[:12]}$")

    def clean_head(self):
        head = self.merge(self.head, self.main_tip)
        self.push(head)
        return head

    def test_a_conflict_resolved_to_one_parents_file_is_read_never_carried(self):
        self.configure(worktrees="trees")
        for side in ("pull request", "main"):
            with self.subTest(side):
                main = self.main_conflicting()
                taken = {"core/a.cpp": f"int count = 0;\n{MAIN_LINE}\n"} if side == "main" else None
                self.push(self.merge(self.head, main, taken), main)
                with self.assertRaises(pr_reapprove.Resolution):
                    pr_reapprove.reapprove(self.board, "demo", 5, self.gh)
        self.assertEqual(len(self.fake.posted), 1)

    def test_a_read_pr_watch_already_wrote_at_the_head_gives_way_to_the_carry(self):
        self.clean_head()
        waiting = pr_review.submit(self.board, "demo", 5, self.gh)
        self.assertIsNone(waiting["review"])
        out = pr_reapprove.reapprove(self.board, "demo", 5, self.gh)
        self.assertEqual((out["review"]["event"], out["replaced_read"]), (APPROVE, waiting["task_id"]))
        self.assertEqual(self.board.get(waiting["task_id"])["state"], "withdrawn")
        with self.assertRaisesRegex(pr_reapprove.TaskError, "already has a record"):
            pr_reapprove.reapprove(self.board, "demo", 5, self.gh)

    def test_pr_watch_carries_over_the_read_it_wrote_and_leaves_a_head_that_does_not_carry(self):
        self.clean_head()
        waiting = pr_review.submit(self.board, "demo", 5, self.gh)
        line = pr_watch.watch_once(self.board, "demo", self.gh)[0]
        self.assertRegex(line, rf"^#5 reapproved: .* from the approval at {self.head[:12]}, replacing the read "
                               rf"{waiting['task_id']}")
        other = self.commit(self.head, {"core/b.cpp": "int b;\n"})
        self.push(other)
        waiting = pr_review.submit(self.board, "demo", 5, self.gh)
        self.assertIn(f"waiting: read {waiting['task_id']}", pr_watch.watch_once(self.board, "demo", self.gh)[0])


if __name__ == "__main__":
    unittest.main()
