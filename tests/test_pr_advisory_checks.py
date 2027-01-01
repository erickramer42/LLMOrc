"""Tests of advisory_checks: excused from the pool read and approval unless the branch rules require them or are unread."""

import clean_env  # noqa: F401  # isort: skip
import sys
import unittest
from pathlib import Path

TESTS = Path(__file__).resolve().parent
for p in (TESTS.parent, TESTS):
    if str(p) not in sys.path:
        sys.path.insert(0, str(p))

from tasks import pr_github, pr_head_checks, pr_pool_hold, pr_review  # noqa: E402
from tasks.board import TaskError  # noqa: E402
from tasks.pr_review import APPROVE  # noqa: E402
from test_pr_review import PullTestCase, blocker  # noqa: E402

SHARD = "mutation (shard 3)"


def run(name, status="completed", conclusion="failure"):
    return {"id": 1, "name": name, "status": status, "conclusion": conclusion, "app": {"slug": "github-actions"}}


def required(*names):
    return [{"type": "required_status_checks",
             "parameters": {"required_status_checks": [{"context": n} for n in names]}}]


class AdvisoryChecksTests(PullTestCase):

    def setUp(self):
        super().setUp()
        self.fake.pull["base"]["ref"] = "dev"
        self.configure(advisory_checks=["mutation"])

    def proj(self):
        return pr_review.github_project(self.board, "demo")

    def test_only_an_advisory_check_the_rules_do_not_require_is_excused_and_only_once_they_are_read(self):
        shard = [run(SHARD)]
        excused = ([], [], [f"{SHARD}=failure"])
        held = ([f"{SHARD}=failure"], [], [])
        cases = [
            ("red", shard, {}, excused),
            ("canceled", [run(SHARD, conclusion="cancelled")], {}, ([], [], [f"{SHARD}=cancelled"])),
            ("pending", [run(SHARD, "in_progress", None)], {}, ([], [], [f"{SHARD}=in_progress"])),
            ("passed stays passed", [run(SHARD, conclusion="success")], {}, ([], [], [])),
            ("another name", [run("linux / build")], {}, (["linux / build=failure"], [], [])),
            ("a ruleset requires it", shard, {"branch_rules": required("ci-ok", SHARD)}, held),
            ("classic protection requires it", shard,
             {"branch": {"protected": True, "protection": {"required_status_checks": {"contexts": [SHARD]}}}}, held),
            ("classic protection requires it as a check", shard,
             {"branch": {"protected": True, "protection": {"required_status_checks": {
                 "contexts": [], "checks": [{"context": SHARD, "app_id": 15368}]}}}}, held),
            ("protection required of another check", shard,
             {"branch": {"protected": True, "protection": {"required_status_checks": {"contexts": ["ci-ok"]}}}},
             excused),
            ("rulesets unreadable", shard, {"branch_rules": None}, held),
            ("branch unreadable", shard, {"branch": None}, held),
            ("protected with its rules unshown", shard, {"branch": {"protected": True}}, held),
            ("a ruleset's checks unshown", shard, {"branch_rules": [{"type": "required_status_checks"}]}, held),
            ("no base branch", shard, {"base": None}, held),
        ]
        for name, runs, over, (failed, pending, advisory) in cases:
            with self.subTest(name):
                self.fake.runs["check_runs"] = runs
                self.fake.branch_rules = over.get("branch_rules", [])
                self.fake.branch = over.get("branch", {"protected": False})
                got = pr_head_checks.read(self.gh, self.proj(), self.head, over.get("base", "dev"))
                self.assertEqual((got.failed, got.pending, got.advisory), (failed, pending, advisory))

    def test_an_advisory_status_is_excused_as_a_check_run_is(self):
        self.fake.status["statuses"].append({"context": "mutation-summary", "state": "pending"})
        got = pr_head_checks.read(self.gh, self.proj(), self.head, "dev")
        self.assertEqual((got.green, got.advisory), (True, ["mutation-summary=pending"]))

    def test_an_empty_list_excuses_nothing_and_asks_for_no_branch_rules(self):
        self.configure(advisory_checks=[])
        self.fake.runs["check_runs"] = [run(SHARD)]
        got = pr_head_checks.read(self.gh, self.proj(), self.head, "dev")
        self.assertEqual((got.failed, got.advisory), ([f"{SHARD}=failure"], []))
        self.assertFalse([p for p in self.fake.paths if "branches/" in p])
        self.assertEqual(self.proj().advisory_checks, ())

    def test_an_empty_prefix_is_refused(self):
        self.configure(advisory_checks=[""])
        with self.assertRaisesRegex(TaskError, "advisory_checks takes a list of non-empty strings"):
            self.proj()

    def test_the_pool_read_goes_past_an_excused_check_and_holds_on_a_required_one(self):
        self.fake.runs["check_runs"] = [run(SHARD)]
        pull = {"number": 5, "head": self.head, "body": "", "base_ref": "dev"}
        self.assertEqual(pr_pool_hold.reason(self.board, self.proj(), self.gh, pull), "")
        self.fake.branch_rules = required(SHARD)
        self.assertEqual(pr_pool_hold.reason(self.board, self.proj(), self.gh, pull),
                         f"skipped: no pool read: checks failed at {self.head[:12]} ({SHARD}=failure); "
                         "the read waits for the push that fixes them")

    def test_the_approval_names_each_excused_check_and_its_conclusion_and_a_required_one_holds_it(self):
        self.fake.runs["check_runs"] = [run(SHARD), {**run("mutation (shard 4)", conclusion="cancelled"), "id": 2}]
        rec = pr_review.submit(self.board, "demo", 5, self.gh)
        self.answer(rec["task_id"], [blocker(severity="concern")])
        self.fake.branch_rules = required("mutation (shard 4)")
        with self.assertRaisesRegex(pr_github.NotGreen, r"failed mutation \(shard 4\)=cancelled$"):
            pr_review.review(self.board, "demo", 5, self.gh, require_checks=True)
        self.fake.branch_rules = []
        out = pr_review.review(self.board, "demo", 5, self.gh, require_checks=True)
        self.assertEqual(out["review"]["event"], APPROVE)
        self.assertIn("Every check at this head passed (1 check); excused as advisory (projects.json advisory_checks, "
                      f"not required by the branch rules): {SHARD}=failure, mutation (shard 4)=cancelled.",
                      out["review"]["body"])


if __name__ == "__main__":
    unittest.main()
