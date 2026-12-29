"""Tests of pr-watch (ADR-0013): each open pull request's next safe step, against a fake gh."""

import clean_env  # noqa: F401  # isort: skip
import itertools
import json
import subprocess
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

from tasks import post_text, pr_actions, pr_github, pr_notify, pr_reapprove, pr_review, pr_watch  # noqa: E402
from tasks.board import TaskError  # noqa: E402
from tasks.projects import ProjectError, load_project  # noqa: E402
from test_pr_review import PullTestCase, blocker  # noqa: E402
from test_tasks import at, stamp  # noqa: E402

TASK = r"task_\d{8}_\d{6}_[0-9a-f]{6}"
PENDING = [{"context": "ci", "state": "pending"}]
REFUSED = ["Generated with", "Robot-Session", "\U0001f916"]
ATTRIBUTED = "\n\nRobot-Session: abc"


class WatchTests(PullTestCase):

    def watch(self):
        return pr_watch.watch_once(self.board, "demo", self.gh)

    def push(self, head):
        self.fake.pull["head"]["sha"] = head

    def test_each_push_gets_the_next_safe_step(self):
        self.configure(worktrees="trees")
        first, = self.watch()
        self.assertRegex(first, rf"^#5 submitted: read ({TASK}) at {self.head[:12]}$")
        task_id = first.split()[3]
        self.assertEqual(self.watch(), [f"#5 waiting: read {task_id} is open"])
        self.answer(task_id, [blocker(severity="concern")])
        with mock.patch.dict(self.fake.status, statuses=PENDING):
            self.assertEqual(self.watch(), ["#5 waiting on checks for the approval: 1 pending"])
        self.assertEqual(self.watch(), [f"#5 posted: APPROVE at {self.head[:12]}"])
        self.assertEqual(self.watch(), [f"#5 reviewed: APPROVE at {self.head[:12]}"])

        fix = self.commit_on(self.head, "core/a.cpp", "int fixed = 1;\n")
        self.push(fix)
        with mock.patch.dict(self.fake.status, statuses=[{"context": "ci", "state": "error"}]):
            self.assertEqual(self.watch(),
                             ["#5 checks failed, a re-approval is not posted: ci=error"])
        self.assertEqual(self.watch(),
                         [f"#5 reapproved: {fix[:12]} from the approval at {self.head[:12]}"])

        other = self.commit_on(fix, "README.md", "more\n")
        self.push(other)
        line, = self.watch()
        self.assertRegex(line, rf"^#5 submitted: read {TASK} at {other[:12]}$")
        again = self.unchecked_out(other)
        self.push(again)
        line, tree = self.watch(), f"board-pr5-{again[:12]}"
        self.assertRegex(line[0], rf"^#5 submitted: read ({TASK}) at {again[:12]} in {tree} "
                                  rf"\(withdrew {TASK}\)$")
        self.answer(line[0].split()[3], [], note="Read core/a.cpp (full) and README.md (full).")
        lines = self.watch()
        self.assertEqual(lines[0], f"#5 posted: APPROVE at {again[:12]}")
        self.assertRegex(lines[1], rf"^removed .*{tree}$")
        self.assertEqual([p["event"] for p in self.fake.posted], ["APPROVE"] * 3)

    def test_a_gh_call_that_never_returns_or_is_refused_ends_the_step_with_a_line_and_no_post(self):
        listing, calls = self.fake, []

        def never(args, timeout=None, **kw):
            if timeout is None:
                raise AssertionError("a gh call with no timeout can block the pass for good")
            raise subprocess.TimeoutExpired(args, timeout)

        def refused(text):
            return lambda args, **kw: SimpleNamespace(returncode=1, stdout=b"", stderr=text)
        for name, hang, want, later in (
                ("never returns", never, r"timed out after 120 s", 0),
                ("rate limited", refused(b"gh: API rate limit exceeded (HTTP 403)"),
                 r"failed: gh: API rate limit exceeded \(HTTP 403\)", 0),
                ("secondary limit", refused(b"You have exceeded a secondary rate limit (HTTP 403)"),
                 r"failed: You have exceeded a secondary rate limit \(HTTP 403\)", 0),
                ("not found", refused(b"HTTP 404: Not Found"), r"failed: HTTP 404: Not Found", None)):
            with self.subTest(name):
                calls.clear()
                gh = pr_github.GitHub("owner/demo", token="t", run=lambda args, hang=hang, **kw: (
                    listing(args, **kw) if "pulls?state=open" in args[-1]
                    else calls.append(args) or hang(args, **kw)))
                lines = pr_watch.watch_once(self.board, "demo", gh)
                self.assertRegex(lines[0], rf"^#5 error: gh api .*{want}$")
                self.assertEqual(listing.posted, [])
                if later is not None:
                    self.assertEqual(len(calls) - 1, later)
                    with self.assertRaisesRegex(TaskError, r"not run: .*a later pass asks again"):
                        gh.pulls()

    def test_held_draft_and_unfetched_pull_requests_are_left_alone(self):
        pr_watch.hold(self.board, "demo", 5, "lane D lands first")
        self.assertEqual(self.watch(), ["#5 held: lane D lands first"])
        self.assertEqual(pr_watch.hold(self.board, "demo", 5, None), {})
        self.fake.pull["draft"] = True
        self.assertEqual(self.watch(), ["#5 skipped: a draft"])
        self.fake.pull["draft"] = False
        self.push("f" * 40)
        self.assertEqual(self.watch(), [f"#5 fetch: {'f' * 12} is not in the clone "
                                        "(git fetch origin pull/5/head)"])
        self.assertEqual((self.board.list(), self.fake.posted), ([], []))

    def test_a_held_pull_request_still_loses_its_reads_at_older_heads(self):
        first, = self.watch()
        task_id = first.split()[3]
        pr_watch.hold(self.board, "demo", 5, "lane D lands first")
        self.assertEqual(self.watch(), ["#5 held: lane D lands first"])
        self.push(self.commit_on(self.head, "README.md", "more\n"))
        self.assertEqual(self.watch(), [f"#5 held: lane D lands first (withdrew {task_id})"])
        self.assertEqual([t["state"] for t in self.board.list()], ["withdrawn"])
        self.assertEqual(self.fake.posted, [])

    def test_a_review_the_text_check_hits_holds_the_pull_request_and_posts_nothing(self):
        first, = self.watch()
        task_id = first.split()[3]
        self.answer(task_id, [blocker(severity="concern", claim="A robust counter.")])
        line, = self.watch()
        why = (f"text check: the APPROVE review at {self.head[:12]} held for a person, nothing posted: "
               f"1 text findings, line 7 marketing or generated-prose word; the text is in {post_text.FILE}")
        self.assertEqual(line, f"#5 held: {why}")
        self.assertEqual(pr_watch.holds(self.board, "demo"), {5: why})
        kept = json.loads(post_text.path(self.board.dir.parent).read_text(encoding="utf-8"))["demo"]["5"]
        self.assertEqual((kept["head"], [f["rule"] for f in kept["findings"]]),
                         (self.head, ["marketing or generated-prose word"]))
        self.assertIn("A robust counter.", kept["text"])
        self.assertEqual(self.watch(), [f"#5 held: {why}"])
        repo = pr_review.github_project(self.board, "demo").github
        record = json.loads(pr_review.record_path(self.board, repo, 5, self.head).read_text(encoding="utf-8"))
        self.assertEqual((record["review"], self.fake.posted), (None, []))

    def test_a_covered_pull_request_is_read_twice_and_side_a_alone_posts(self):
        with self.assertRaisesRegex(TaskError, "no pair rule"):
            pr_review.submit(self.board, "demo", 5, self.gh, pair=True)
        self.configure(pair={"sides": [["havne-sub-*"], ["stdio"]], "paths": ["core/"]})
        first, = self.watch()
        self.assertRegex(first, rf"^#5 submitted: read {TASK} at {self.head[:12]}, "
                                rf"paired with {TASK}$")
        note = "Read core/a.cpp (full) and README.md (full)."
        self.answer_as(first.split()[3], "havne-sub-1", [])
        other = self.commit_on(self.head, "README.md", "more\n")
        self.push(other)
        second, = self.watch()
        self.assertNotIn("withdrew", second)
        self.assertEqual(self.board.peek(first.split()[-1])["state"], "open")
        third = self.commit_on(other, "README.md", "again\n")
        self.push(third)
        line, = self.watch()
        a, b = line.split()[3], line.split()[8]
        self.assertIn(f"(withdrew {second.split()[3]}, {second.split()[-1]})", line)
        self.assertEqual(self.board.peek(a)["pair"]["other"], b)
        self.answer_as(b, "stdio", [blocker()], note)
        self.assertEqual(self.watch(), [f"#5 waiting: read {a} is open"])
        self.answer_as(a, "havne-sub-1", [], note)
        self.assertEqual(self.watch(), [f"#5 posted: APPROVE at {third[:12]}"])
        self.assertEqual([p["event"] for p in self.fake.posted], ["APPROVE"])

    def test_a_lapsed_claim_is_named_and_a_stopped_read_is_read_again_twice(self):
        first, = self.watch()
        task_id = first.split()[3]
        with at(0):
            self.board.claim(task_id, "stdio")
        with at(60):
            self.assertEqual(self.watch(), [f"#5 waiting: read {task_id} is open; reopened, "
                                            f"after stdio's claim expired at {stamp(60)}"])
        self.board.claim(task_id, "stdio")
        for answer in ("nope", [{"verdict": "maybe"}]):
            self.board.submit_result(task_id, "stdio", answer)
        reads = [task_id]
        for state in ("failed", "withdrawn"):
            line, = self.watch()
            self.assertRegex(line, rf"^#5 submitted: read {TASK} at {self.head[:12]}, "
                                   rf"replacing {reads[-1]} \({state}\)$")
            reads.append(line.split()[3])
            self.board.withdraw(reads[-1], "the worker stopped")
        self.assertEqual(self.watch(), [f"#5 stopped: the read at {self.head[:12]} was "
                                        "withdrawn; nothing to post"])
        record = json.loads(pr_review.record_path(self.board, "owner/demo", 5, self.head)
                            .read_text(encoding="utf-8"))
        self.assertEqual([r["task_id"] for r in record["earlier_reads"]], reads[:2])
        with self.assertRaisesRegex(TaskError, "already had 2 fresh reads"):
            pr_review.submit(self.board, "demo", 5, self.gh, fresh=True)
        self.assertEqual(self.fake.posted, [])

    def test_refused_text_blocks_an_approval_until_it_is_edited_out(self):
        for bad in ("Generated with", ["ok", ""], [3]):
            self.configure(refuse_pr_text=bad)
            with self.subTest(bad=bad), self.assertRaisesRegex(ProjectError, "refuse_pr_text"):
                load_project("demo", self.projects)
        self.configure(refuse_pr_text=REFUSED)
        self.fake.pull["title"] = "Count ticks \U0001f916"
        self.fake.pull["body"] = "Counts ticks.\n\nGenerated WITH `a tool`"
        first, = self.watch()
        self.answer(first.split()[3], [])
        where = "refused text in title, body line 3"
        self.assertEqual(self.watch(), [f"#5 blocked: {where}; posted COMMENT at {self.head[:12]}"])
        self.assertEqual(self.watch(), [f"#5 blocked: {where}; the comment naming it is posted"])
        posted, = self.fake.posted
        self.assertEqual(posted["event"], "COMMENT")
        self.assertIn("- title: ` Count ticks \U0001f916 `\n"
                      "- body line 3: `` Generated WITH `a tool` ``", posted["body"])
        self.fake.pull["title"] = "Count ticks"
        self.fake.pull["body"] = "Counts ticks, generated from the spec."
        self.assertEqual(self.watch(), [f"#5 posted: APPROVE at {self.head[:12]}"])
        self.assertEqual(len(self.board.list()), 1)

    def test_refused_text_after_an_approval_requests_changes_until_it_is_gone(self):
        self.configure(refuse_pr_text=REFUSED)
        first, = self.watch()
        self.answer(first.split()[3], [])
        at_head = self.head[:12]
        self.assertEqual(self.watch(), [f"#5 posted: APPROVE at {at_head}"])
        self.assertEqual(self.watch(), [f"#5 reviewed: APPROVE at {at_head}"])
        approval = self.fake.posted[0]["body"]
        self.fake.pull["body"] = "Counts ticks.\n\nGenerated with a tool"
        self.assertEqual(self.watch(), [f"#5 posted: REQUEST_CHANGES at {at_head}, refused text "
                                        "in body line 3 after the approval"])
        self.assertEqual(self.watch(), ["#5 blocked: refused text in body line 3; "
                                        "the REQUEST_CHANGES naming it is posted"])
        self.fake.pull["body"] = "Counts ticks."
        with mock.patch.dict(self.fake.status, statuses=PENDING):
            self.assertEqual(self.watch(), ["#5 waiting on checks for the approval again: "
                                            "1 pending"])
        self.assertEqual(self.watch(), [f"#5 reapproved: {at_head} again, the refused text is gone"])
        self.assertEqual(self.watch(), [f"#5 reviewed: APPROVE at {at_head}"])
        self.configure(refuse_pr_text=REFUSED + ["Counts ticks"])
        self.assertEqual(self.watch(), [f"#5 posted: REQUEST_CHANGES at {at_head}, refused text "
                                        "in body line 1 after the approval"])
        self.assertEqual([p["event"] for p in self.fake.posted],
                         ["APPROVE", "REQUEST_CHANGES", "APPROVE", "REQUEST_CHANGES"])
        self.assertTrue(self.fake.posted[2]["body"].startswith("The refused text is gone"))
        self.assertTrue(self.fake.posted[2]["body"].endswith(approval))
        _, record = pr_review.pr_records(self.board, "owner/demo", 5)[0]
        self.assertEqual(record["review"]["body"], approval)
        self.assertEqual([r["event"] for r in record["attribution_reviews"]],
                         ["REQUEST_CHANGES", "APPROVE", "REQUEST_CHANGES"])
        self.assertEqual(len(self.board.list()), 1)

    def test_refused_headings_match_heading_lines_of_the_body_alone(self):
        self.configure(refuse_pr_headings=[""])
        with self.assertRaisesRegex(ProjectError, "refuse_pr_headings"):
            load_project("demo", self.projects)
        self.configure(refuse_pr_headings=["owner"])
        proj = load_project("demo", self.projects)
        self.fake.pull["title"] = "# Owner notes"
        self.fake.commits[0]["commit"]["message"] = "Count ticks\n\n## Owner"
        self.fake.pull["body"] = "CODEOWNERS names the file owner.\n\n  ### Open OWNER calls\n"
        with self.assertRaisesRegex(pr_review.Attributed, r"refused text: body line 3: ### Open "
                                    r"OWNER calls$"):
            pr_review.check_attribution(self.gh, proj, 5)
        self.fake.pull["body"] = "CODEOWNERS names the file owner.\n\n## Coowner list\n"
        with self.assertRaisesRegex(pr_review.Attributed, r"refused text: body line 3: ## Coowner list$"):
            pr_review.check_attribution(self.gh, proj, 5)
        self.fake.pull["body"] = "CODEOWNERS names the file owner."
        self.assertEqual(pr_review.check_attribution(self.gh, proj, 5), "")

    def test_a_refused_commit_message_blocks_a_reapproval(self):
        self.configure(refuse_pr_text=REFUSED)
        first, = self.watch()
        self.answer(first.split()[3], [blocker(severity="concern")])
        self.assertEqual(self.watch(), [f"#5 posted: APPROVE at {self.head[:12]}"])
        fix = self.commit_on(self.head, "core/a.cpp", "int fixed = 1;\n")
        self.push(fix)
        self.fake.commits.append({"sha": fix, "commit": {
            "message": "Fix the count\n\nrobot-session: someone@example.com"}})
        with self.assertRaisesRegex(pr_review.Attributed, f"commit {fix[:12]} line 3: robot-sess"):
            pr_reapprove.reapprove(self.board, "demo", 5, self.gh)
        self.assertEqual(self.watch(), [f"#5 blocked: refused text in commit {fix[:12]} line 3; "
                                        f"posted COMMENT at {fix[:12]}"])
        self.assertIn("someone&#64;example.com", self.fake.posted[-1]["body"])
        self.assertEqual([p["event"] for p in self.fake.posted], ["APPROVE", "COMMENT"])
        self.assertEqual(len(self.board.list()), 1)

    def test_commit_messages_go_unchecked_only_when_no_allowed_merge_keeps_them(self):
        self.configure(refuse_pr_text=REFUSED)
        proj = load_project("demo", self.projects)
        self.fake.commits[0]["commit"]["message"] = "Count ticks" + ATTRIBUTED
        squash = {"allow_merge_commit": False, "allow_rebase_merge": False,
                  "squash_merge_commit_title": "PR_TITLE", "squash_merge_commit_message": "PR_BODY"}
        waived = "commit messages not checked: only squash merges, titled PR_TITLE with message "
        cases = [
            ("squash with the body", squash, waived + "PR_BODY"),
            ("squash with no message", {**squash, "squash_merge_commit_message": "BLANK"},
             waived + "BLANK"),
            ("squash with the commit messages",
             {**squash, "squash_merge_commit_message": "COMMIT_MESSAGES"}, None),
            ("squash titled by a lone commit",
             {**squash, "squash_merge_commit_title": "COMMIT_OR_PR_TITLE"}, None),
            ("merge commits allowed", {**squash, "allow_merge_commit": True}, None),
            ("rebase allowed", {**squash, "allow_rebase_merge": True}, None),
            ("fields the token cannot read", {"allow_squash_merge": True}, None),
            ("settings unreadable", None, None),
        ]
        for name, settings, note in cases:
            with self.subTest(name):
                self.fake.repo = settings
                if note is None:
                    with self.assertRaisesRegex(pr_review.Attributed, "commit .* line 3"):
                        pr_review.check_attribution(self.gh, proj, 5)
                else:
                    self.assertEqual(pr_review.check_attribution(self.gh, proj, 5), note)
        self.fake.commits[0]["commit"]["message"] = "Count ticks"
        self.assertRegex(pr_review.check_attribution(self.gh, proj, 5),
                         r"^commit messages checked: the merge settings could not be read \(gh api")
        self.fake.commits[0]["commit"]["message"] = "Count ticks" + ATTRIBUTED
        self.fake.pull["title"] = "Count ticks \U0001f916"
        self.fake.repo = squash
        with self.assertRaisesRegex(pr_review.Attributed, "title"):
            pr_review.check_attribution(self.gh, proj, 5)
        self.fake.pull["title"] = "Count ticks"
        first, = self.watch()
        self.answer(first.split()[3], [])
        self.assertEqual(self.watch(), [f"#5 posted: APPROVE at {self.head[:12]}; {waived}PR_BODY"])

    def answer_as(self, task_id, worker, items, note="Read core/a.cpp (full)."):
        self.board.claim(task_id, worker)
        self.board.submit_result(task_id, worker, items, note)


