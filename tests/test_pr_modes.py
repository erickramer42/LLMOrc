"""Tests of the per-pull-request modes a label gives pr-watch (ADR-0129): check posts nothing, threads_only reads nothing new, drive is the default, and any doubt means check."""

import clean_env  # noqa: F401  # isort: skip
import dataclasses
import json
import sys
import unittest
from pathlib import Path

TESTS = Path(__file__).resolve().parent
for p in (TESTS.parent, TESTS):
    if str(p) not in sys.path:
        sys.path.insert(0, str(p))

from tasks import pr_github, pr_modes, pr_review, pr_watch  # noqa: E402
from tasks.projects import ProjectError, load_project  # noqa: E402
from test_pr_labels import NAMES, LabelGh  # noqa: E402
from test_pr_reread import CONCERN, reply  # noqa: E402
from test_pr_review import PullTestCase, blocker  # noqa: E402
from test_pr_watch import TASK  # noqa: E402

MODES = {"check": "m:check", "threads_only": "m:threads", "drive": "m:drive"}


class ModeTests(PullTestCase):

    def setUp(self):
        super().setUp()
        self.fake = LabelGh(self.head, self.main_tip)
        self.fake.pull["user"] = {"login": "dev-a"}
        self.gh = pr_github.GitHub("owner/demo", token="t", run=self.fake)
        self.configure(pr_labels=NAMES, pr_modes=MODES)

    def watch(self):
        return pr_watch.watch_once(self.board, "demo", self.gh)

    def label(self, *names):
        self.fake.pull["labels"] = [{"name": name} for name in names]

    def tasks(self):
        return [t["task_id"] for t in self.board.list()]

    def record(self):
        path = pr_review.record_path(self.board, "owner/demo", 5, self.head)
        return json.loads(path.read_text(encoding="utf-8"))

    def commented(self):
        """A reviewed head: a safety read with a concern, posted as a COMMENT."""
        self.label("safety")
        rec = pr_review.submit(self.board, "demo", 5, self.gh)
        self.answer(rec["task_id"], [CONCERN])
        self.assertEqual(pr_review.review(self.board, "demo", 5, self.gh)["review"]["event"],
                         pr_review.COMMENT)
        self.fake.posted.clear()

    def test_the_mode_is_the_one_label_drive_without_one_and_check_for_any_doubt(self):
        proj = load_project("demo", self.projects)
        odd = dataclasses.replace(proj, pr_modes=(("fast", "m:fast"),))
        cases = [(proj, [], "drive"), (proj, ["bug", "safety"], "drive"),
                 (proj, ["m:drive"], "drive"), (proj, ["M:THREADS"], "threads_only"),
                 (proj, ["m:check"], "check"), (proj, ["m:threads", "m:check"], "check"),
                 (proj, ["m:drive", "m:check"], "check"), (proj, ["m:drive", "m:threads"], "check"),
                 (odd, ["m:fast"], "check"), (dataclasses.replace(proj, pr_modes=()), ["m:check"],
                                              "drive")]
        for project, labels, mode in cases:
            with self.subTest(labels=labels, mode=mode):
                self.assertEqual(pr_modes.mode_of(project, labels), mode)

    def test_the_mode_labels_are_checked_when_the_project_loads(self):
        cases = [("an unknown mode", {"fast": "x"}), ("an empty name", {"check": ""}),
                 ("a name twice", {"check": "a", "drive": "A"}),
                 ("an action label", {"check": NAMES["hold"]}),
                 ("a full-read label", {"drive": "abi"}), ("not a mapping", ["check"])]
        for name, value in cases:
            with self.subTest(name):
                self.configure(pr_modes=value)
                with self.assertRaisesRegex(ProjectError, "pr_modes"):
                    load_project("demo", self.projects)
        self.configure(pr_modes={"check": "m:check"})
        self.assertEqual(load_project("demo", self.projects).pr_modes, (("check", "m:check"),))

    def test_check_records_what_drive_would_do_and_posts_nothing(self):
        self.label("m:check", NAMES["reread"])
        line, = self.watch()
        self.assertEqual(line, f"#5 check: would submit a read at {self.head[:12]}; nothing posted")
        self.assertEqual((self.tasks(), self.fake.comments, self.fake.removed, self.fake.posted),
                         ([], [], [], []))
        marks = json.loads(pr_modes.checks_path(self.board).read_text(encoding="utf-8"))
        self.assertEqual(marks, {"demo": {"5": {"head": self.head,
                                                "would": f"submit a read at {self.head[:12]}"}}})
        self.label("m:drive", "m:check")
        self.assertEqual(self.watch(), [line])

    def test_check_names_the_post_of_an_answered_read_and_leaves_it_unposted(self):
        self.label("m:check")
        rec = pr_review.submit(self.board, "demo", 5, self.gh)
        self.assertEqual(self.watch(), [f"#5 check: would do nothing, read {rec['task_id']} is open; "
                                        "nothing posted"])
        self.answer(rec["task_id"], [blocker()])
        line, = self.watch()
        self.assertEqual(line, f"#5 check: would post REQUEST_CHANGES at {self.head[:12]}, before "
                               "the verification and the checks; nothing posted")
        self.assertEqual((self.fake.posted, self.record()["review"]), ([], None))
        self.fake.pull["draft"] = True
        self.assertEqual(self.watch(), ["#5 check: would do nothing, a draft; nothing posted"])

    def test_check_and_threads_only_leave_a_held_pull_request_a_draft_and_a_withdrawn_read_alone(self):
        pr_watch.hold(self.board, "demo", 5, "lane D lands first")
        self.label("m:check")
        self.assertEqual(self.watch(), ["#5 check: would do nothing, held (lane D lands first); "
                                        "nothing posted"])
        self.label("m:threads")
        self.assertEqual(self.watch(), ["#5 held: lane D lands first"])
        pr_watch.hold(self.board, "demo", 5, None)
        self.fake.pull["draft"] = True
        self.assertEqual(self.watch(), ["#5 skipped: a draft"])
        self.fake.pull["draft"] = False
        self.label("m:check")
        rec = pr_review.submit(self.board, "demo", 5, self.gh)
        self.board.withdraw(rec["task_id"], "the worker stopped")
        self.assertEqual(self.watch(), [f"#5 check: would replace or stop the read {rec['task_id']} "
                                        "(withdrawn); nothing posted"])
        self.assertEqual((self.fake.posted, self.record()["review"]), ([], None))

    def test_check_counts_the_replies_a_drive_pass_would_answer(self):
        self.commented()
        self.label("safety", "m:check")
        self.fake.threads["issues/5/comments"].append(reply(1))
        line, = self.watch()
        self.assertEqual(line, "#5 check: would submit a re-read for 1 new replies; nothing posted")
        self.assertEqual(self.record().get("rereads", []), [])

    def test_threads_only_reads_no_head_and_refuses_a_read_label(self):
        self.label("m:threads")
        self.assertEqual(self.watch(), [f"#5 threads-only: no review stands at {self.head[:12]}, "
                                        "so no thread to answer"])
        self.assertEqual(self.tasks(), [])
        self.label("m:threads", NAMES["reread"])
        line, = self.watch()
        self.assertRegex(line, r"label pr:reread: no read: this pull request's mode asks for no "
                               "new read$")
        self.assertEqual((self.tasks(), self.fake.removed), ([], [(5, "pr:reread")]))
        self.label("m:threads", NAMES["hold"])
        self.assertRegex(self.watch()[0], r"^#5 held: label pr:hold; label pr:hold: held")

    def test_threads_only_answers_a_reply_as_drive_does_and_reads_no_new_head(self):
        self.commented()
        self.label("safety", "m:threads")
        self.assertEqual(self.watch(), [f"#5 threads-only: no new reply at {self.head[:12]}"])
        self.fake.threads["issues/5/comments"].append(reply(1))
        line, = self.watch()
        self.assertRegex(line, rf"^#5 submitted: re-read {TASK} at {self.head[:12]} for 1 replies$")
        self.fake.pull["head"]["sha"] = self.commit_on(self.head, "core/a.cpp", "int a = 1;\n")
        before = self.tasks()
        self.assertRegex(self.watch()[0], r"^#5 threads-only: no review stands at ")
        self.assertEqual((self.tasks(), self.fake.posted), (before, []))

    def test_drive_is_the_default_and_the_drive_label_changes_nothing(self):
        for labels in ([], ["m:drive"]):
            with self.subTest(labels=labels):
                self.setUp()
                self.label(*labels)
                line, = self.watch()
                self.assertRegex(line, rf"^#5 submitted: read {TASK} at {self.head[:12]}$")

    def test_two_different_mode_labels_act_as_check(self):
        self.label("m:drive", "m:threads")
        line, = self.watch()
        self.assertRegex(line, r"^#5 check: would submit a read at ")
        self.assertEqual(self.tasks(), [])


if __name__ == "__main__":
    unittest.main()
