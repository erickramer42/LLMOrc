"""The rerun rule for a run whose only failures are jobs no runner took (tasks/no_runner.py), and its reads and rerun call through a fake gh."""

import clean_env  # noqa: F401  # isort: skip
import contextlib
import io
import json
import subprocess
import unittest
from unittest import mock

from tasks import no_runner
from tasks.pr_github import PASSED_CHECKS


def job(name, conclusion, steps=()):
    return {"name": name, "status": "completed", "conclusion": conclusion,
            "steps": [{"status": "completed", "conclusion": c} for c in steps]}


STUCK = job("core-macos", "cancelled")
GATE = job("ci-ok", "failure", ["success", "failure"])
GREEN = job("core (3.13)", "success", ["success"])


class Rule(unittest.TestCase):
    def test_a_job_that_ran_no_step_is_no_runner_and_one_that_ran_a_step_is_not(self):
        cases = [(STUCK, True), (job("a", "failure"), True), (job("a", "cancelled", ["skipped"]), True),
                 (job("a", "cancelled", ["success", "cancelled"]), False), (job("a", "failure", ["failure"]), False),
                 (job("a", "timed_out"), False), (job("a", "success"), False),
                 ({"name": "a", "status": "queued", "conclusion": None, "steps": []}, False),
                 ({**job("a", "cancelled"), "steps": [{"status": "in_progress", "conclusion": None}]}, False)]
        for given, want in cases:
            with self.subTest(given=given):
                self.assertIs(no_runner.no_runner(given), want)

    def test_a_run_whose_only_failure_is_a_job_no_runner_took_is_rerun(self):
        for jobs in ([STUCK], [STUCK, GATE, GREEN], [STUCK, job("b", "failure"), GATE],
                     [STUCK, job("skipped", "skipped")]):
            with self.subTest(jobs=[j["name"] for j in jobs]):
                self.assertEqual(no_runner.why_not(jobs, 1), "")

    def test_a_job_that_ran_a_step_and_failed_is_never_rerun(self):
        for bad in (job("core (3.13)", "failure", ["success", "failure"]),
                    job("core-macos", "cancelled", ["success", "cancelled"]), job("image", "timed_out")):
            with self.subTest(bad=bad):
                self.assertIn("ran a step and did not pass", no_runner.why_not([STUCK, GATE, bad], 1))
                self.assertEqual(no_runner.why_not([bad, GATE], 1), "no job ended without a step run")

    def test_a_failed_gate_alone_or_a_green_run_is_not_rerun(self):
        self.assertEqual(no_runner.why_not([GATE, GREEN], 1), "no job ended without a step run")
        self.assertEqual(no_runner.why_not([GREEN], 1), "no job ended without a step run")
        self.assertIn("ci-ok ran a step", no_runner.why_not([STUCK, GATE], 1, gates=()))

    def test_at_most_five_reruns(self):
        self.assertEqual([no_runner.why_not([STUCK], a) for a in range(1, 7)],
                         ["", "", "", "", "", "attempt 6: 5 reruns made"])

    def test_a_newer_run_that_holds_the_job_supersedes_this_one(self):
        self.assertEqual(no_runner.why_not([STUCK], 1, [job("core-macos", "success", ["success"])]),
                         "a newer run holds core-macos")
        self.assertEqual(no_runner.why_not([STUCK], 1, [{"name": "core-macos", "status": "queued"}]),
                         "a newer run holds core-macos")
        self.assertEqual(no_runner.why_not([STUCK], 1, [job("core-macos", "skipped"), job("changes", "success")]), "")

    def test_passed_is_the_board_s_passed_checks(self):
        self.assertEqual(set(no_runner.PASSED), PASSED_CHECKS)


class Gh:
    def __init__(self, jobs, newest=None, newer=(), rerun_rc=0):
        self.jobs, self.newest, self.newer, self.rerun_rc, self.calls = jobs, newest, list(newer), rerun_rc, []

    def __call__(self, args):
        self.calls.append(args)
        path = args[-1]
        if args[2] == "POST":
            return subprocess.CompletedProcess(args, self.rerun_rc, "", "already running" if self.rerun_rc else "")
        if "/workflows/" in path:
            body = {"workflow_runs": [{"id": self.newest}] if self.newest else []}
        else:
            body = {"jobs": self.jobs if "/runs/100/" in path else self.newer}
        return subprocess.CompletedProcess(args, 0, json.dumps(body), "")


ENV = {"REPO": "o/r", "RUN_ID": "100", "ATTEMPT": "1", "WORKFLOW_ID": "7", "BRANCH": "dev/x y", "EVENT": "push"}


class Main(unittest.TestCase):
    def run_main(self, gh, **env):
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            code = no_runner.main({**ENV, **env}, gh)
        return code, out.getvalue().strip()

    def test_reruns_the_failed_jobs_of_a_run_no_runner_took(self):
        gh = Gh([{**STUCK, "id": 1, "labels": ["macos-latest"]}, GATE], newest=100)
        self.assertEqual(self.run_main(gh), (0, "run 100 attempt 1: failed jobs rerun, no runner took core-macos"))
        self.assertEqual(gh.calls[0], ["api", "-X", "GET", "repos/o/r/actions/runs/100/jobs?filter=latest&per_page=100"])
        self.assertEqual(gh.calls[1][-1], "repos/o/r/actions/workflows/7/runs?branch=dev%2Fx%20y&event=push&per_page=1")
        self.assertEqual(gh.calls[-1], ["api", "-X", "POST", "repos/o/r/actions/runs/100/rerun-failed-jobs"])
        self.assertEqual(len(gh.calls), 3)

    def test_asks_nothing_of_a_run_that_failed_for_a_reason(self):
        gh = Gh([job("core-macos", "failure", ["success", "failure"])], newest=100)
        self.assertEqual(self.run_main(gh), (0, "run 100 attempt 1 not rerun: no job ended without a step run"))
        self.assertNotIn("POST", [c[2] for c in gh.calls])

    def test_reads_the_newer_run_and_leaves_this_one(self):
        gh = Gh([STUCK], newest=105, newer=[{"name": "core-macos", "status": "in_progress", "conclusion": None}])
        self.assertEqual(self.run_main(gh), (0, "run 100 attempt 1 not rerun: a newer run holds core-macos"))
        self.assertNotIn("POST", [c[2] for c in gh.calls])

    def test_the_stop_switch_holds_the_rerun(self):
        gh = Gh([STUCK], newest=100)
        with mock.patch.object(no_runner.stop_writes, "check", side_effect=no_runner.stop_writes.WritesStopped("on")):
            with self.assertRaises(no_runner.stop_writes.WritesStopped):
                self.run_main(gh)
        self.assertNotIn("POST", [c[2] for c in gh.calls])

    def test_the_sixth_attempt_is_left_and_a_refused_rerun_warns(self):
        self.assertEqual(self.run_main(Gh([STUCK], newest=100), ATTEMPT="6")[1],
                         "run 100 attempt 6 not rerun: attempt 6: 5 reruns made")
        self.assertEqual(self.run_main(Gh([STUCK], newest=100, rerun_rc=1)),
                         (0, "::warning::run 100 rerun refused: already running"))


if __name__ == "__main__":
    unittest.main()
