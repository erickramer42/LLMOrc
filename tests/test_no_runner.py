"""The rerun rule for a run whose only failures are jobs no runner took (tasks/no_runner.py), its reads and rerun call through a fake gh, and the module run with no package installed."""

import clean_env  # noqa: F401  # isort: skip
import contextlib
import io
import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from tasks import no_runner
from tasks.pr_github import PASSED_CHECKS

ROOT = Path(__file__).resolve().parent.parent
ACQUIRED = ["The job was not acquired by Runner of type hosted even after multiple attempts",
            "Due to capacity constraints, jobs targeting macOS arm64 runners may experience longer queue times."]
PERSON = ["The run was canceled by @someone."]
CONCURRENCY = ["Canceling since a higher priority waiting request for ci-pull_request-refs/pull/396/merge exists"]


def job(name, conclusion, steps=(), id=None):
    return {"id": id, "name": name, "status": "completed", "conclusion": conclusion,
            "steps": [{"status": "completed", "conclusion": c} for c in steps]}


STUCK = job("core-macos", "cancelled", id=1)
GATE = job("ci-ok", "failure", ["success", "failure"], id=9)
GREEN = job("core (3.13)", "success", ["success"], id=8)
TOLD = {1: ACQUIRED, 2: ACQUIRED}


class Rule(unittest.TestCase):
    def test_a_job_that_ran_no_step_is_unstarted_and_one_that_ran_a_step_is_not(self):
        cases = [(STUCK, True), (job("a", "failure"), True), (job("a", "cancelled", ["skipped"]), True),
                 (job("a", "cancelled", ["success", "cancelled"]), False), (job("a", "failure", ["failure"]), False),
                 (job("a", "timed_out"), False), (job("a", "success"), False),
                 ({"name": "a", "status": "queued", "conclusion": None, "steps": []}, False),
                 ({**job("a", "cancelled"), "steps": [{"status": "in_progress", "conclusion": None}]}, False)]
        for given, want in cases:
            with self.subTest(given=given):
                self.assertIs(no_runner.unstarted(given), want)

    def test_a_run_is_not_judged_when_its_failed_jobs_apart_from_a_gate_ran_no_step(self):
        real = job("tests", "failure", ["failure"])
        cases = [([STUCK], ["core-macos"]), ([STUCK, GATE, GREEN], ["core-macos"]),
                 ([STUCK, job("b", "failure")], ["core-macos", "b"]), ([GATE], []), ([GREEN], []), ([], []),
                 ([STUCK, real], []), ([STUCK, real, GATE], []), ([real], [])]
        for jobs, want in cases:
            with self.subTest(jobs=[j["name"] for j in jobs]):
                self.assertEqual(no_runner.not_judged(jobs), want)
        self.assertEqual(no_runner.not_judged([STUCK, GATE], gates=()), [])

    def test_a_run_whose_only_failure_is_a_job_no_runner_took_is_rerun(self):
        for jobs in ([STUCK], [STUCK, GATE, GREEN], [STUCK, job("b", "failure", id=2), GATE],
                     [STUCK, job("skipped", "skipped")]):
            with self.subTest(jobs=[j["name"] for j in jobs]):
                self.assertEqual(no_runner.why_not(jobs, 1, notes=TOLD), "")

    def test_rerun_only_when_the_annotations_tell_that_no_runner_took_the_job(self):
        cases = [(None, "the annotations of core-macos could not be read"),
                 ([], "no annotation of core-macos says no runner took it"),
                 (CONCURRENCY, "no annotation of core-macos says no runner took it"),
                 (PERSON, "a person canceled core-macos"), (ACQUIRED + PERSON, "a person canceled core-macos"),
                 (["The run was cancelled by bot-x."], "a person canceled core-macos")]
        for notes, want in cases:
            with self.subTest(notes=notes):
                self.assertEqual(no_runner.why_not([STUCK, GATE], 1, notes={1: notes}), want)
        self.assertEqual(no_runner.why_not([STUCK], 1), "the annotations of core-macos could not be read")
        self.assertEqual(no_runner.why_not([{**STUCK, "runner_id": 1000086035}], 1, notes=TOLD),
                         "a runner took core-macos")
        self.assertEqual(no_runner.why_not([STUCK, job("b", "failure", id=3)], 1, notes=TOLD),
                         "the annotations of b could not be read")

    def test_a_job_that_ran_a_step_and_failed_is_never_rerun(self):
        for bad in (job("core (3.13)", "failure", ["success", "failure"]),
                    job("core-macos", "cancelled", ["success", "cancelled"]), job("image", "timed_out")):
            with self.subTest(bad=bad):
                self.assertIn("ran a step and did not pass", no_runner.why_not([STUCK, GATE, bad], 1, notes=TOLD))
                self.assertEqual(no_runner.why_not([bad, GATE], 1, notes=TOLD), "no job ended without a step run")

    def test_a_failed_gate_alone_or_a_green_run_is_not_rerun(self):
        self.assertEqual(no_runner.why_not([GATE, GREEN], 1), "no job ended without a step run")
        self.assertEqual(no_runner.why_not([GREEN], 1), "no job ended without a step run")
        self.assertIn("ci-ok ran a step", no_runner.why_not([STUCK, GATE], 1, gates=(), notes=TOLD))

    def test_at_most_five_reruns(self):
        self.assertEqual([no_runner.why_not([STUCK], a, notes=TOLD) for a in range(1, 7)],
                         ["", "", "", "", "", "attempt 6: 5 reruns made"])

    def test_a_newer_run_that_holds_the_job_supersedes_this_one(self):
        self.assertEqual(no_runner.why_not([STUCK], 1, [job("core-macos", "success", ["success"])], notes=TOLD),
                         "a newer run holds core-macos")
        self.assertEqual(no_runner.why_not([STUCK], 1, [{"name": "core-macos", "status": "queued"}], notes=TOLD),
                         "a newer run holds core-macos")
        self.assertEqual(no_runner.why_not([STUCK], 1, [job("core-macos", "skipped"), job("changes", "success")],
                                           notes=TOLD), "")

    def test_passed_is_the_board_s_passed_checks(self):
        self.assertEqual(set(no_runner.PASSED), PASSED_CHECKS)


