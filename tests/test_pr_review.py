"""Tests of pull request reviews from the board (ADR-0013) against a fake gh."""

import clean_env  # noqa: F401  # isort: skip
import itertools
import json
import sys
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

TESTS = Path(__file__).resolve().parent
for p in (TESTS.parent, TESTS):
    if str(p) not in sys.path:
        sys.path.insert(0, str(p))

from tasks import kinds, post_text, pr_github, pr_reapprove, pr_review, pr_rules  # noqa: E402
from tasks.board import TaskError  # noqa: E402
from tasks.pr_review import APPROVE, COMMENT, REQUEST_CHANGES  # noqa: E402
from test_tasks import TEMPLATE, BoardTestCase, _build_project, _git  # noqa: E402

NEW_LINE = "void tick() { if (count < 10) count++; }"
TOKEN = "ghp_test_token_value"
REVIEW_STATES = {APPROVE: "APPROVED", COMMENT: "COMMENTED",
                 REQUEST_CHANGES: "CHANGES_REQUESTED"}


def blocker(**kw):
    out = {"finding": 0, "severity": "blocker", "file": "core/a.cpp", "quote": NEW_LINE,
           "claim": "tick() stops at 10 and nothing reports the dropped ticks.",
           "cause_file": "core/a.cpp", "cause": "int count = 0;"}
    out.update(kw)
    return out


def view(state="done", blockers=(), concerns=(), unverified=(), note="", failure=None,
         unread=()):
    out = {"task_id": "t", "state": state, "commit": "a" * 40,
           "diff": {"base": "b" * 40, "changed_lines": 2, "changed_files": 1}}
    if state == "done":
        out["result"] = {"blockers": list(blockers), "concerns": list(concerns),
                         "unverified": list(unverified), "note": note,
                         "unread": list(unread)}
    if failure:
        out["failure"] = failure
    return out


class FakeGh:
    """Stands in for subprocess.run of gh: answers the pull request and
    records every review posted."""

    def __init__(self, head, base, state="open"):
        self.pull = {"number": 5, "state": state, "draft": False, "head": {"sha": head},
                     "base": {"sha": base}, "labels": [], "auto_merge": {"merge_method": "merge"},
                     "title": "Count ticks",
                     "body": "Counts ticks up to ten."}
        self.commits = [{"sha": head, "commit": {"message": "Count ticks"}}]
        self.status = {"statuses": [{"context": "ci-result", "state": "success"}]}
        self.runs = {"check_runs": []}
        self.workflow_runs = []
        self.jobs = {}
        self.repo = {"allow_merge_commit": True, "allow_rebase_merge": True,
                     "squash_merge_commit_title": "COMMIT_OR_PR_TITLE",
                     "squash_merge_commit_message": "COMMIT_MESSAGES"}
        self.posted, self.envs, self.dismissed, self.paths = [], [], [], []
        self.threads = {"issues/5/comments": [], "pulls/5/comments": [], "pulls/5/reviews": [],
                        "issues/5/timeline": []}
        self.dismiss_error = None
        self.review_threads = []
        self.branch_rules = []
        self.branch = {"protected": False}

    def __call__(self, args, input=None, capture_output=True, env=None, check=False, timeout=None):
        self.envs.append(env)
        self.paths.append(args[-1])
        for part, key in (("/rules/branches/", "branch_rules"), ("/branches/", "branch")):
            if part in args[-1]:
                answer = getattr(self, key)
                if answer is None:
                    return SimpleNamespace(returncode=1, stdout=b"", stderr=b"HTTP 403: Forbidden")
                return SimpleNamespace(returncode=0, stdout=json.dumps(answer).encode(), stderr=b"")
        if args[2] == "graphql" and "reviewThreads" in args[4]:
            return self._threads()
        if args[-1] == "-" and args[3] == "PUT":
            return self._dismiss(int(args[4].split("/")[-2]), json.loads(input.decode("utf-8")))
        if args[-1] == "-":
            body = json.loads(input.decode("utf-8"))
            self.posted.append(body)
            review_id = 6 + len(self.posted)
            self.threads["pulls/5/reviews"].append(
                {"id": review_id, "user": {"login": "reviewer-bot"}, "body": body["body"],
                 "state": REVIEW_STATES[body["event"]], "submitted_at": "2099-02-01T00:00:00Z",
                 "commit_id": body["commit_id"]})
            return SimpleNamespace(returncode=0, stdout=json.dumps({"id": review_id}).encode(),
                                   stderr=b"")
        path = args[-1]
        if path.count("/") == 2:
            if self.repo is None:
                return SimpleNamespace(returncode=1, stdout=b"", stderr=b"HTTP 404: Not Found")
            return SimpleNamespace(returncode=0, stdout=json.dumps(self.repo).encode(), stderr=b"")
        if "/actions/jobs/" in path:
            answer = self.jobs[int(path.rpartition("/")[2])]
            return SimpleNamespace(returncode=0, stdout=json.dumps(answer).encode(), stderr=b"")
        if "/check-runs" in path or "/actions/runs?" in path:
            page = int(path.rpartition("page=")[2])
            key = "check_runs" if "/check-runs" in path else "workflow_runs"
            listed = self.runs["check_runs"] if key == "check_runs" else self.workflow_runs
            answer = {"total_count": self.runs.get("total_count", len(listed)),
                      key: listed[(page - 1) * 100:page * 100]}
            return SimpleNamespace(returncode=0, stdout=json.dumps(answer).encode(), stderr=b"")
        thread = path.partition("?")[0].partition("/demo/")[2]
        if thread in self.threads:
            page = int(path.rpartition("page=")[2])
            answer = self.threads[thread][(page - 1) * 100:page * 100]
            return SimpleNamespace(returncode=0, stdout=json.dumps(answer).encode(), stderr=b"")
        if path.partition("?")[0].endswith("/status"):
            page = int(path.rpartition("page=")[2]) if "page=" in path else 1
            listed = self.status["statuses"]
            answer = {"total_count": len(listed), "statuses": listed[(page - 1) * 100:page * 100]}
            return SimpleNamespace(returncode=0, stdout=json.dumps(answer).encode(), stderr=b"")
        answer = (self.commits if "/commits?" in path else
                  [self.pull] if "pulls?state=open" in path else self.pull)
        return SimpleNamespace(returncode=0, stdout=json.dumps(answer).encode(), stderr=b"")

    def _threads(self):
        if self.review_threads is None:
            return SimpleNamespace(returncode=1, stdout=b"", stderr=b"HTTP 502: Bad Gateway")
        nodes = [{"isResolved": t.get("resolved", False), "path": t.get("path", "core/a.cpp"), "line": t.get("line", 2),
                  "comments": {"nodes": [{"author": {"login": t.get("author", "someone")}, "body": "Why ten?"}]}}
                 for t in self.review_threads]
        answer = {"data": {"repository": {"pullRequest": {"reviewThreads": {
            "pageInfo": {"hasNextPage": False, "endCursor": None}, "nodes": nodes}}}}}
        return SimpleNamespace(returncode=0, stdout=json.dumps(answer).encode(), stderr=b"")

    def _dismiss(self, review_id, body):
        if self.dismiss_error:
            return SimpleNamespace(returncode=1, stdout=b"", stderr=self.dismiss_error.encode())
        self.dismissed.append((review_id, body))
        for review in self.threads["pulls/5/reviews"]:
            review["state"] = "DISMISSED" if review["id"] == review_id else review["state"]
        return SimpleNamespace(returncode=0, stdout=b"{}", stderr=b"")