class DismissTests(PullTestCase):
    """A later review from a read that finds no blocker dismisses this
    account's earlier REQUEST_CHANGES on the next pass, and nothing else."""

    FIXED = {"earlier": 0, "verdict": "fixed", "file": "core/a.cpp", "quote": "int fixed = 1;",
             "reason": "fixed bounds every tick."}

    def setUp(self):
        super().setUp()
        self.pad()
        clock = (f"2026-12-04T00:{i // 60:02d}:{i % 60:02d}Z" for i in itertools.count())
        self.enterContext(mock.patch.object(pr_review, "_now", side_effect=clock))

    def watch(self):
        return pr_watch.watch_once(self.board, "demo", self.gh)

    def read(self, items, note="Read core/a.cpp (full)."):
        line, = self.watch()
        self.answer(line.split()[3], items, note)
        return line.split()[3]

    def requested_then_pushed(self):
        """Review 7, a REQUEST_CHANGES at the first head, then a push."""
        self.read([blocker()])
        line, = self.watch()
        self.assertRegex(line, rf"^#5 posted: REQUEST_CHANGES at {self.head[:12]}(; lane: .*)?$")
        fix = self.fix_on(self.head)
        self.fake.pull["head"]["sha"] = fix
        return fix

    def listings(self):
        return sum("pulls/5/reviews?" in p for p in self.fake.paths)

    def reread_unanswered(self, times):
        """Answers each fresh read the pass posts with a note that names no file."""
        for _ in range(times):
            line, = self.watch()
            self.assertRegex(line, rf"^#5 submitted: read {TASK} at \w+, replacing {TASK} "
                                   r"\(done, not approvable\)$")
            self.answer_unnamed(line.split()[3])

    def read_unnamed(self):
        self.answer_unnamed(self.watch()[0].split()[3])

    def answer_unnamed(self, task_id):
        self.answer(task_id, [self.FIXED], "Read the change.")
        self.board.submit_result(task_id, "lumo", [self.FIXED], "Read the change.")

    def told(self, sent):
        """The texts sent, but for the lane's blocker lines (ADR-0096)."""
        texts = [json.loads(x)["message"]["content"] for d in sent
                 for x in d.decode("utf-8").splitlines()[1:]]
        return [t for t in texts if "| blockers: " not in t]

    def sent_lines(self):
        inbox = self.tmp / "havne.inbox.json"
        inbox.write_text(json.dumps({"socket": "pipe", "token": "tok"}), encoding="utf-8")
        self.configure(notify={"inbox_file": str(inbox)})
        sent = []
        self.enterContext(mock.patch.object(pr_notify, "send",
                                            side_effect=lambda a, d: sent.append(d)))
        return sent

    def test_a_read_that_cannot_approve_is_read_again_twice_before_a_comment(self):
        fix = self.requested_then_pushed()
        self.read_unnamed()
        self.reread_unanswered(2)
        self.assertEqual(self.watch(), [f"#5 posted: COMMENT at {fix[:12]}"])
        record = json.loads(pr_review.record_path(self.board, "owner/demo", 5, fix)
                            .read_text(encoding="utf-8"))
        self.assertEqual([(r["state"], "does not name" in r["why"])
                          for r in record["earlier_reads"]], [("done", True)] * 2)
        self.assertEqual([p["event"] for p in self.fake.posted], ["REQUEST_CHANGES", "COMMENT"])

    def test_a_read_that_approves_is_not_read_again(self):
        fix = self.requested_then_pushed()
        self.read([self.FIXED])
        self.assertEqual(self.watch(), [f"#5 posted: APPROVE at {fix[:12]}"])

    def test_one_inbox_line_names_a_comment_over_a_standing_request_changes(self):
        sent = self.sent_lines()
        fix = self.requested_then_pushed()
        self.read_unnamed()
        self.reread_unanswered(2)
        self.assertEqual(self.watch(), [f"#5 posted: COMMENT at {fix[:12]}"])
        line, = self.watch()
        wanted = (f"#5 {fix[:8]} | a COMMENT stands at this head and the REQUEST_CHANGES at "
                  f"{self.head[:8]} still blocks the merge")
        self.assertEqual(line, f"#5 reviewed: COMMENT at {fix[:12]}; noted: {wanted}")
        self.assertEqual(self.told(sent), [wanted])
        self.assertEqual(self.watch(), [f"#5 reviewed: COMMENT at {fix[:12]}"])
        self.assertEqual(len(self.told(sent)), 1)

    def test_an_unsent_inbox_line_is_tried_again_next_pass(self):
        inbox = self.tmp / "havne.inbox.json"
        self.configure(notify={"inbox_file": str(inbox)})
        fix = self.requested_then_pushed()
        self.read_unnamed()
        self.reread_unanswered(2)
        self.watch()
        line, = self.watch()
        self.assertRegex(line, rf"^#5 reviewed: COMMENT at {fix[:12]}; notify: the line for #5 "
                               r".* is unsent, no inbox file at ")
        sent = self.sent_lines()
        line, = self.watch()
        self.assertIn("; noted: #5 ", line)
        self.assertEqual(len(self.told(sent)), 1)

    def test_a_dismissed_request_changes_no_longer_blocks_so_no_line_is_sent(self):
        sent = self.sent_lines()
        fix = self.requested_then_pushed()
        self.read_unnamed()
        self.reread_unanswered(2)
        self.watch()
        path = pr_review.record_path(self.board, "owner/demo", 5, fix)
        record = json.loads(path.read_text(encoding="utf-8"))
        record["review"]["dismissed"] = [{"id": 7, "head": self.head}]
        pr_review._save(path, record)
        self.assertEqual(self.watch(), [f"#5 reviewed: COMMENT at {fix[:12]}"])
        self.assertEqual(self.told(sent), [])

    def test_no_inbox_line_without_a_standing_request_changes_or_for_an_approval(self):
        sent = self.sent_lines()
        self.read_unnamed()
        line, = self.watch()
        self.assertRegex(line, rf"^#5 submitted: full read {TASK} at \w+ of \d+ files left unread or in part$")
        self.answer_unnamed(line.split()[4])
        self.assertEqual(self.watch(), [f"#5 posted: COMMENT at {self.head[:12]}"])
        self.assertEqual(self.watch(), [f"#5 reviewed: COMMENT at {self.head[:12]}"])
        self.assertEqual(sent, [])

    def test_a_later_read_with_no_blocker_dismisses_the_earlier_request_changes_once(self):
        self.fake.threads["pulls/5/reviews"] += [
            {"id": 1000 + n, "user": {"login": "someone"}, "state": "COMMENTED", "body": "x",
             "submitted_at": "2099-01-01T00:00:00Z"} for n in range(100)]
        fix = self.requested_then_pushed()
        replaced = {"event": "REQUEST_CHANGES", "id": 6, "posted_utc": "2026-12-03T00:00:00Z"}
        first = pr_review.record_path(self.board, "owner/demo", 5, self.head)
        first.write_text(json.dumps({**json.loads(first.read_text(encoding="utf-8")),
                                     "earlier": [replaced]}), encoding="utf-8")
        self.fake.threads["pulls/5/reviews"].insert(100, {
            "id": 6, "user": {"login": "reviewer-bot"}, "state": "CHANGES_REQUESTED", "body": "x",
            "submitted_at": "2099-01-01T00:00:00Z"})
        self.read([self.FIXED])
        self.assertEqual(self.watch(), [f"#5 posted: APPROVE at {fix[:12]}"])
        self.fake.dismiss_error = "HTTP 403: Must have admin rights"
        self.assertEqual(self.watch(), [f"#5 reviewed: APPROVE at {fix[:12]} (dismissal failed: "
                                        "gh api PUT pulls/5/reviews/6/dismissals failed: "
                                        "HTTP 403: Must have admin rights)"])
        self.fake.dismiss_error = None
        self.assertEqual(self.watch(), [f"#5 reviewed: APPROVE at {fix[:12]} (dismissed 6, 7)"])
        message = (f"Superseded by review 8 (APPROVE) at {fix[:12]}, a later review that found "
                   "no blocker standing.")
        self.assertEqual(self.fake.dismissed, [(n, {"message": message, "event": "DISMISS"})
                                               for n in (6, 7)])
        self.assertEqual([p["event"] for p in self.fake.posted], ["REQUEST_CHANGES", "APPROVE"])
        listed = self.listings()
        self.assertEqual(self.watch(), [f"#5 reviewed: APPROVE at {fix[:12]}"])
        self.assertEqual(self.listings(), listed)
        record = json.loads(pr_review.record_path(self.board, "owner/demo", 5, fix)
                            .read_text(encoding="utf-8"))
        self.assertEqual([(d["id"], d["head"]) for d in record["review"]["dismissed"]],
                         [(6, self.head), (7, self.head)])

    def test_nothing_is_dismissed_without_a_later_clear_read(self):
        def standing_blocker(fix):
            self.read([blocker(quote="int fixed = 1;", claim="fixed is never read.")])

        def failed_read(fix):
            task_id = self.watch()[0].split()[3]
            self.board.claim(task_id, "lumo")
            for answer in ("nope", [{"verdict": "maybe"}]):
                self.board.submit_result(task_id, "lumo", answer)
            pr_review.review(self.board, "demo", 5, self.gh)

        def unread_file(fix):
            self.read_unnamed()
            self.reread_unanswered(2)

        def another_account(fix):
            self.fake.threads["pulls/5/reviews"][0]["user"]["login"] = "someone"
            self.read([self.FIXED])

        def a_reapproval(fix):
            self.read([self.FIXED, blocker(severity="concern", quote="int fixed = 1;",
                                           claim="fixed is never read.")])
            self.watch()
            self.fake.pull["head"]["sha"] = self.commit_on(fix, "core/a.cpp", "int read = fixed;\n")

        def dismissed_already(fix):
            self.fake.threads["pulls/5/reviews"][0]["state"] = "DISMISSED"
            self.read([self.FIXED])

        for case in (standing_blocker, failed_read, unread_file, another_account, a_reapproval,
                     dismissed_already):
            with self.subTest(case.__name__):
                self.tearDown()
                self.setUp()
                case(self.requested_then_pushed())
                self.watch()
                line, = self.watch()
                self.assertRegex(line, r"^#5 reviewed: (APPROVE|COMMENT|REQUEST_CHANGES) at \w+$")
                self.assertEqual(self.fake.dismissed, [])

    def test_a_request_changes_replaced_at_its_own_head_is_dismissed(self):
        self.read([blocker()])
        self.assertEqual(self.watch(), [f"#5 posted: REQUEST_CHANGES at {self.head[:12]}"])
        pr_review.review(self.board, "demo", 5, self.gh, refuted={0: "count is bounded"})
        self.assertEqual(self.watch(), [f"#5 reviewed: APPROVE at {self.head[:12]} (dismissed 7)"])
        record = json.loads(pr_review.record_path(self.board, "owner/demo", 5, self.head)
                            .read_text(encoding="utf-8"))
        self.assertEqual([(d["id"], d["head"]) for d in record["review"]["dismissed"]],
                         [(7, self.head)])

    def test_a_review_posted_after_the_head_s_own_is_not_dismissed(self):
        fix = self.requested_then_pushed()
        self.read([self.FIXED])
        self.assertEqual(self.watch(), [f"#5 posted: APPROVE at {fix[:12]}"])
        self.fake.pull["head"]["sha"] = self.commit_on(fix, "core/a.cpp", "int later = 2;\n")
        self.read([blocker(quote="int later = 2;", claim="later is never read.")])
        self.assertRegex(self.watch()[0], "^#5 posted: REQUEST_CHANGES at ")
        self.fake.pull["head"]["sha"] = fix
        self.assertEqual(self.watch(), [f"#5 reviewed: APPROVE at {fix[:12]} (dismissed 7)"])
        self.assertEqual([d for d, _ in self.fake.dismissed], [7])


