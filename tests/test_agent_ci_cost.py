"""agent_tools ci-cost on fake gh answers: minutes, queue wait, wasted and red runs, review rounds, merge-ready."""

import clean_env  # noqa: F401  # isort: skip
import contextlib
import io
import json
import os
import subprocess
import sys
import unittest
from pathlib import Path
from unittest import mock

REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from agent_tools import __main__ as cli  # noqa: E402
from agent_tools import ci, ci_cost, usage_log  # noqa: E402

H1, H2, STRAY = "a1" * 20, "b2" * 20, "c3" * 20
BRANCH = "feat%2Fx"


def at(clock: str) -> str:
    return f"2026-12-10T{clock}Z"


def job(job_id: int, name: str, conclusion: str, created: str, started: str | None, done: str,
        steps: list | None = None) -> dict:
    return {"id": job_id, "name": name, "status": "completed", "conclusion": conclusion,
            "created_at": at(created), "started_at": at(started) if started else None,
            "completed_at": at(done), "steps": steps or []}


def run(run_id: int, name: str, flow: int, sha: str, conclusion: str, created: str, updated: str,
        pulls: list | None = None) -> dict:
    return {"id": run_id, "name": name, "workflow_id": flow, "head_sha": sha, "status": "completed",
            "conclusion": conclusion, "event": "pull_request", "created_at": at(created),
            "updated_at": at(updated), "run_attempt": 1, "pull_requests": [{"number": n} for n in ([7] if pulls is None else pulls)]}


RUNS = [
    run(1, "CI", 1, H1, "failure", "10:00:00", "10:12:00"),
    run(2, "Lint", 2, H1, "success", "10:00:00", "10:01:00"),
    run(3, "CI", 1, H1, "cancelled", "10:30:00", "10:31:00"),
    run(4, "CI", 1, H2, "success", "11:00:00", "11:08:00"),
    run(5, "Lint", 2, H2, "success", "11:00:00", "11:02:00"),
    run(6, "CI", 1, STRAY, "success", "09:00:00", "09:10:00", pulls=[]),
    run(7, "CI", 1, STRAY, "success", "09:30:00", "09:40:00", pulls=[9]),
]
JOBS = {
    1: [job(11, "build", "failure", "10:00:00", "10:00:30", "10:10:00",
            [{"name": "Set up job", "conclusion": "success"}, {"name": "Run tests", "conclusion": "failure"},
             {"name": "Post", "conclusion": "skipped"}]),
        job(12, "docs", "success", "10:00:00", "10:00:10", "10:00:40")],
    2: [job(21, "lint", "success", "10:00:00", "10:00:05", "10:00:45")],
    3: [job(31, "build", "cancelled", "10:30:00", None, "10:31:00")],
    4: [job(41, "build", "success", "11:00:00", "11:01:00", "11:07:30"),
        job(42, "docs", "success", "11:00:00", "11:00:20", "11:00:50")],
    5: [job(51, "lint", "success", "11:00:00", "11:00:05", "11:00:50")],
}
TIMING = {1: {"UBUNTU": {"job_runs": [{"job_id": 11, "duration_ms": 570000}, {"job_id": 12, "duration_ms": 30000}]}},
          2: {"UBUNTU": {"job_runs": [{"job_id": 21, "duration_ms": 40000}]}},
          4: {"UBUNTU": {"job_runs": [{"job_id": 41, "duration_ms": 390000}, {"job_id": 42, "duration_ms": 30000}]}},
          5: {"UBUNTU": {"job_runs": [{"job_id": 51, "duration_ms": 45000}]}}}


def pull(number: int = 7, state: str = "closed", merged: bool = True, head: str = H2,
         created: str = "10:00:00") -> dict:
    return {"number": number, "state": state, "merged_at": at("11:20:00") if merged else None,
            "created_at": at(created), "updated_at": at("11:20:00"), "head": {"ref": "feat/x", "sha": head}}


