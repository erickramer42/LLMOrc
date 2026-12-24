"""Tests of a second model's check of each blocker (ADR-0013): who checks, what holds, the wait, the replay and the pool's spend."""

import clean_env  # noqa: F401  # isort: skip
import json
import sys
from pathlib import Path

TESTS = Path(__file__).resolve().parent
for p in (TESTS.parent, TESTS):
    if str(p) not in sys.path:
        sys.path.insert(0, str(p))

from tasks import pool_budget, pr_review, pr_rules, pr_verify, pr_watch, worker_pool  # noqa: E402
from tasks.board import TaskError  # noqa: E402
from tasks.pr_review import APPROVE, COMMENT, REQUEST_CHANGES  # noqa: E402
from test_pr_reread import reply  # noqa: E402
from test_pr_review import NEW_LINE, PullTestCase, blocker, view  # noqa: E402
from test_tasks import BASE, _git  # noqa: E402
from test_worker_pool import LIGHT, NOTE, POOL, STRONG, FakeCli  # noqa: E402

REASON = "tick() stops counting at 10 and drops each later tick."


def verdict(name, quote=NEW_LINE):
    return {"items": [{"finding": 0, "verdict": name, "file": "core/a.cpp", "quote": quote,
                       "reason": REASON}]}


class CheckTests(PullTestCase):

    def setUp(self):
        super().setUp()
        self.configure(pool={**POOL, "check_blockers": True})
        self.fake.pull["user"] = {"login": "dev-a"}

    def watch(self):
        return pr_watch.watch_once(self.board, "demo", self.gh)[0]

    def record(self, task_id=None):
        if task_id:
            return super().record(task_id)
        path = pr_review.record_path(self.board, "owner/demo", 5, self.head)
        return json.loads(path.read_text(encoding="utf-8"))

    def lumo_blocker(self):
        rec = pr_review.submit(self.board, "demo", 5, self.gh)
        self.answer(rec["task_id"], [blocker()])
        line = self.watch()
        self.assertTrue(line.startswith("#5 submitted: 1 checks of blockers at "), line)
        return rec["task_id"], self.record()["checks"]["items"][0]["task_id"]

    def pool(self, *answers):
        return worker_pool.run_pass(self.board, "demo", run=FakeCli(*answers))

    def test_a_lumo_blocker_is_checked_by_the_pool_s_light_model_and_holds_when_supported(self):
        read, check = self.lumo_blocker()
        row = pr_verify.ledger(self.board, "demo")[check]
        self.assertEqual((row["of"], row["finding"], row["model"], row["finder"]),
                         (read, 0, LIGHT, {"worker": "lumo", "model": None}))
        task = self.record(check)
        self.assertEqual((task["workers"], task["payload"]["findings"][0]["quote"]),
                         (["havne-sub-pool-*"], NEW_LINE))
        with self.assertRaisesRegex(TaskError, "held for workers"):
            self.board.claim(check, "lumo")
        self.assertEqual(self.watch(), f"#5 waiting: checks {check} until "
                                       f"{self.record()['checks']['until_utc']}")
        state = pr_review.review(self.board, "demo", 5, self.gh)
        self.assertEqual((state["state"], self.fake.posted), ("claimed", []))
        health = self.pool(verdict("supported"))
        self.assertEqual([(r["task_id"], r["model"]) for r in health["last_pass"]["reads"]],
                         [(check, LIGHT)])
        spent = pool_budget.entries(pool_budget.ledger_path(self.board, "demo"))
        self.assertEqual([(e["task_id"], e["model"]) for e in spent], [(check, LIGHT)])
        self.assertEqual(self.watch(), f"#5 posted: {REQUEST_CHANGES} at {self.head[:12]}")
        body = self.fake.posted[-1]["body"]
        self.assertIn("Blockers:\n\n- `core/a.cpp:", body)
        self.assertIn(f"`: holds: check {check} supported it: {REASON}", body)
        review = self.record()["review"]
        self.assertEqual((review["review_rules"], review["checks"][0]["verdict"],
                          review["checks"][0]["by_quote"]), (pr_rules.REVIEW_RULES, "supported", NEW_LINE))

    def test_a_refuted_or_unclear_blocker_is_kept_as_a_concern_and_never_dropped(self):
        for name in ("refuted", "unclear"):
            with self.subTest(name):
                self.setUp()
                _, check = self.lumo_blocker()
                self.pool(verdict(name))
                self.assertEqual(self.watch(), f"#5 posted: {APPROVE} at {self.head[:12]}")
                body = self.fake.posted[-1]["body"]
                self.assertNotIn("Blockers:", body)
                self.assertIn("Concerns:\n\n- `core/a.cpp:", body)
                self.assertIn(f"kept as a concern: check {check} answered {name}: {REASON}", body)
                standing = self.record()["standing"]
                self.assertEqual([s["severity"] for s in standing], ["concern"])

    def test_a_check_with_no_answer_in_the_wait_is_withdrawn_and_nothing_is_approved(self):
        _, check = self.lumo_blocker()
        record = self.record()
        record["checks"]["until_utc"] = "2000-01-01T00:00:00Z"
        record["earlier_reads"] = [{}] * pr_review.FRESH_READS
        pr_review._save(pr_review.record_path(self.board, "owner/demo", 5, self.head), record)
        self.assertEqual(self.watch(), f"#5 posted: {COMMENT} at {self.head[:12]}")
        self.assertEqual(self.board.peek(check)["state"], "withdrawn")
        body = self.fake.posted[-1]["body"]
        self.assertIn("check of a blocker gave no verdict, so it is kept as a concern", body)
        self.assertIn(f"check {check} gave no verdict (withdrawn: no answer within the 60-minute "
                      "wait)", body)
        self.fake.threads["issues/5/comments"] += [reply(1)]
        self.assertIn("submitted: re-read ", self.watch())

    def test_a_check_with_no_answer_at_a_later_head_dismisses_no_earlier_request_changes(self):
        self.lumo_blocker()
        self.pool(verdict("supported"))
        self.assertEqual(self.watch(), f"#5 posted: {REQUEST_CHANGES} at {self.head[:12]}")
        root = self.tmp / "proj"
        _git(root, "checkout", "-q", "-B", "fix", self.head)
        (root / "core" / "a.cpp").write_text(BASE + "int fixed = 1;\n", encoding="utf-8")
        _git(root, "commit", "-qam", "bound the ticks elsewhere")
        later = _git(root, "rev-parse", "HEAD")
        self.fake.pull["head"]["sha"] = later
        path = pr_review.record_path(self.board, "owner/demo", 5, later)
        self.assertIn("submitted: ", self.watch())
        self.answer(json.loads(path.read_text(encoding="utf-8"))["task_id"],
                    [blocker(quote="int fixed = 1;", claim="fixed is never read.")])
        self.assertIn("submitted: 1 checks of blockers at ", self.watch())
        record = json.loads(path.read_text(encoding="utf-8"))
        record["checks"]["until_utc"] = "2000-01-01T00:00:00Z"
        record["earlier_reads"] = [{}] * pr_review.FRESH_READS
        pr_review._save(path, record)
        self.assertEqual(self.watch(), f"#5 posted: {COMMENT} at {later[:12]}")
        self.assertRegex(self.watch(), rf"^#5 reviewed: {COMMENT} at {later[:12]}")
        self.assertEqual(([p["event"] for p in self.fake.posted], self.fake.dismissed),
                         ([REQUEST_CHANGES, COMMENT], []))

    def test_a_check_with_no_answer_first_gets_the_read_again(self):
        self.lumo_blocker()
        record = self.record()
        record["checks"]["until_utc"] = "2000-01-01T00:00:00Z"
        pr_review._save(pr_review.record_path(self.board, "owner/demo", 5, self.head), record)
        self.assertRegex(self.watch(), r"^#5 submitted: read task_\S+ at \w+, replacing "
                                       r"task_\S+ \(done, not approvable\)$")
        self.assertEqual(self.fake.posted, [])

    def test_a_later_blocker_s_check_joins_the_checks_already_posted(self):
        rec = pr_review.submit(self.board, "demo", 5, self.gh)
        self.answer(rec["task_id"], [blocker()])
        record = {**self.record(), "checks": {"items": [{"finding": 7, "task_id": None,
                                                          "why": "earlier"}]}}
        line = pr_verify.step(self.board, pr_review.github_project(self.board, "demo"), record,
                              self.board.peek(rec["task_id"]),
                              pool_budget.pool_spec(self.board, "demo"), lambda: None)
        self.assertTrue(line.startswith("submitted: 1 checks of blockers at "), line)
        self.assertEqual([c["finding"] for c in record["checks"]["items"]], [7, 0])

    def test_a_push_withdraws_the_checks_at_the_old_head(self):
        _, check = self.lumo_blocker()
        self.fake.pull["head"]["sha"] = self.unchecked_out(self.head)
        self.watch()
        self.assertEqual(self.board.peek(check)["state"], "withdrawn")

    def test_without_check_blockers_a_blocker_holds_unchecked(self):
        self.configure(pool=POOL)
        rec = pr_review.submit(self.board, "demo", 5, self.gh)
        self.answer(rec["task_id"], [blocker()])
        self.assertEqual(self.watch(), f"#5 posted: {REQUEST_CHANGES} at {self.head[:12]}")
        self.assertNotIn("checks", self.record())
        self.configure(pool={**POOL, "check_blockers": "yes"})
        with self.assertRaisesRegex(Exception, "check_blockers takes true or false"):
            pool_budget.pool_spec(self.board, "demo")

    def test_the_check_goes_to_the_pool_s_other_model(self):
        spec = pool_budget.pool_spec(self.board, "demo")
        for model, want in ((None, LIGHT), (STRONG, LIGHT), (LIGHT, STRONG)):
            with self.subTest(model):
                self.assertEqual(pr_verify.verifier(spec, model), want)
        rec = pr_review.submit(self.board, "demo", 5, self.gh)
        self.pool({"items": [blocker()], "note": NOTE})
        self.assertEqual(pr_verify.finder(self.record(rec["task_id"]), 0)[1], STRONG)
        self.watch()
        self.assertEqual(self.record()["checks"]["items"][0]["model"], LIGHT)

    def test_a_finding_s_source_is_its_side_s_task(self):
        record = {"task_id": "a", "pair_task": "b", "full_read": {"task_id": "f"}}
        for finding, want in ((3, ("a", 3)), (pr_rules.SIDE_B + 1, ("b", 1)),
                              (pr_rules.SCOPED + 2, ("f", 2))):
            with self.subTest(finding):
                self.assertEqual(pr_verify._source(record, finding), want)

    def test_the_check_lists_the_other_changed_files_the_claim_names(self):
        (self.board.dir / "t").mkdir(parents=True)
        patch = "".join(f"diff --git a/{p} b/{p}\n--- a/{p}\n+++ b/{p}\n@@ -1 +1 @@\n-x\n+y\n"
                        for p in ("core/a.cpp", "core/b.h", "app/c.qml"))
        (self.board.dir / "t" / "diff.patch").write_text(patch, encoding="utf-8")
        item = blocker(claim="tick() breaks the limit b.h sets for app/c.qml.")
        self.assertEqual(pr_verify._named(self.board, {"diff": {"path": "t/diff.patch"}}, item),
                         ["core/b.h", "app/c.qml"])

    def test_the_replay_posts_each_stored_blocker_s_check_once_for_the_pool(self):
        read = pr_review.submit(self.board, "demo", 5, self.gh)["task_id"]
        self.answer(read, [blocker(), blocker(finding=1, claim="tick() never resets count.")])
        out = pr_verify.replay(self.board, "demo", [read], "m36-verify")
        self.assertEqual([(c["of"], c["finding"], c["model"]) for c in out["checks"]],
                         [(read, 0, LIGHT), (read, 1, LIGHT)])
        again = pr_verify.replay(self.board, "demo", [read], "m36-verify")
        self.assertEqual((again["checks"], len(again["skipped"])), ([], 2))
        with self.assertRaisesRegex(TaskError, "not a done large_diff_read"):
            pr_verify.replay(self.board, "demo", [out["checks"][0]["task_id"]], "m36-verify")
        health = self.pool(verdict("supported"), verdict("refuted"))
        self.assertEqual(sorted((r["poster"], r["model"]) for r in health["last_pass"]["reads"]),
                         [("m36-verify", LIGHT)] * 2)