class Gh:
    def __init__(self, jobs, newest=None, newer=(), rerun_rc=0, notes=None):
        self.jobs, self.newest, self.newer, self.rerun_rc, self.calls = jobs, newest, list(newer), rerun_rc, []
        self.notes = {1: ACQUIRED} if notes is None else notes

    def __call__(self, args):
        self.calls.append(args)
        path = args[-1]
        if args[2] == "POST":
            return subprocess.CompletedProcess(args, self.rerun_rc, "", "already running" if self.rerun_rc else "")
        if "/annotations" in path:
            notes = self.notes.get(int(path.split("/check-runs/")[1].split("/")[0]))
            if notes is None:
                return subprocess.CompletedProcess(args, 1, "", "HTTP 502")
            return subprocess.CompletedProcess(args, 0, json.dumps([{"message": n} for n in notes]), "")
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
        self.assertEqual(gh.calls[2], ["api", "-X", "GET", "repos/o/r/check-runs/1/annotations?per_page=100"])
        self.assertEqual(gh.calls[-1], ["api", "-X", "POST", "repos/o/r/actions/runs/100/rerun-failed-jobs"])
        self.assertEqual(len(gh.calls), 4)

    def test_a_queued_run_a_person_canceled_or_one_whose_annotations_cannot_be_read_is_not_rerun(self):
        for notes, want in (({1: PERSON}, "a person canceled core-macos"),
                            ({1: CONCURRENCY}, "no annotation of core-macos says no runner took it"),
                            ({}, "the annotations of core-macos could not be read")):
            with self.subTest(notes=notes):
                gh = Gh([STUCK, GATE], newest=100, notes=notes)
                self.assertEqual(self.run_main(gh), (0, f"run 100 attempt 1 not rerun: {want}"))
                self.assertNotIn("POST", [c[2] for c in gh.calls])

    def test_a_run_that_cannot_be_read_is_left(self):
        def missing(args):
            raise FileNotFoundError(2, "No such file or directory", "gh")
        code, line = self.run_main(missing)
        self.assertEqual(code, 0)
        self.assertTrue(line.startswith("::warning::run 100 attempt 1 not rerun: it could not be read: "), line)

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