def answers(runs: list | None = None, reviews: list | None = None) -> dict:
    out = {"pulls/7": pull(),
           "pulls/7/commits?per_page=100&page=1": [{"sha": H1}, {"sha": H2}],
           f"actions/runs?branch={BRANCH}&per_page=100&page=1": {"workflow_runs": RUNS if runs is None else runs},
           "pulls/7/reviews?per_page=100&page=1": [{"state": "COMMENTED", "submitted_at": at("10:40:00")},
                                                    {"state": "PENDING", "submitted_at": None}]
           if reviews is None else reviews}
    for rid, jobs in JOBS.items():
        out[f"actions/runs/{rid}/jobs?filter=all&per_page=100&page=1"] = {"jobs": jobs}
        if rid in TIMING:
            out[f"actions/runs/{rid}/timing"] = {"billable": TIMING[rid]}
    return out


class FakeGh:
    def __init__(self, data: dict):
        self.data, self.calls = data, []

    def __call__(self, args, **_):
        self.calls.append(args)
        path = args[4].split("repos/{owner}/{repo}/", 1)[1]
        if path not in self.data:
            return subprocess.CompletedProcess(args, 1, b"", b"gh: Not Found (HTTP 404)")
        return subprocess.CompletedProcess(args, 0, json.dumps(self.data[path]).encode("utf-8"), b"")


def read_cost(data: dict, hold: str | None = None) -> ci_cost.Cost:
    gh = ci.Gh("owner/name", FakeGh(data))
    return ci_cost.read(gh, data["pulls/7"], hold)


class CostTest(unittest.TestCase):
    def setUp(self):
        self.cost = read_cost(answers())

    def test_only_the_runs_of_the_pull_request_are_read(self):
        self.assertEqual([r.id for r in self.cost.runs], [1, 2, 3, 4, 5])

    def test_minutes_come_from_timing_per_job_rounded_up_and_runtime_from_the_jobs(self):
        first = self.cost.runs[0]
        self.assertEqual([(j.billable_min, j.runtime_min) for j in first.jobs], [(10, 10), (1, 1)])
        self.assertEqual((self.cost.billable_min, self.cost.runtime_min), (10 + 1 + 1 + 7 + 1 + 1, 10 + 1 + 1 + 7 + 1 + 1))
        self.assertEqual(self.cost.runs[2].billable_min, 0)

    def test_a_run_waits_as_long_as_its_slowest_job_and_a_job_never_started_counts_to_its_end(self):
        self.assertEqual([r.queue_s for r in self.cost.runs], [30, 5, 60, 60, 5])
        self.assertEqual((self.cost.queue_total_s, self.cost.queue_max_s), (160, 60))

    def test_cancelled_runs_and_runs_before_the_head_are_counted_apart(self):
        self.assertEqual([r.id for r in self.cost.cancelled], [3])
        self.assertEqual([r.id for r in self.cost.superseded], [1, 2, 3])

    def test_a_red_run_names_its_first_failed_job_and_step(self):
        (red,) = self.cost.red
        self.assertEqual((red.id, red.red_job.name, red.red_job.step), (1, "build", "Run tests"))

    def test_review_rounds_are_the_heads_first_pushed_after_the_first_review(self):
        self.assertEqual((self.cost.reviews, self.cost.first_review, self.cost.rounds),
                         (1, at("10:40:00"), 1))
        self.assertEqual(read_cost(answers(reviews=[])).rounds, 0)

    def test_merge_ready_is_when_the_last_workflow_passed_at_the_head_counted_from_the_first_push(self):
        self.assertEqual((self.cost.first_push, self.cost.ready_at), (at("10:00:00"), at("11:08:00")))
        self.assertEqual(self.cost.to_ready_s, 4080)

    def test_a_workflow_not_passed_at_the_head_or_a_hold_leaves_it_not_ready(self):
        cases = [("a red run", {**RUNS[3], "conclusion": "failure"}, None, "CI is failure at the head"),
                 ("a running run", {**RUNS[3], "status": "in_progress", "conclusion": None}, None,
                  "CI is in_progress at the head"),
                 ("a hold", RUNS[3], "for the owner: wait", "held: for the owner: wait")]
        for label, newest, hold, note in cases:
            with self.subTest(label):
                runs = [r for r in RUNS if r["id"] != 4] + [newest]
                cost = read_cost(answers(runs), hold)
                self.assertEqual((cost.ready_at, cost.ready_note), (None, note))
                self.assertIsNone(cost.to_ready_s)

    def test_no_run_at_the_head_is_not_ready(self):
        cost = read_cost(answers([r for r in RUNS if r["head_sha"] != H2]))
        self.assertEqual(cost.ready_note, "no workflow run at the head")

    def test_describe_names_each_measure(self):
        text = "\n".join(ci_cost.describe(self.cost))
        for want in ("5 runs, 21 billable min, 21 runtime min", "CI: 3 runs, 19 billable min",
                     "queue wait: 2m 40s over the runs, longest 1m 00s",
                     "cancelled: 1 runs, 0 runtime min; superseded (not at the head): 3 runs, 12 runtime min",
                     "run 1 CI failure at a1a1a1a1 (superseded): job build, step Run tests",
                     "reviews: 1, 1 pushes after the first",
                     "merge-ready 2026-12-10T11:08:00Z, 1h 08m after the first push"):
            self.assertIn(want, text)

    def test_describe_lists_the_costliest_jobs_of_a_workflow_and_counts_the_rest(self):
        jobs = {rid: [job(rid * 100 + n, f"j{n}", "success", "10:00:00", "10:00:00", f"10:{n:02d}:00")
                      for n in range(1, 7)] for rid in (1,)}
        data = answers()
        data["actions/runs/1/jobs?filter=all&per_page=100&page=1"] = {"jobs": jobs[1]}
        lines = ci_cost.describe(read_cost(data))
        self.assertIn("    j6: 1 runs, 0 billable min, 6 runtime min", lines)
        self.assertNotIn("    j1: 1 runs, 0 billable min, 1 runtime min", lines)
        self.assertIn("    ... 4 more jobs; --json has them all", lines)