class RefusedLinesTests(unittest.TestCase):
    QUESTION = "Open for the owner: ADR-0096's gate is a question to the owner."
    HEADING = "## For the owner"

    def test_entries_match_from_a_word_start_or_only_at_a_line_start(self):
        rows = [
            ("plain entry hits the question", "For the owner", self.QUESTION, True),
            ("plain entry hits the heading", "For the owner", self.HEADING, True),
            ("anchored entry skips the question", "^For the owner", self.QUESTION, False),
            ("anchored entry hits the heading", "^For the owner", self.HEADING, True),
            ("anchored entry hits a bare line", "^for the OWNER", "For the owner: ok", True),
            ("anchored entry hits an indented line", "^For the owner", "  For the owner", True),
            ("anchored entry skips mid-line text", "^For the owner", "Note: For the owner", False),
            ("a lone caret refuses nothing", "^", self.QUESTION, False),
            ("a word entry skips the same letters inside a word", "Generated with",
             "The JSON file was regenerated with its script.", False),
            ("a word entry skips a digit before it", "Generated with", "Run 2generated with x", False),
            ("a word entry hits a line's start", "Generated with", "Generated with a tool", True),
            ("a word entry hits after a space", "Generated with",
             "The table was generated with scripts/x.py", True),
            ("a word entry hits after an emoji", "Generated with", "\U0001F916 Generated with a tool", True),
            ("a word entry hits after a bracket", "Generated with", "[Generated with a tool]", True),
            ("a word entry hits after a later start", "Generated with",
             "regenerated with x, then generated with y", True),
            ("a trailer entry hits a trailer line", "Co-Authored-" "By",
             "Co-Authored-" "By: A Tool <a@example.com>", True),
            ("a narrower entry skips the script line", "Generated with [",
             "The table was generated with scripts/x.py", False),
            ("a narrower entry hits the footer", "Generated with [",
             "\U0001F916 Generated with [a tool](https://example.com)", True),
            ("an entry starting with a symbol hits inside a word", "[bot]", "dependabot[bot] wrote it", True),
        ]
        for name, entry, line, hit in rows:
            with self.subTest(name):
                got = pr_review.refused_lines([("body", f"intro\n{line}")], [entry])
                self.assertEqual(got, [("body line 2", line.strip())] if hit else [])


class DecideTests(unittest.TestCase):

    def test_the_event_comes_from_the_checked_result_alone(self):
        unverified = [{"finding": 1, "why": "the quote is not in core/a.cpp"}]
        cases = [
            ("unanswered", view(state="claimed"), None),
            ("failed", view(state="failed", failure="no item had the answer's shape"), COMMENT),
            ("a blocker", view(blockers=[blocker()], concerns=[blocker()]), REQUEST_CHANGES),
            ("an unverified item", view(concerns=[blocker()], unverified=unverified), COMMENT),
            ("no items and no note", view(), COMMENT),
            ("concerns only", view(concerns=[blocker(severity="concern")]), APPROVE),
            ("no items with a note", view(note="Read the whole diff."), APPROVE),
            ("a changed file left unnamed", view(note="Read it.", unread=["core/a.cpp"]), COMMENT),
            ("an unverified item confirmed", view(note="Read it.", unverified=unverified), APPROVE,
             [1]),
            ("another item confirmed", view(note="Read it.", unverified=unverified), COMMENT, [2]),
        ]
        for name, v, event, *confirmed in cases:
            with self.subTest(name):
                self.assertEqual(pr_review.decide(v, *confirmed)[0], event)

    def test_the_body_cites_each_blocker_with_its_line_and_quote(self):
        text = "int count = 0;\n" + NEW_LINE + "\n"
        concern = blocker(severity="concern", claim="Ask @someone whether 10 is right.")
        v = view(blockers=[blocker()], concerns=[concern])
        body = pr_review.render(v, REQUEST_CHANGES, "", lambda f: text)
        self.assertIn("- `core/a.cpp:2`: tick() stops at 10", body)
        self.assertIn("  ```\n  " + NEW_LINE + "\n  ```", body)
        self.assertIn("  ```\n  Ask @someone whether 10 is right.\n  ```", body)
        self.assertEqual(body.count(NEW_LINE), 1)
        approve = pr_review.render(view(note="Read it."), APPROVE, "", lambda f: None)
        self.assertTrue(approve.endswith("No defects found."))


def _build_moved_on(tmp: Path):
    base, head = _build_project(tmp)
    root = tmp / "proj"
    (root / "NOTES.md").write_text("main moved on\n", encoding="utf-8")
    _git(root, "add", "NOTES.md")
    _git(root, "commit", "-q", "-m", "main moves on")
    return base, head, _git(root, "rev-parse", "HEAD")


class PullTestCase(BoardTestCase):
    """A project with a github repository, main moved on past the base, and a fake gh."""
    FIXTURE = ("moved on", _build_moved_on)

    def setUp(self):
        super().setUp()
        data = json.loads(self.projects.read_text(encoding="utf-8"))
        data["projects"]["demo"]["github"] = "owner/demo"
        data["projects"]["demo"]["hand_check_blockers"] = False
        self.projects.write_text(json.dumps(data), encoding="utf-8")
        self.main_tip = TEMPLATE["moved on"][1][2]
        self.fake = FakeGh(self.head, self.main_tip)
        self.gh = pr_github.GitHub("owner/demo", token=TOKEN, run=self.fake)

    def answer(self, task_id, items, note="Read core/a.cpp (full)."):
        self.board.claim(task_id, "lumo")
        self.board.submit_result(task_id, "lumo", items, note)

    def configure(self, **fields):
        data = json.loads(self.projects.read_text(encoding="utf-8"))
        data["projects"]["demo"].update(fields)
        self.projects.write_text(json.dumps(data), encoding="utf-8")

    def commit_on(self, start, path, line):
        root = self.tmp / "proj"
        _git(root, "checkout", "-q", "-B", "fix", start)
        target = root / path
        target.write_text(target.read_text(encoding="utf-8") + line, encoding="utf-8")
        _git(root, "commit", "-qam", "a fix")
        return _git(root, "rev-parse", "HEAD")

    def pad(self) -> None:
        """Three more lines in the pull request, so a two-line edit is under half of it and reads as a delta."""
        self.head = self.fake.pull["head"]["sha"] = self.commit_on(self.head, "core/a.cpp",
                                                                   "int f = 1;\nint g = 2;\nint h = 3;\n")

    def fix_on(self, start):
        """A commit after start that rewrites the line blocker() quotes as `int fixed = 1;`, so a `fixed` answer quoting it is true."""
        root = self.tmp / "proj"
        _git(root, "checkout", "-q", "-B", "fix", start)
        target = root / "core" / "a.cpp"
        target.write_text(target.read_text(encoding="utf-8").replace(NEW_LINE, "int fixed = 1;"), encoding="utf-8")
        _git(root, "commit", "-qam", "a fix")
        return _git(root, "rev-parse", "HEAD")

    def unchecked_out(self, parent):
        """A commit after parent, with its tree, that no checkout is at."""
        return _git(self.tmp / "proj", "commit-tree", f"{parent}^{{tree}}", "-p", parent,
                    "-m", "a push")