class FullReadCheckTests(PullTestCase):

    def setUp(self):
        super().setUp()
        self.configure(pool={**POOL, "check_blockers": True})
        self.fake.pull["labels"] = [{"name": "safety"}]
        self.path = pr_review.record_path(self.board, "owner/demo", 5, self.head)

    def watch(self):
        return pr_watch.watch_once(self.board, "demo", self.gh)[0]

    def checks(self):
        return json.loads(self.path.read_text(encoding="utf-8"))["checks"]

    def full_read_blocker(self):
        read = self.watch().split()[3]
        self.answer(read, [], "Read core/a.cpp (part).")
        full = self.watch().split()[4]
        self.answer(full, [blocker()])
        line = self.watch()
        self.assertTrue(line.startswith("#5 submitted: 1 checks of blockers at "), line)
        return full, self.checks()["items"][0]

    def test_a_blocker_the_scoped_full_read_adds_is_checked_before_the_review_posts(self):
        full, check = self.full_read_blocker()
        row = pr_verify.ledger(self.board, "demo")[check["task_id"]]
        self.assertEqual((check["finding"], row["of"]), (pr_rules.SCOPED, full))
        self.assertEqual(self.watch(), f"#5 waiting: checks {check['task_id']} until "
                                       f"{self.checks()['until_utc']}")
        worker_pool.run_pass(self.board, "demo", run=FakeCli(verdict("refuted")))
        self.assertEqual(self.watch(), f"#5 posted: COMMENT at {self.head[:12]}")
        body = self.fake.posted[-1]["body"]
        self.assertNotIn("Blockers:", body)
        self.assertIn(f"kept as a concern: check {check['task_id']} answered refuted", body)

    def test_a_push_withdraws_the_checks_of_a_reviewed_read_s_full_read(self):
        _, check = self.full_read_blocker()
        self.fake.pull["head"]["sha"] = self.unchecked_out(self.head)
        self.watch()
        self.assertEqual(self.board.peek(check["task_id"])["state"], "withdrawn")


class DecideTests(PullTestCase):

    def test_a_blocker_whose_check_gave_no_verdict_keeps_the_review_from_approving(self):
        checked = view(concerns=[blocker(severity="concern")], note="Read it.")
        checked["result"]["unchecked"] = [0]
        self.assertEqual(pr_review.decide(checked)[0], COMMENT)
        self.assertEqual(pr_review.decide(checked, [0])[0], APPROVE)