CHILD = """import json, subprocess, sys
from tasks import no_runner
def gh(args):
    if args[2] == "POST":
        print("POSTED")
        return subprocess.CompletedProcess(args, 0, "", "")
    path = args[-1]
    body = ({"workflow_runs": []} if "/workflows/" in path else [{"message": sys.argv[1]}] if "/annotations" in path
            else {"jobs": [{"id": 1, "name": "core-macos", "status": "completed", "conclusion": "cancelled"}]})
    return subprocess.CompletedProcess(args, 0, json.dumps(body), "")
sys.exit(no_runner.main(dict(REPO="o/r", RUN_ID="100", WORKFLOW_ID="7", BRANCH="dev", EVENT="push"), gh))
"""


class NoInstall(unittest.TestCase):
    """The rerun workflow runs python3 -m tasks.no_runner from a bare checkout: -S leaves site-packages off the path
    and -E drops PYTHONPATH, so only the standard library and the checkout can be imported. CHILD runs main with a
    fake gh: run 100's jobs, no newer run, argv[1] as the annotation, and a POST that prints POSTED. ACQUIRED holds
    the annotations GitHub left on core-macos job 161551519707 of 2026-12-28, which no runner took."""

    def test_the_module_runs_with_no_package_installed_and_leaves_a_run_it_cannot_read(self):
        with tempfile.TemporaryDirectory() as records, tempfile.TemporaryDirectory() as bare:
            env = {k: v for k, v in os.environ.items() if not k.startswith("PYTHON")}
            env.update(PATH=bare, LLMORCH_RECORDS_DIR=records, **ENV)
            out = subprocess.run([sys.executable, "-S", "-E", "-m", "tasks.no_runner"], cwd=ROOT, env=env,
                                 capture_output=True, text=True, timeout=120)
        self.assertEqual(out.returncode, 0, out.stderr)
        self.assertNotIn("Traceback", out.stderr)
        self.assertIn("run 100 attempt 1 not rerun: it could not be read: ", out.stdout)

    def test_the_stop_switch_holds_the_rerun_with_no_package_installed(self):
        env = {k: v for k, v in os.environ.items() if not k.startswith("PYTHON")}
        for stopped in (False, True):
            with self.subTest(stopped=stopped), tempfile.TemporaryDirectory() as records:
                if stopped:
                    Path(records, "STOP_WRITES").write_text("test\n", encoding="utf-8")
                out = subprocess.run([sys.executable, "-S", "-E", "-c", CHILD, ACQUIRED[0]], cwd=ROOT,
                                     env={**env, "LLMORCH_RECORDS_DIR": records}, capture_output=True, text=True,
                                     timeout=120)
                self.assertNotIn("ModuleNotFoundError", out.stderr)
                if stopped:
                    self.assertNotEqual(out.returncode, 0)
                    self.assertIn("WritesStopped: rerun-no-runner rerun refused: STOP_WRITES is set: test", out.stderr)
                    self.assertNotIn("POSTED", out.stdout)
                else:
                    self.assertEqual(out.returncode, 0, out.stderr)
                    self.assertIn("POSTED", out.stdout)


if __name__ == "__main__":
    unittest.main()