class FlowTests(PullTestCase):

    def test_submit_reads_from_the_merge_base_with_no_author_text(self):
        rec = pr_review.submit(self.board, "demo", 5, self.gh)
        task = self.record(rec["task_id"])
        self.assertEqual((task["commit"], task["payload"]["base"]), (self.head, self.base))
        self.assertEqual(task["payload"]["question"], pr_review.QUESTION.format(n=5))
        self.assertEqual(task["diff"]["changed_files"], 1)
        self.assertEqual(self.fake.posted, [])
        with self.assertRaisesRegex(TaskError, "already has a read"):
            pr_review.submit(self.board, "demo", 5, self.gh)

    def test_review_waits_for_the_answer_then_posts_once_at_the_head(self):
        rec = pr_review.submit(self.board, "demo", 5, self.gh)
        self.assertEqual(pr_review.review(self.board, "demo", 5, self.gh)["state"], "open")
        self.assertEqual(self.fake.posted, [])
        self.answer(rec["task_id"], [blocker()])
        out = pr_review.review(self.board, "demo", 5, self.gh)
        self.assertEqual(out["review"]["event"], REQUEST_CHANGES)
        self.assertEqual(len(self.fake.posted), 1)
        self.assertEqual(self.fake.posted[0]["commit_id"], self.head)
        self.assertIn("core/a.cpp:2", self.fake.posted[0]["body"])
        pr_review.review(self.board, "demo", 5, self.gh)
        self.assertEqual(len(self.fake.posted), 1)

    def test_an_unverified_concern_is_a_follow_up_row_and_an_unread_blocker_quote_holds(self):
        self.fake.pull["labels"] = [{"name": "safety"}]
        rec = pr_review.submit(self.board, "demo", 5, self.gh)
        missing = blocker(quote="tick(42);", claim="tick() is never called.")
        self.answer(rec["task_id"], [missing])
        self.board.submit_result(rec["task_id"], "lumo", [missing], "Read core/a.cpp (full).")
        out = pr_review.review(self.board, "demo", 5, self.gh)
        self.assertEqual((out["review"]["event"], out["review"]["followups"]), (COMMENT, []))
        self.assertIn("Not every quote could be checked against the code, so this is not an approval.",
                      out["review"]["body"])
        self.assertIn("Blockers whose quote the board could not read at this head (each holds this review):"
                      "\n\n- `core/a.cpp`: tick() is never called. (the quote is not in core/a.cpp at ",
                      out["review"]["body"])
        self.assertEqual([(s["severity"], s["claim"]) for s in out["standing"]],
                         [("blocker", "tick() is never called.")])
        self.fake.pull["head"]["sha"] = self.head = self.commit_on(self.head, "core/a.cpp", "int f = 1;\n")
        rec = pr_review.submit(self.board, "demo", 5, self.gh)
        missing = dict(missing, severity="concern")
        self.answer(rec["task_id"], [missing])
        self.board.submit_result(rec["task_id"], "lumo", [missing], "Read core/a.cpp (full).")
        self.assertEqual([f["claim"] for f in rec["earlier_findings"]], ["tick() is never called."])
        out = pr_review.review(self.board, "demo", 5, self.gh)
        self.assertEqual((out["review"]["event"], [(s["severity"], s["claim"]) for s in out["standing"]]),
                         (REQUEST_CHANGES, [("blocker", "tick() is never called.")]))
        self.assertEqual([(f["finding"], f["why"][:11]) for f in out["review"]["followups"]],
                         [(0, "unverified:")])
        self.assertIn("Follow-ups (these do not hold this review):\n\n- `core/a.cpp`: tick() is "
                      "never called. (unverified: ", out["review"]["body"])
        rows = pr_rules.followups_path(self.board, "owner/demo").read_text(encoding="utf-8")
        self.assertEqual([json.loads(r)["claim"] for r in rows.splitlines()],
                         ["tick() is never called."])

    def test_a_later_review_lists_only_the_follow_ups_the_last_review_did_not(self):
        seen = blocker(severity="concern", quote="tick(42);", claim="tick() is never called.")
        fresh = blocker(finding=1, severity="concern", quote="tock(7);", claim="tock() is never called.")
        rec = pr_review.submit(self.board, "demo", 5, self.gh)
        self.answer(rec["task_id"], [seen])
        self.board.submit_result(rec["task_id"], "lumo", [seen], "Read core/a.cpp (full).")
        pr_review.review(self.board, "demo", 5, self.gh)
        self.fake.pull["head"]["sha"] = self.commit_on(self.head, "core/a.cpp", "int f = 1;\n")
        rec = pr_review.submit(self.board, "demo", 5, self.gh)
        self.answer(rec["task_id"], [seen, fresh])
        self.board.submit_result(rec["task_id"], "lumo", [seen, fresh], "Read core/a.cpp (full).")
        out = pr_review.review(self.board, "demo", 5, self.gh)
        body = out["review"]["body"]
        self.assertEqual([f["claim"] for f in out["review"]["followups"]],
                         [seen["claim"], fresh["claim"]])
        self.assertIn("tock() is never called.", body)
        self.assertNotIn("tick() is never called.", body)
        self.assertIn("Follow-ups found again from the last review: 1, listed at "
                      "https://github.com/owner/demo/pull/5#pullrequestreview-7", body)

    def test_a_comment_reason_lowers_an_approval_and_never_raises_an_event(self):
        clean = blocker(severity="concern", claim="a() returns 1 where 2 is meant.")
        cases = [(clean, COMMENT), (blocker(), REQUEST_CHANGES)]
        for number, (item, event) in enumerate(cases, start=5):
            with self.subTest(event):
                rec = pr_review.submit(self.board, "demo", number, self.gh)
                self.answer(rec["task_id"], [item])
                with self.assertRaisesRegex(TaskError, "needs the reason"):
                    pr_review.review(self.board, "demo", number, self.gh, comment=" ")
                out = pr_review.review(self.board, "demo", number, self.gh,
                                       comment="the coverage path is wrong")
                self.assertEqual(out["review"]["event"], event)
                self.assertIn("Not an approval: the coverage path is wrong",
                              out["review"]["body"])
        self.assertEqual(len(self.fake.posted), 2)

    def test_a_safety_or_abi_concern_holds_nothing_and_only_a_blocker_requests_changes(self):
        concern = blocker(severity="concern", claim="a() returns 1 where 2 is meant.")
        full, part = "Read core/a.cpp (full).", "Read core/a.cpp (part)."
        cases = [("safety", [concern], full, APPROVE, None, None),
                 ("abi", [concern], full, APPROVE, None, None),
                 ("safety", [blocker()], full, REQUEST_CHANGES, None, None),
                 ("docs", [concern], full, APPROVE, None, None),
                 ("safety", [], part, COMMENT, ["core/a.cpp"], None),
                 ("safety", [concern], part, COMMENT, ["core/a.cpp"], None),
                 ("abi", [], full, APPROVE, None, None), ("docs", [], part, APPROVE, None, None)]
        for number, (label, items, note, event, in_part, owner) in enumerate(cases, start=5):
            with self.subTest(f"{label} {len(items)} {note}"):
                self.fake.pull["labels"] = [{"name": label}]
                rec = pr_review.submit(self.board, "demo", number, self.gh)
                self.answer(rec["task_id"], items, note)
                out = pr_review.review(self.board, "demo", number, self.gh)
                self.assertEqual((out["review"]["event"], out["review"].get("read_in_part"),
                                  out["review"].get("for_owner")), (event, in_part, owner))
                if items and items[0]["severity"] == "concern" and in_part is None:
                    self.assertEqual([f["why"] for f in out["review"]["followups"]], [pr_rules.NO_HOLD])
        self.assertIn("Follow-ups (these do not hold this review):", self.fake.posted[0]["body"])
        self.assertIn("labeled safety, so it is approved only from a read of every changed file "
                      "in full; the read shows core/a.cpp in part", self.fake.posted[5]["body"])

    def test_a_safety_pull_request_s_concerns_are_follow_ups_and_its_approval_stands(self):
        concerns = [blocker(severity="concern", claim="tick() drops a tick at 10."),
                    blocker(finding=1, severity="concern", claim="tick() never resets count.")]
        self.fake.pull["labels"] = [{"name": "safety"}]
        rec = pr_review.submit(self.board, "demo", 5, self.gh)
        self.answer(rec["task_id"], concerns, "Read core/a.cpp (full).")
        out = pr_review.review(self.board, "demo", 5, self.gh)
        self.assertEqual((out["review"]["event"], out["review"].get("for_owner"), out["standing"]),
                         (APPROVE, None, []))
        self.assertEqual([(f["claim"], f["why"]) for f in out["review"]["followups"]],
                         [(c["claim"], pr_rules.NO_HOLD) for c in concerns])
        self.assertNotIn("Concerns:", out["review"]["body"])
        with self.assertRaisesRegex(TaskError, "already has a APPROVE review"):
            pr_review.review(self.board, "demo", 5, self.gh, refuted={0: "the cap is the spec"})
        self.assertEqual(len(self.fake.posted), 1)

    def test_a_blocker_refuted_by_hand_lifts_the_request_changes_and_stays_refuted(self):
        items = [blocker(), blocker(finding=1, claim="tick() skips the reset."),
                 blocker(finding=2, severity="concern", claim="tick() drops a tick at 10.")]
        self.fake.pull["labels"] = [{"name": "safety"}]
        rec = pr_review.submit(self.board, "demo", 5, self.gh)
        self.answer(rec["task_id"], items)
        self.assertEqual(pr_review.review(self.board, "demo", 5, self.gh)["review"]["event"],
                         REQUEST_CHANGES)
        with self.assertRaisesRegex(TaskError, "leave this review a REQUEST_CHANGES"):
            pr_review.review(self.board, "demo", 5, self.gh, refuted={0: "the cap is the spec"})
        out = pr_review.review(self.board, "demo", 5, self.gh,
                               refuted={0: "the cap is the spec", 1: "reset() runs per drive"})
        self.assertEqual((out["review"]["event"], out["review"].get("for_owner"), out["standing"]),
                         (APPROVE, None, []))
        self.assertEqual([f["claim"] for f in out["review"]["followups"]], [items[2]["claim"]])
        self.assertIn("Blockers refuted by hand at this head:\n\n- `core/a.cpp:2`: tick() stops "
                      "at 10 and nothing reports the dropped ticks. Refuted: the cap is the spec",
                      out["review"]["body"])
        self.assertNotIn("Blockers:", out["review"]["body"])
        self.assertEqual([(r["finding"], r["how"]) for r in out["review"]["refuted"]],
                         [(0, "the cap is the spec"), (1, "reset() runs per drive")])

    def test_the_full_read_rule_holds_after_a_refutation(self):
        self.fake.pull["labels"] = [{"name": "abi"}]
        rec = pr_review.submit(self.board, "demo", 5, self.gh)
        self.answer(rec["task_id"], [blocker()], "Read core/a.cpp (part).")
        self.assertEqual(pr_review.review(self.board, "demo", 5, self.gh)["review"]["event"],
                         REQUEST_CHANGES)
        out = pr_review.review(self.board, "demo", 5, self.gh, refuted={0: "checked by hand"})
        self.assertEqual((out["review"]["event"], out["review"]["read_in_part"]),
                         (COMMENT, ["core/a.cpp"]))

    def part_read(self, items=()):
        """A safety pull request changing core/a.cpp and README.md, read with both in part."""
        self.fake.pull["labels"] = [{"name": "safety"}]
        self.fake.pull["head"]["sha"] = self.commit_on(self.head, "README.md", "pr line\n")
        rec = pr_review.submit(self.board, "demo", 5, self.gh)
        self.answer(rec["task_id"], list(items), "Read core/a.cpp (part), README.md (part).")
        return rec

    def test_a_full_read_by_hand_of_every_file_read_in_part_lifts_the_comment_until_a_push(self):
        self.part_read()
        self.assertEqual(pr_review.review(self.board, "demo", 5, self.gh)["review"]["event"],
                         COMMENT)
        out = pr_review.review(self.board, "demo", 5, self.gh,
                               read_by_hand=(["all"], "read both files whole at the head"))
        self.assertEqual(out["review"]["event"], APPROVE)
        self.assertEqual(out["review"]["read_by_hand"],
                         {"files": ["README.md", "core/a.cpp"],
                          "how": "read both files whole at the head"})
        self.assertIn("Read in full by hand at this head, with nothing found: README.md, "
                      "core/a.cpp. How: read both files whole at the head", out["review"]["body"])
        self.fake.pull["head"]["sha"] = self.commit_on("fix", "README.md", "a push\n")
        rec = pr_review.submit(self.board, "demo", 5, self.gh)
        self.answer(rec["task_id"], [], "Read core/a.cpp (part), README.md (part).")
        out = pr_review.review(self.board, "demo", 5, self.gh)
        self.assertEqual((out["review"]["event"], out["review"].get("read_by_hand")),
                         (COMMENT, None))

    def test_a_full_read_by_hand_of_some_files_read_in_part_lifts_nothing(self):
        self.part_read()
        refusals = [(["core/a.cpp"], "whole file", "the read shows README.md, core/a.cpp in part"),
                    (["NOTES.md"], "whole file", "outside the read's diff: NOTES.md"),
                    (["all"], " ", "needs --how")]
        for files, how, why in refusals:
            with self.subTest(why), self.assertRaisesRegex(TaskError, why):
                pr_review.review(self.board, "demo", 5, self.gh, read_by_hand=(files, how))
        self.assertEqual(self.fake.posted, [])

    def test_a_full_read_by_hand_approves_past_a_concern(self):
        self.part_read([blocker(severity="concern", claim="tick() drops a tick at 10.")])
        out = pr_review.review(self.board, "demo", 5, self.gh,
                               read_by_hand=(["all"], "read both files whole"))
        self.assertEqual((out["review"]["event"], [f["why"] for f in out["review"]["followups"]]),
                         (APPROVE, [pr_rules.NO_HOLD]))

    def test_a_hand_read_of_every_unnamed_file_lifts_that_comment_on_any_pull_request(self):
        cases = [([], [], ["README.md"], None),
                 (["safety"], [], ["all"], None),
                 ([], [], ["core/a.cpp"], "a COMMENT: .*does not name these changed files as "
                                          "read: README.md"),
                 (["abi"], [], ["README.md"], "a COMMENT: .*core/a.cpp in part"),
                 ([], [blocker()], ["README.md"], "leaves this review a REQUEST_CHANGES")]
        for i, (labels, items, files, refused) in enumerate(cases):
            with self.subTest(labels=labels, files=files, refused=refused):
                self.fake.pull["labels"] = [{"name": name} for name in labels]
                self.fake.pull["head"]["sha"] = self.commit_on(self.head, "README.md",
                                                               f"pr line {i}\n")
                rec = pr_review.submit(self.board, "demo", 5, self.gh)
                note = f"Read core/a.cpp ({'part' if labels == ['abi'] else 'full'})."
                self.answer(rec["task_id"], items, note)
                self.board.submit_result(rec["task_id"], "lumo", items, note)
                posted = len(self.fake.posted)
                if refused:
                    with self.assertRaisesRegex(TaskError, refused):
                        pr_review.review(self.board, "demo", 5, self.gh,
                                         read_by_hand=(files, "read it whole at the head"))
                    self.assertEqual(len(self.fake.posted), posted)
                    continue
                out = pr_review.review(self.board, "demo", 5, self.gh,
                                       read_by_hand=(files, "read it whole at the head"))
                self.assertEqual(out["review"]["event"], APPROVE)
                self.assertIn("Read in full by hand at this head, with nothing found: "
                              "README.md", out["review"]["body"])

    def test_a_concern_confirmed_by_hand_is_a_follow_up_and_a_safety_pull_request_approves(self):
        self.fake.pull["labels"] = [{"name": "safety"}]
        rec = pr_review.submit(self.board, "demo", 5, self.gh)
        missing = blocker(severity="concern", quote="tick(42);")
        self.answer(rec["task_id"], [missing])
        self.board.submit_result(rec["task_id"], "lumo", [missing], "Read core/a.cpp (full).")
        out = pr_review.review(self.board, "demo", 5, self.gh, confirmed={0: "read it"})
        self.assertEqual((out["review"]["event"], out["review"].get("for_owner"),
                          [f["why"] for f in out["review"]["followups"]]),
                         (APPROVE, None, [pr_rules.NO_HOLD]))

    def test_a_failing_status_past_the_first_page_is_not_green(self):
        passing = [{"context": f"ci-{n}", "state": "success"} for n in range(100)]
        late = {"context": "ci-late", "state": "failure"}
        with mock.patch.dict(self.fake.status, statuses=[*passing, late]):
            got = self.gh.checks(self.head)
        self.assertFalse(got.green)
        self.assertEqual(got.failed, ["ci-late=failure"])
        rec = pr_review.submit(self.board, "demo", 5, self.gh)
        self.answer(rec["task_id"], [blocker(severity="concern")])
        with mock.patch.dict(self.fake.status, statuses=[*passing, late]), \
                self.assertRaisesRegex(pr_github.NotGreen, "failed ci-late=failure"):
            pr_review.review(self.board, "demo", 5, self.gh, require_checks=True)

    def test_an_unverified_blocker_cannot_be_confirmed_by_hand(self):
        rec = pr_review.submit(self.board, "demo", 5, self.gh)
        missing = blocker(quote="tick(42);")
        self.answer(rec["task_id"], [missing])
        self.board.submit_result(rec["task_id"], "lumo", [missing], "Read core/a.cpp (full).")
        with self.assertRaisesRegex(TaskError, "sent as a blocker"):
            pr_review.review(self.board, "demo", 5, self.gh, confirmed={0: "read it"})
        self.assertEqual(self.fake.posted, [])

    def test_require_checks_holds_an_approval_until_every_check_passed(self):
        ci = [("none ran", []), ("passed: 1 pending$", [{"context": "ci", "state": "pending"}]),
              ("failed ci=failure$", [{"context": "ci", "state": "failure"}])]
        rec = pr_review.submit(self.board, "demo", 5, self.gh)
        self.answer(rec["task_id"], [blocker(severity="concern")])
        for message, statuses in ci:
            with self.subTest(message), mock.patch.dict(self.fake.status, statuses=statuses), \
                    self.assertRaisesRegex(pr_github.NotGreen, message):
                pr_review.review(self.board, "demo", 5, self.gh, require_checks=True)
        rec = pr_review.submit(self.board, "demo", 6, self.gh)
        self.answer(rec["task_id"], [blocker()])
        with mock.patch.dict(self.fake.status, statuses=ci[1][1]):
            out = pr_review.review(self.board, "demo", 6, self.gh, require_checks=True)
        self.assertEqual(out["review"]["event"], REQUEST_CHANGES)
        out = pr_review.review(self.board, "demo", 5, self.gh, require_checks=True)
        self.assertEqual((out["review"]["event"], out["worker"]), (APPROVE, "lumo"))
        self.assertIn("in 1 files, read by `lumo`.\n\nEvery check at this head passed "
                      "(1 check).", out["review"]["body"])
        self.assertEqual(len(self.fake.posted), 2)

    def test_a_cancel_before_any_runner_is_excused_only_where_configured(self):
        def run(name, id_):
            return {"id": id_, "name": name, "status": "completed", "conclusion": "cancelled",
                    "app": {"slug": "github-actions"}}
        self.fake.status["statuses"][0]["context"] = "CI-result"
        self.fake.runs["check_runs"] = [run("ios-build / build", 1), run("linux / build", 2)]
        self.fake.jobs = {1: {"runner_name": "", "steps": []},
                          2: {"runner_name": "", "steps": []}}
        cases = [((), ["ios-build / build=cancelled", "linux / build=cancelled"], []),
                 (("macos-", "ios-"), ["linux / build=cancelled"], ["ios-build / build"])]
        for prefixes, failed, excused in cases:
            with self.subTest(prefixes):
                got = self.gh.checks(self.head, prefixes)
                self.assertEqual((got.failed, got.excused), (failed, excused))
        self.fake.runs["check_runs"].pop()
        self.fake.jobs[1] = {"runner_name": "mac-7", "steps": []}
        self.assertEqual(self.gh.checks(self.head, ("ios-",)).failed,
                         ["ios-build / build=cancelled"])
        self.fake.jobs[1] = {"runner_name": "", "steps": []}
        self.configure(unrun_cancels=["ios-"])
        rec = pr_review.submit(self.board, "demo", 5, self.gh)
        self.answer(rec["task_id"], [blocker(severity="concern")])
        out = pr_review.review(self.board, "demo", 5, self.gh, require_checks=True)
        self.assertIn("Every check at this head passed (1 check), apart from "
                      "ios-build / build, canceled before a runner took it.",
                      out["review"]["body"])

    def test_the_newest_run_of_each_workflow_and_name_decides(self):
        def run(id_, started, conclusion, status="completed", name="ci-result", suite=None):
            return {"id": id_, "name": name, "status": status, "conclusion": conclusion,
                    "started_at": started, "app": {"slug": "github-actions"},
                    "check_suite": {"id": suite or 10}}
        self.fake.workflow_runs = [{"id": 1, "check_suite_id": 10, "workflow_id": 1,
                                    "status": "completed", "conclusion": "success"},
                                   {"id": 2, "check_suite_id": 21, "workflow_id": 2,
                                    "status": "completed", "conclusion": "success"}]
        old, new = "2026-12-03T10:00:00Z", "2026-12-03T11:00:00Z"
        cases = [("an old failure, rerun green", [run(1, old, "failure"), run(2, new, "success")],
                  ([], [], ["ci-result=success"])),
                 ("an old success, rerun red", [run(2, new, "failure"), run(1, old, "success")],
                  (["ci-result=failure"], [], [])),
                 ("a newer pending run", [run(1, old, "success"), run(2, None, None, "queued")],
                  ([], ["ci-result=queued"], [])),
                 ("the same start, the higher id", [run(3, old, "success"), run(9, old, "failure")],
                  (["ci-result=failure"], [], [])),
                 ("other names stay", [run(1, old, "failure", name="lint"), run(2, new, "success")],
                  (["lint=failure"], [], ["ci-result=success"])),
                 ("the same name in another workflow",
                  [run(1, old, "failure", suite=21), run(2, new, "success")],
                  (["ci-result=failure"], [], ["ci-result=success"])),
                 ("suites no workflow run names",
                  [run(1, old, "failure", suite=98), run(2, new, "success", suite=99)],
                  (["ci-result=failure"], [], ["ci-result=success"]))]
        self.fake.status["statuses"] = []
        for name, runs, (failed, pending, passed) in cases:
            with self.subTest(name), mock.patch.dict(self.fake.runs, check_runs=runs):
                got = self.gh.checks(self.head)
                self.assertEqual((got.failed, got.pending, got.passed), (failed, pending, passed))

    def test_only_the_newest_run_of_each_workflow_counts(self):
        def check(name, suite, conclusion):
            return {"id": len(name) + suite, "name": name, "status": "completed",
                    "conclusion": conclusion, "started_at": "2026-12-03T10:00:05Z",
                    "app": {"slug": "github-actions"}, "check_suite": {"id": suite}}

        def flow(id_, suite, created, conclusion, status="completed", attempt=1):
            return {"id": id_, "check_suite_id": suite, "workflow_id": 1, "name": "CI",
                    "created_at": created, "run_attempt": attempt, "status": status,
                    "conclusion": conclusion}
        first, second = "2026-12-03T10:00:00Z", "2026-12-03T10:00:01Z"
        placeholder = [check("linux-build (${{ matrix.shard }}/2)", 31, "cancelled"),
                       check("lint", 31, "cancelled")]
        expanded = [check("linux-build (1/2)", 32, "success"),
                    check("linux-build (2/2)", 32, "success"), check("lint", 32, "success")]
        green = ["linux-build (1/2)=success", "linux-build (2/2)=success", "lint=success"]
        cases = [("a canceled run then a newer green one", placeholder + expanded,
                  [flow(49, 31, first, "cancelled"), flow(82, 32, second, "success")],
                  ([], [], green)),
                 ("a green run then a newer canceled one", placeholder + expanded,
                  [flow(49, 31, second, "cancelled"), flow(82, 32, first, "success")],
                  (["linux-build (${{ matrix.shard }}/2)=cancelled", "lint=cancelled"], [], [])),
                 ("the same start, the later attempt", placeholder + expanded,
                  [flow(49, 31, first, "cancelled", attempt=2), flow(82, 32, first, "success")],
                  (["linux-build (${{ matrix.shard }}/2)=cancelled", "lint=cancelled"], [], [])),
                 ("a newer run with no check runs yet", expanded,
                  [flow(82, 32, first, "success"), flow(90, 33, second, None, "queued")],
                  ([], ["workflow CI run 90=queued"], [])),
                 ("a newer run that failed before any job", expanded,
                  [flow(82, 32, first, "success"), flow(90, 33, second, "startup_failure")],
                  (["workflow CI run 90=startup_failure"], [], []))]
        self.fake.status["statuses"] = []
        for name, runs, flows, (failed, pending, passed) in cases:
            with self.subTest(name), mock.patch.dict(self.fake.runs, check_runs=runs), \
                    mock.patch.object(self.fake, "workflow_runs", flows):
                got = self.gh.checks(self.head)
                self.assertEqual((got.failed, got.pending, got.passed), (failed, pending, passed))
                self.assertEqual(got.green, not failed and not pending)

    def test_check_runs_are_read_past_the_first_page(self):
        runs = [{"id": i, "name": f"job {i}", "status": "completed", "conclusion": "success"}
                for i in range(1, 251)]
        runs[230]["conclusion"] = "failure"
        self.fake.status["statuses"] = []
        with mock.patch.dict(self.fake.runs, check_runs=runs):
            got = self.gh.checks(self.head)
        self.assertEqual((got.failed, len(got.passed)), (["job 231=failure"], 249))
        with mock.patch.dict(self.fake.runs, check_runs=runs[:200], total_count=250),                 self.assertRaisesRegex(TaskError, "lists 200 of the 250 check runs"):
            self.gh.checks(self.head)

    def test_a_read_by_a_worker_off_the_list_posts_nothing(self):
        self.configure(workers=["havne-sub-1"])
        rec = pr_review.submit(self.board, "demo", 5, self.gh)
        self.answer(rec["task_id"], [blocker()])
        with self.assertRaisesRegex(TaskError, "read by lumo, not one of demo's workers"):
            pr_review.review(self.board, "demo", 5, self.gh)
        self.assertEqual(self.fake.posted, [])

    def test_submit_makes_a_worktree_for_a_head_with_no_checkout_and_prunes_it(self):
        head = self.unchecked_out(self.head)
        self.fake.pull["head"]["sha"] = head
        with self.assertRaisesRegex(TaskError, "names no worktrees folder"):
            pr_review.submit(self.board, "demo", 5, self.gh)
        self.configure(worktrees="trees")
        rec = pr_review.submit(self.board, "demo", 5, self.gh)
        tree = Path(rec["worktree"])
        self.assertEqual((tree.parent.name, tree.name), ("trees", f"board-pr5-{head[:12]}"))
        self.assertEqual(_git(tree, "rev-parse", "HEAD"), head)
        self.answer(rec["task_id"], [], note="Read core/a.cpp (full).")
        self.assertTrue(tree.is_dir())
        out = pr_review.review(self.board, "demo", 5, self.gh)
        proj = pr_review.github_project(self.board, "demo")
        self.assertEqual(pr_review.prune_worktrees(self.board, proj), [f"removed {tree}"])
        self.assertFalse(tree.exists())
        record = json.loads(pr_review.record_path(self.board, "owner/demo", 5, head)
                            .read_text(encoding="utf-8"))
        self.assertEqual((out["review"]["event"], record["worktree"]), (APPROVE, str(tree)))
        self.assertIn("worktree_removed_utc", record)

    def test_a_worktree_a_claim_made_is_pruned_once_the_review_posts(self):
        self.configure(worktrees="trees")
        rec = pr_review.submit(self.board, "demo", 5, self.gh)
        self.assertNotIn("worktree", rec)
        _git(self.work, "checkout", "-q", "--detach", self.base)
        self.answer(rec["task_id"], [], note="Read core/a.cpp (full).")
        tree = Path(self.board.claim_worktree(rec["task_id"]))
        self.assertEqual((tree.name, _git(tree, "rev-parse", "HEAD")),
                         (f"board-claim-{self.head[:12]}", self.head))
        proj = pr_review.github_project(self.board, "demo")
        self.assertEqual(pr_review.prune_worktrees(self.board, proj), [])
        pr_review.review(self.board, "demo", 5, self.gh)
        self.assertEqual(pr_review.prune_worktrees(self.board, proj), [f"removed {tree}"])
        self.assertFalse(tree.exists())

    def test_a_fresh_read_replaces_a_failed_one_keeping_its_worktree(self):
        head = self.unchecked_out(self.head)
        self.fake.pull["head"]["sha"] = head
        self.configure(worktrees="trees", pair={"sides": [["havne-sub-*"], ["stdio"]],
                                                "paths": ["core/"]})
        rec = pr_review.submit(self.board, "demo", 5, self.gh)
        with self.assertRaisesRegex(TaskError, "is open; only a failed"):
            pr_review.submit(self.board, "demo", 5, self.gh, fresh=True)
        self.board.claim(rec["task_id"], "havne-sub-1")
        for answer in ("nope", [{"verdict": "maybe"}]):
            self.board.submit_result(rec["task_id"], "havne-sub-1", answer)
        new = pr_review.submit(self.board, "demo", 5, self.gh, fresh=True)
        self.assertEqual(new["worktree"], rec["worktree"])
        self.assertEqual(self.board.peek(rec["pair_task"])["state"], "withdrawn")
        self.assertEqual(self.board.peek(new["pair_task"])["state"], "open")
        old, = new["earlier_reads"]
        self.assertEqual({k: old[k] for k in ("task_id", "pair_task", "state", "why")},
                         {"task_id": rec["task_id"], "pair_task": rec["pair_task"],
                          "state": "failed", "why": "no item had the answer's shape"})
        proj = pr_review.github_project(self.board, "demo")
        self.assertEqual(pr_review.prune_worktrees(self.board, proj), [])
        self.assertTrue(Path(rec["worktree"]).is_dir())

    def test_a_later_review_that_is_not_an_approval_stops_a_reapproval(self):
        clock = (f"2026-12-03T00:00:{59 - i:02d}Z" for i in itertools.count())
        self.enterContext(mock.patch.object(pr_review, "_now", side_effect=clock))
        rec = pr_review.submit(self.board, "demo", 5, self.gh)
        self.answer(rec["task_id"], [blocker(severity="concern")])
        pr_review.review(self.board, "demo", 5, self.gh)
        self.fake.pull["head"]["sha"] = self.commit_on(self.head, "core/a.cpp", "int alpha = 1;\n")
        rec = pr_review.submit(self.board, "demo", 5, self.gh)
        self.answer(rec["task_id"], [blocker(quote="int alpha = 1;", claim="alpha is never read.")])
        pr_review.review(self.board, "demo", 5, self.gh)
        self.fake.pull["head"]["sha"] = self.commit_on("fix", "core/a.cpp", "int b = 2;\n")
        with self.assertRaisesRegex(pr_reapprove.NotEligible, "is a REQUEST_CHANGES: run pr-submit"):
            pr_reapprove.reapprove(self.board, "demo", 5, self.gh)

    def test_fix_commits_on_concern_files_alone_are_reapproved(self):
        rec = pr_review.submit(self.board, "demo", 5, self.gh)
        self.answer(rec["task_id"], [blocker(severity="concern")])
        pr_review.review(self.board, "demo", 5, self.gh)
        fix = self.commit_on(self.head, "core/a.cpp", "int fixed = 1;\n")
        self.fake.pull["head"]["sha"] = fix
        pending = [{"name": n, "status": s, "conclusion": None}
                   for n, s in (("build", "queued"), ("test", "in_progress"), ("lint", "queued"))]
        refusals = [("labels", [{"name": "safety"}], "labeled safety"),
                    ("check_runs", pending, "passed: 2 queued, 1 in progress$")]
        for key, value, message in refusals:
            with self.subTest(message), \
                    mock.patch.dict(self.fake.runs if key == "check_runs" else self.fake.pull,
                                    {key: value}), self.assertRaisesRegex(TaskError, message):
                pr_reapprove.reapprove(self.board, "demo", 5, self.gh)
        out = pr_reapprove.reapprove(self.board, "demo", 5, self.gh)
        self.assertEqual((out["review"]["event"], out["reapproved_from"]), (APPROVE, self.head))
        self.assertIn("the 1 commits since the approval at " + self.head[:12]
                      + " change only core/a.cpp", self.fake.posted[-1]["body"])
        with self.assertRaisesRegex(TaskError, "already has a record"):
            pr_reapprove.reapprove(self.board, "demo", 5, self.gh)
        self.fake.pull["head"]["sha"] = self.commit_on(fix, "README.md", "more\n")
        with self.assertRaisesRegex(TaskError, "change files no concern names: README.md"):
            pr_reapprove.reapprove(self.board, "demo", 5, self.gh)
        self.fake.pull["head"]["sha"] = self.main_tip
        with self.assertRaisesRegex(TaskError, "no approval at an earlier head"):
            pr_reapprove.reapprove(self.board, "demo", 5, self.gh)
        self.assertEqual(len(self.fake.posted), 2)

    def test_a_merge_of_main_alone_is_reapproved(self):
        root = self.tmp / "proj"
        pr_head = self.commit_on(self.head, "README.md", "pr line\n")
        self.fake.pull["head"]["sha"] = pr_head
        rec = pr_review.submit(self.board, "demo", 5, self.gh)
        self.answer(rec["task_id"], [blocker(severity="concern")],
                    note="Read core/a.cpp (full) and README.md (full).")
        self.assertEqual(pr_review.review(self.board, "demo", 5, self.gh)["review"]["event"],
                         APPROVE)
        _git(root, "checkout", "-q", "-B", "main2", self.base)
        _git(root, "rm", "-q", "README.md")
        _git(root, "commit", "-qm", "main drops the readme")
        main2 = _git(root, "rev-parse", "HEAD")
        _git(root, "checkout", "-q", "fix")
        _git(root, "rm", "-q", "README.md")
        merged = _git(root, "commit-tree", _git(root, "write-tree"), "-p", pr_head, "-p", main2,
                      "-m", "merge main")
        target = root / "core" / "a.cpp"
        target.write_text(target.read_text(encoding="utf-8") + "int more = 2;\n", encoding="utf-8")
        _git(root, "add", "core/a.cpp")
        changed = _git(root, "commit-tree", _git(root, "write-tree"), "-p", pr_head, "-p", main2,
                       "-m", "merge main and change more")
        self.fake.pull["base"]["sha"] = main2
        self.fake.pull["head"]["sha"] = changed
        with self.assertRaisesRegex(pr_reapprove.Resolution, "resolved conflicts in README.md, "
                                    "core/a.cpp: pr-watch posts the read of its resolution"):
            pr_reapprove.reapprove(self.board, "demo", 5, self.gh)
        self.fake.pull["head"]["sha"] = merged
        out = pr_reapprove.reapprove(self.board, "demo", 5, self.gh)
        self.assertEqual((out["review"]["event"], out["base"]), (APPROVE, main2))
        self.assertIn("byte-identical to the approved one apart from files main deleted "
                      "(README.md)", self.fake.posted[-1]["body"])

    def test_a_new_push_needs_its_own_read(self):
        pr_review.submit(self.board, "demo", 5, self.gh)
        self.fake.pull["head"]["sha"] = self.base
        with self.assertRaisesRegex(TaskError, "no read of #5 at its head"):
            pr_review.review(self.board, "demo", 5, self.gh)

    def test_a_change_over_the_cap_gets_a_comment_and_no_task(self):
        with mock.patch.object(kinds, "MAX_DIFF_LINES", 1):
            rec = pr_review.submit(self.board, "demo", 5, self.gh)
        self.assertIsNone(rec["task_id"])
        self.assertEqual(self.fake.posted[0]["event"], COMMENT)
        self.assertIn("over the review cap", self.fake.posted[0]["body"])
        self.assertEqual(self.board.list(), [])

    def test_fresh_replaces_a_cap_skipped_record_with_a_read_but_not_a_real_review(self):
        with mock.patch.object(kinds, "MAX_DIFF_LINES", 1):
            skipped = pr_review.submit(self.board, "demo", 5, self.gh)
        self.assertIsNone(skipped["task_id"])
        new = pr_review.submit(self.board, "demo", 5, self.gh, fresh=True)
        self.assertIsNotNone(new["task_id"])
        old, = new["earlier_reads"]
        self.assertEqual((old["task_id"], old["state"], old["review"]),
                         (None, "not_reviewed", skipped["review"]))
        self.answer(new["task_id"], [], note="Read core/a.cpp (full).")
        pr_review.review(self.board, "demo", 5, self.gh)
        with self.assertRaisesRegex(TaskError, "already has a review"):
            pr_review.submit(self.board, "demo", 5, self.gh, fresh=True)

    def test_fresh_keeps_a_task_less_approval_record_that_is_not_over_cap(self):
        """A reapprove or armed-approval record has a review and no task, and is no over-cap skip."""
        with mock.patch.object(kinds, "MAX_DIFF_LINES", 1):
            skipped = pr_review.submit(self.board, "demo", 5, self.gh)
        self.assertTrue(skipped["over_cap"])
        path = pr_review.record_path(self.board, skipped["repo"], 5, skipped["head"])
        record = {k: v for k, v in skipped.items() if k != "over_cap"}
        pr_review._save(path, record)
        with self.assertRaisesRegex(TaskError, "already has a review"):
            pr_review.submit(self.board, "demo", 5, self.gh, fresh=True)

    def add_generated(self):
        root = self.tmp / "proj"
        (root / "gen").mkdir(exist_ok=True)
        (root / "gen" / "out.ts").write_text("".join(f"row {i}\n" for i in range(30)), encoding="utf-8")
        _git(root, "add", "gen/out.ts")
        _git(root, "commit", "-qm", "generated output")
        self.head = self.fake.pull["head"]["sha"] = _git(root, "rev-parse", "HEAD")

    def test_a_generated_file_alone_over_the_cap_leaves_the_read_on_the_rest_and_is_named_unread(self):
        self.commit_on(self.head, "core/a.cpp", "int f = 1;\n")
        self.fake.pull["head"]["sha"] = self.head = _git(self.tmp / "proj", "rev-parse", "HEAD")
        self.add_generated()
        self.configure(review={"generated": ["gen/*.ts"]})
        with mock.patch.object(kinds, "MAX_DIFF_LINES", 10):
            rec = pr_review.submit(self.board, "demo", 5, self.gh)
        self.assertIsNotNone(rec["task_id"])
        self.assertEqual(rec["generated_unread"], ["gen/out.ts"])
        task = self.record(rec["task_id"])
        self.assertNotIn("gen/out.ts", json.dumps(task["payload"]) + json.dumps(task.get("diff")))
        self.answer(rec["task_id"], [])
        pr_review.review(self.board, "demo", 5, self.gh)
        self.assertIn("`gen/out.ts`", self.fake.posted[-1]["body"])
        self.assertIn("Not read", self.fake.posted[-1]["body"])

    def test_with_no_generated_setting_the_same_change_is_over_the_cap(self):
        self.add_generated()
        with mock.patch.object(kinds, "MAX_DIFF_LINES", 10):
            rec = pr_review.submit(self.board, "demo", 5, self.gh)
        self.assertIsNone(rec["task_id"])
        self.assertNotIn("generated_unread", rec)
        self.assertIn("over the review cap", self.fake.posted[0]["body"])

    def test_refusals_post_nothing(self):
        pr_review.submit(self.board, "demo", 5, self.gh)
        leaked = view(blockers=[blocker(claim="zanzibar reads the counter.")])
        with mock.patch.object(self.board, "get", return_value=leaked), \
                self.assertRaisesRegex(TaskError, "denylist"):
            pr_review.review(self.board, "demo", 5, self.gh)
        self.fake.pull["state"] = "closed"
        with self.assertRaisesRegex(TaskError, "is closed"):
            pr_review.review(self.board, "demo", 5, self.gh)
        self.assertEqual(self.fake.posted, [])

    def test_a_review_the_prose_rules_hit_is_held_and_a_request_for_changes_posts_fixed_words(self):
        proj = pr_review.github_project(self.board, "demo")
        plain = pr_review._post(self.gh, proj, 5, self.head, COMMENT, "Checked the diff.\n")
        body = "A robust fix.\n```\nrobust()\n```\nThe colour is wrong " + chr(0x2014) + " fix it.\n"
        standing = []
        for event in (COMMENT, REQUEST_CHANGES, APPROVE, REQUEST_CHANGES):
            with self.assertRaises(post_text.TextHeld) as raised:
                pr_review._post(self.gh, proj, 5, self.head, event, body)
            held = raised.exception
            self.assertNotIsInstance(held, TaskError)
            self.assertEqual([(f.line, f.rule) for f in held.findings],
                             [(1, "marketing or generated-prose word"), (5, "em dash")])
            self.assertEqual((bool(held.standing), held.at), (event == REQUEST_CHANGES, ("demo", 5, self.head)))
            standing += [(held.standing["id"], held.standing["body"])] if held.standing else []
        self.assertEqual([b for _, b in standing], [post_text.fixed(5)] * 2)
        self.assertNotEqual(standing[0][0], standing[1][0])
        self.assertEqual((plain["event"], [(p["event"], p["body"]) for p in self.fake.posted]),
                         (COMMENT, [(COMMENT, "Checked the diff.\n")] + [(REQUEST_CHANGES, post_text.fixed(5))] * 2))

    def test_the_token_goes_to_gh_alone_and_is_required(self):
        with mock.patch.dict("os.environ", {"GITHUB_TOKEN": "other"}):
            rec = pr_review.submit(self.board, "demo", 5, self.gh)
        env = self.fake.envs[0]
        self.assertEqual(env["GH_TOKEN"], TOKEN)
        self.assertNotIn("GITHUB_TOKEN", env)
        self.assertNotIn(TOKEN, json.dumps(rec))
        with mock.patch.dict("os.environ", {pr_github.TOKEN_VAR: ""}), \
                self.assertRaisesRegex(TaskError, pr_github.TOKEN_VAR):
            pr_github.GitHub("owner/demo")


if __name__ == "__main__":
    unittest.main()