class EscalateTests(PullTestCase):
    """After two REQUEST_CHANGES rounds the next requesting review is a COMMENT
    for the owner, and pr-watch goes on reading every head."""

    def watch(self):
        return pr_watch.watch_once(self.board, "demo", self.gh)

    def round(self, line=None):
        """Pushes the line, when given, answers the read with the blocker
        again, and returns the next pass's line."""
        if line:
            self.fake.pull["head"]["sha"] = self.commit_on(self.fake.pull["head"]["sha"],
                                                           "core/a.cpp", line)
        read, = self.watch()
        self.answer(read.split()[3], [blocker()])
        return self.watch()[0]

    def test_a_third_request_for_changes_goes_to_the_owner_and_holds_nothing(self):
        self.assertRegex(self.round(), "^#5 posted: REQUEST_CHANGES at ")
        self.assertRegex(self.round("int alpha = 1;\n"), "^#5 posted: REQUEST_CHANGES at ")
        line = self.round("int beta = 2;\n")
        head = self.fake.pull["head"]["sha"][:12]
        self.assertEqual(line, f"#5 posted: COMMENT at {head}")
        self.assertIn("Changes were requested at 2 earlier heads of this pull request",
                      self.fake.posted[-1]["body"])
        self.assertIn("the items below go to the owner.", self.fake.posted[-1]["body"])
        self.assertIn("Blockers:", self.fake.posted[-1]["body"])
        self.assertEqual(pr_watch.holds(self.board, "demo"), {})
        self.assertEqual(self.watch(), [f"#5 reviewed: COMMENT at {head}"])
        self.assertEqual(pr_actions.classify(line[3:])[0], pr_actions.AUTHOR)
        self.assertEqual(self.fake.dismissed, [])
        self.assertRegex(self.round("int gamma = 3;\n"), "^#5 posted: REQUEST_CHANGES at ")
        self.assertEqual([p["event"] for p in self.fake.posted],
                         ["REQUEST_CHANGES", "REQUEST_CHANGES", "COMMENT", "REQUEST_CHANGES"])