class MergedSinceTest(unittest.TestCase):
    def listing(self, pulls: list) -> ci.Gh:
        return ci.Gh("owner/name", FakeGh({
            "pulls?state=closed&sort=updated&direction=desc&per_page=100&page=1": pulls}))

    def row(self, number: int, merged: str | None, updated: str) -> dict:
        return {"number": number, "merged_at": merged and f"2026-12-{merged}T10:00:00Z",
                "updated_at": f"2026-12-{updated}T10:00:00Z"}

    def test_merged_pulls_since_the_date_are_listed_until_the_updates_are_older(self):
        gh = self.listing([self.row(5, "12", "12"), self.row(4, None, "11"), self.row(3, "09", "11"),
                           self.row(2, "08", "08"), self.row(1, "07", "07")])
        pulls, truncated = ci_cost.merged_since(gh, "2026-12-10", 10)
        self.assertEqual(([p["number"] for p in pulls], truncated), ([5], False))

    def test_a_full_page_of_older_updates_ends_the_read_without_the_next_page(self):
        gh = self.listing([self.row(n, "05", "05") for n in range(100)])
        self.assertEqual(ci_cost.merged_since(gh, "2026-12-10", 10), ([], False))

    def test_a_limit_keeps_the_newest_and_says_more_were_left(self):
        gh = self.listing([self.row(5, "12", "12"), self.row(4, "11", "11"), self.row(3, "10", "10")])
        pulls, truncated = ci_cost.merged_since(gh, "2026-12-01", 2)
        self.assertEqual(([p["number"] for p in pulls], truncated), ([5, 4], True))

    def test_a_date_that_is_not_one_is_refused_with_the_form(self):
        with self.assertRaisesRegex(ci.CiError, "pass YYYY-MM-DD"):
            ci_cost.merged_since(self.listing([]), "last week", 5)


