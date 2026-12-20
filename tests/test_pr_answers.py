"""Tests of the author's replies in a re-review (ADR-0034): a delta read's replies, and concerns answered with file:line evidence carried to later heads."""

import clean_env  # noqa: F401  # isort: skip
import sys
from pathlib import Path

TESTS = Path(__file__).resolve().parent
for p in (TESTS.parent, TESTS):
    if str(p) not in sys.path:
        sys.path.insert(0, str(p))

from tasks import pr_answers, pr_review, pr_rules, worker_pool  # noqa: E402
from tasks.projects import load_project  # noqa: E402
from test_pr_review import PullTestCase, blocker  # noqa: E402
from test_tasks import _git  # noqa: E402

CONCERN = blocker(severity="concern", claim="tick() drops a tick at 10.")
EVIDENCE = ("- `core/a.cpp:2`: by design, `core/a.cpp:1` starts count at zero.\n"
            "- The rest is fixed in the next push.")


def comment(n: int, body: str, who: str = "dev-a") -> dict:
    return {"id": n, "user": {"login": who}, "created_at": f"2099-01-0{n}T00:00:00Z",
            "body": body}


class DeltaReplyTests(PullTestCase):

    def test_a_delta_read_gets_the_author_s_replies_since_the_last_review_and_answers_carry(self):
        self.fake.pull["user"] = {"login": "dev-a"}
        first = pr_review.submit(self.board, "demo", 5, self.gh)
        self.assertNotIn("replies", self.record(first["task_id"])["payload"])
        self.answer(first["task_id"], [CONCERN], note="Read core/a.cpp (part).")
        pr_review.review(self.board, "demo", 5, self.gh)
        self.fake.threads["issues/5/comments"] += [
            comment(1, EVIDENCE), comment(2, "Looks fine to me.", who="someone-else"),
            comment(3, "Ask zanzibar about the limit.")]
        self.fake.pull["head"]["sha"] = self.commit_on(self.head, "core/a.cpp", "int alpha = 1;\n")
        rec = pr_review.submit(self.board, "demo", 5, self.gh)
        self.assertEqual((rec["read"], rec["replies"], rec["replies_left_out"]),
                         ("delta", ["c1"], 1))
        self.assertEqual([a["how"] for a in rec["answered_before"]],
                         ["reply c1 cites core/a.cpp:1"])
        bundle = self.board.claim(rec["task_id"], "lumo")
        self.assertEqual(bundle["instructions"], pr_rules.kinds.LARGE_DIFF_READ_INSTRUCTIONS)
        text = worker_pool.prompt(bundle, "the diff")
        self.assertIn("=== REPLIES ===\ndev-a at 2099-01-01T00:00:00Z:\n<<<BEGIN DATA ", text)
        self.assertIn("starts count at zero.", text)
        self.board.submit_result(rec["task_id"], "lumo", [CONCERN], "Read core/a.cpp (full).")
        out = pr_review.review(self.board, "demo", 5, self.gh)
        why = f"answered at {self.head[:12]}, unchanged: reply c1 cites core/a.cpp:1"
        self.assertEqual([f["why"] for f in out["review"]["followups"]], [why])


class AnsweredTests(PullTestCase):

    def test_an_answered_concern_rests_only_with_evidence_beside_it_and_its_lines_unchanged(self):
        root = self.tmp / "proj"
        alpha = self.commit_on(self.head, "core/a.cpp", "int alpha = 1;\n")
        _git(root, "checkout", "-q", "-B", "edit", self.head)
        target = root / "core" / "a.cpp"
        target.write_text(target.read_text(encoding="utf-8").replace("count = 0", "count = 1"),
                          encoding="utf-8")
        _git(root, "commit", "-qam", "an edit of the cited line")
        edited = _git(root, "rev-parse", "HEAD")
        proj = load_project("demo", self.projects)
        reviewed = {"head": self.head, "review": {"event": "APPROVE",
                                                  "posted_utc": "2026-12-05T10:00:00Z"},
                    "standing": [{k: CONCERN[k] for k in pr_answers.STANDING_KEYS}]}
        why = f"answered at {self.head[:12]}, unchanged: reply c1 cites core/a.cpp:1"
        cases = [("evidence", EVIDENCE, alpha, "concern", why),
                 ("no evidence", "`core/a.cpp:2` is by design.", alpha, "concern", None),
                 ("evidence in another paragraph", "`core/a.cpp:2` is by design.\n\n"
                  "See core/a.cpp:1.", alpha, "concern", None),
                 ("the cited line changed", EVIDENCE, edited, "concern", None),
                 ("a blocker", EVIDENCE, alpha, "blocker", None)]
        for name, text, head, severity, want in cases:
            with self.subTest(name):
                reply = {"id": "c1", "author": "dev-a", "created_utc": "2026-12-05T11:00:00Z",
                         "text": text}
                record = {"head": head, **pr_answers.answered(proj, [reviewed], [reply], head)}
                key = severity + "s"
                view = {"task_id": "t", "state": "done",
                        "result": {"blockers": [], "concerns": [], "unverified": [],
                                   key: [blocker(severity=severity)]}}
                rows = pr_rules.apply(self.board, proj, record, view, False, set())[1]
                self.assertEqual([f["why"] for f in rows["followups"]], [want] if want else [])