class ManualMergeTests(PullTestCase):
    """An approved head with every check passed and no auto-merge set is the
    owner's to merge, said on the pass's line and sent once per head."""

    READY = "; ready: manual merge (auto-merge not set)"

    def setUp(self):
        super().setUp()
        self.fake.pull["auto_merge"] = None
        inbox = self.tmp / "havne.inbox.json"
        inbox.write_text(json.dumps({"socket": "pipe", "token": "tok"}), encoding="utf-8")
        self.configure(notify={"inbox_file": str(inbox)})
        pr_notify.sent_path(self.board, "demo").parent.mkdir(parents=True)
        self.sent = []
        self.enterContext(mock.patch.object(pr_notify, "send",
                                            side_effect=lambda a, d: self.sent.append(d)))

    def approve(self):
        read, = pr_watch.watch_once(self.board, "demo", self.gh)
        self.answer(read.split()[3], [blocker(severity="concern")])

    def pass_(self):
        """The pass's line, then the action list's item and the notices sent for it."""
        steps = {}
        line, = pr_watch.watch_once(self.board, "demo", self.gh, steps=steps)
        actions = pr_actions.build(self.board, "demo", steps, [], None,
                                   datetime.now(timezone.utc))
        pr_notify.notify(self.board, "demo", actions)
        return line, actions["items"][0]

    def test_an_approved_green_head_with_no_auto_merge_is_the_owner_s_and_sent_once(self):
        self.approve()
        head = self.head[:12]
        line, item = self.pass_()
        self.assertEqual(line, f"#5 posted: APPROVE at {head}{self.READY}")
        self.assertEqual((item["move"], item["need"]), (pr_actions.OWNER, pr_actions.MERGE_IT))
        again, _ = self.pass_()
        self.assertEqual(again, f"#5 reviewed: APPROVE at {head}{self.READY}")
        self.assertEqual(len(self.sent), 1)
        self.assertIn(pr_notify.MERGE_READY, self.sent[0].decode("utf-8"))
        fix = self.commit_on(self.head, "core/a.cpp", "int fixed = 1;\n")
        self.fake.pull["head"]["sha"] = fix
        line, item = self.pass_()
        self.assertEqual(line, f"#5 reapproved: {fix[:12]} from the approval at {head}{self.READY}")
        self.assertEqual(item["move"], pr_actions.OWNER)
        self.assertEqual(len(self.sent), 2)

    def test_nothing_is_said_or_sent_when_auto_merge_is_set(self):
        self.fake.pull["auto_merge"] = {"merge_method": "merge"}
        self.approve()
        for step in ("posted", "reviewed"):
            line, item = self.pass_()
            self.assertEqual(line, f"#5 {step}: APPROVE at {self.head[:12]}")
            self.assertEqual(item["move"], pr_actions.CHECKS)
        self.assertEqual(self.sent, [])

    def test_a_check_not_passed_leaves_the_approval_unmarked(self):
        self.approve()
        self.pass_()
        with mock.patch.dict(self.fake.status, statuses=PENDING):
            line, item = self.pass_()
        self.assertEqual(line, f"#5 reviewed: APPROVE at {self.head[:12]}")
        self.assertEqual(item["move"], pr_actions.CHECKS)