class RollupTest(unittest.TestCase):
    def make(self, number: int, billable: int, ready: int | None) -> ci_cost.Cost:
        job_cost = ci_cost.JobCost("build", "success", billable * 60, billable * 60000, 0, False, None)
        runs = [ci_cost.RunCost(number, "CI", H2, "pull_request", "success", at("10:00:00"), False, [job_cost])]
        return ci_cost.Cost(number, "closed", f"b{number}", H2, True, runs, at("10:00:00"),
                            ready_at=at("10:00:00") if ready is None else f"2026-12-10T10:{ready:02d}:00Z")

    def test_medians_and_the_five_worst_by_minutes_and_by_time_to_ready(self):
        costs = [self.make(n, minutes, ready) for n, minutes, ready in
                 [(1, 5, 30), (2, 50, 10), (3, 20, 20), (4, 40, None), (5, 10, 40), (6, 30, 50), (7, 60, 5)]]
        roll = ci_cost.rollup(costs)
        self.assertEqual(roll["median"]["billable_min"], 30)
        self.assertEqual(roll["median"]["to_ready_s"], 1200)
        self.assertEqual(roll["worst_minutes"], [7, 2, 4, 6, 3])
        self.assertEqual(roll["worst_to_ready"], [6, 5, 1, 3, 2])

    def test_the_summary_says_to_raise_the_limit_only_when_more_were_left(self):
        costs = [self.make(1, 5, 30), self.make(2, 6, 20)]
        for truncated, want in ((True, "2 merged pull requests; the newest 2 only, raise --limit for more"),
                                (False, "2 merged pull requests")):
            with self.subTest(truncated=truncated):
                head = ci_cost.describe_summary(costs, "2026-12-01", truncated, "o/r")[0]
                self.assertEqual(head, f"ci-cost o/r since 2026-12-01: {want}")

    def test_no_pulls_have_no_medians(self):
        roll = ci_cost.rollup([])
        self.assertEqual((roll["pulls"], roll["median"]["billable_min"], roll["worst_minutes"]), (0, None, []))


class CommandTest(unittest.TestCase):
    def setUp(self):
        patch = mock.patch.dict(os.environ, {usage_log.ENV: "off"})
        patch.start()
        self.addCleanup(patch.stop)

    def call(self, data: dict, *argv: str, hold: str | None = None):
        fake = FakeGh(data)
        out, err = io.StringIO(), io.StringIO()
        with mock.patch.object(ci.subprocess, "run", fake), mock.patch.object(cli, "_hold_of", return_value=hold), \
                mock.patch.object(cli, "_ci_host", return_value="github.com"), \
                contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            status = cli.run(["ci-cost", *argv, "--repo", "owner/name"])
        return status, out.getvalue(), err.getvalue(), fake

    def test_a_pull_request_reads_through_get_alone(self):
        status, out, _, fake = self.call(answers(), "7")
        self.assertEqual(status, 0)
        self.assertIn("ci-cost #7 (merged) feat/x", out)
        self.assertTrue(fake.calls)
        self.assertTrue(all(c[:4] == ["gh", "api", "-X", "GET"] for c in fake.calls))

    def test_json_gives_the_measures(self):
        status, out, _, _ = self.call(answers(), "7", "--json")
        data = json.loads(out)
        self.assertEqual(status, 0)
        self.assertEqual((data["pull"], data["billable_min"], data["rounds"], data["to_ready_s"]), (7, 21, 1, 4080))
        self.assertEqual(data["red"], [{"run": 1, "workflow": "CI", "head": H1, "superseded": True,
                                        "job": "build", "step": "Run tests"}])

    def test_an_open_pull_request_with_a_hold_reads_not_ready(self):
        data = answers()
        data["pulls/7"] = pull(state="open", merged=False)
        _, out, _, _ = self.call(data, "7", hold="for the owner: wait")
        self.assertIn("not merge-ready: held: for the owner: wait", out)

    def test_since_summarizes_the_merged_pulls(self):
        data = answers()
        data["pulls?state=closed&sort=updated&direction=desc&per_page=100&page=1"] = [pull()]
        status, out, _, _ = self.call(data, "--since", "2026-12-01")
        self.assertEqual(status, 0)
        self.assertIn("since 2026-12-01: 1 merged pull requests", out)
        self.assertIn("#7 feat/x: 21 billable min, 21 runtime min, 1 red, 1 rounds", out)

    def test_each_refusal_names_the_fix(self):
        cases = [(["--limit", "5"], "pass one pull request, or --since DATE"),
                 (["7", "--since", "2026-12-01"], "pass one pull request, or --since DATE"),
                 (["--since", "2026-12-01", "--limit", "0"], "--limit is 1 to 100"),
                 (["abcdef1"], "ci-cost reads a pull request, not a commit"),
                 (["99"], "no pull request or workflow run 99")]
        for argv, message in cases:
            with self.subTest(argv):
                status, _, err, _ = self.call(answers(), *argv)
                self.assertEqual(status, 2)
                self.assertIn(message, err)


if __name__ == "__main__":
    unittest.main()