class EndedPullTests(PullTestCase):

    def watch(self):
        with mock.patch.object(pr_github.GitHub, "pulls", return_value=[]):
            return pr_watch.watch_once(self.board, "demo", self.gh)

    def end(self, merged_at=None, sha=None):
        self.fake.pull.update(state="closed", merged_at=merged_at, merge_commit_sha=sha)

    def second_read(self, caller):
        return self.board.submit("large_diff_read", "demo", self.head, {"base": self.base, "files": [],
                                 "question": "q"}, caller=caller)

    def states(self):
        return {t["task_id"]: t["state"] for t in self.board.list()}

    def test_open_and_claimed_work_of_a_merged_or_closed_pull_request_is_withdrawn(self):
        for how, merged_at, sha, shown in (("merged", "2026-12-10T23:40:41Z", "a" * 40, "a" * 12),
                                           ("closed", None, None, None)):
            with self.subTest(how):
                self.tearDown()
                self.setUp()
                shown = shown or self.head[:12]
                claimed = pr_review.submit(self.board, "demo", 5, self.gh)["task_id"]
                self.board.claim(claimed, "lumo")
                opened = self.second_read("pr-5")
                self.end(merged_at, sha)
                line, = self.watch()
                self.assertRegex(line, rf"^#5 {how} at {shown} \(withdrew {TASK}, {TASK}\)$")
                self.assertEqual(set(self.states().values()), {"withdrawn"})
                self.assertEqual(self.board.peek(opened["task_id"])["withdrawn"]["reason"],
                                 f"#5 {how} at {shown}")
                self.assertEqual(self.watch(), [])

    def test_a_merge_withdraws_every_read_whose_caller_names_the_pull_request(self):
        named = [self.second_read(c)["task_id"] for c in ("pr-5-shadow", "shadow-pr-5", "pr-5")]
        other = [self.second_read(c)["task_id"] for c in ("xpr-5", "pr5", "reviewer")]
        self.end("2026-12-10T23:40:41Z", "a" * 40)
        self.watch()
        states = self.states()
        self.assertEqual({states[i] for i in named}, {"withdrawn"})
        self.assertEqual({states[i] for i in other}, {"open"})

    def age(self, task_id, hours):
        path = self.board.dir / f"{task_id}.json"
        record = json.loads(path.read_text(encoding="utf-8"))
        then = datetime.now(timezone.utc) - timedelta(hours=hours)
        record["created_utc"] = then.strftime("%Y-%m-%dT%H:%M:%SZ")
        path.write_text(json.dumps(record), encoding="utf-8")

    def test_an_open_shadow_copy_older_than_the_project_age_is_withdrawn_with_a_reason(self):
        old = {c: self.second_read(c)["task_id"] for c in ("pr-5-shadow", "shadow-pr-5", "pr-shadow-5")}
        young = self.second_read("shadow-pr-5")["task_id"]
        real = self.second_read("pr-5-reader")["task_id"]
        for task_id in (*old.values(), real):
            self.age(task_id, 7)
        self.age(young, 5)
        self.watch()
        states = self.states()
        self.assertEqual({states[i] for i in old.values()}, {"withdrawn"})
        self.assertEqual((states[young], states[real]), ("open", "open"))
        self.assertIn("unanswered for 360 min", self.board.peek(old["shadow-pr-5"])["withdrawn"]["reason"])

    def test_a_claimed_shadow_copy_is_left_to_its_reader(self):
        copy = self.second_read("shadow-pr-5")["task_id"]
        self.board.claim(copy, "lumo")
        self.age(copy, 7)
        self.watch()
        self.assertEqual(self.states()[copy], "claimed")

    def test_finished_tasks_and_other_posters_are_left_alone(self):
        read = pr_review.submit(self.board, "demo", 5, self.gh)["task_id"]
        self.answer(read, [])
        other = self.second_read("cli")["task_id"]
        self.end()
        self.assertEqual(self.watch(), [])
        self.assertEqual(self.states(), {read: "done", other: "open"})

    def test_a_gh_failure_withdraws_nothing(self):
        read = pr_review.submit(self.board, "demo", 5, self.gh)["task_id"]
        self.end()
        with mock.patch.object(pr_github.GitHub, "pull", side_effect=TaskError("gh api down")):
            self.assertEqual(self.watch(), ["#5 error: gh api down"])
        self.assertEqual(self.states(), {read: "open"})

    def test_a_pull_request_gh_still_calls_open_keeps_its_work(self):
        read = pr_review.submit(self.board, "demo", 5, self.gh)["task_id"]
        self.assertEqual(self.watch(), [])
        self.assertEqual(self.states(), {read: "open"})

    def test_a_read_claimed_after_its_hand_review_is_withdrawn_when_the_head_moves(self):
        read = pr_review.submit(self.board, "demo", 5, self.gh)["task_id"]
        self.board.claim(read, "lumo")
        path = pr_review.record_path(self.board, "owner/demo", 5, self.head)
        record = json.loads(path.read_text(encoding="utf-8"))
        record["review"] = {"event": "APPROVE", "id": 9, "posted_utc": "2026-12-10T22:05:13Z"}
        pr_review._save(path, record)
        self.fake.pull["head"]["sha"] = self.commit_on(self.head, "README.md", "more\n")
        line, = pr_watch.watch_once(self.board, "demo", self.gh)
        self.assertRegex(line, rf"\(withdrew {read}\)$")
        self.assertEqual(self.board.peek(read)["state"], "withdrawn")


if __name__ == "__main__":
    unittest.main()
