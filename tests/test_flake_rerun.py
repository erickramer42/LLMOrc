"""A failed ctest case that is intermittent on main is rerun once, never on a safety file, and the root-cause task names the first red (ADR-0082)."""

import clean_env  # noqa: F401  # isort: skip
import datetime
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from agent_tools import ci, flake_history  # noqa: E402
from tasks import ci_line, flake_rerun, infra_rerun  # noqa: E402
from tasks.board import TaskError  # noqa: E402

CASE = "J2534HealthTest.Fake"
RUN = {"id": 11, "conclusion": "failure", "run_attempt": 1, "head_sha": "a" * 40, "head_branch": "feat/x"}


def point(sha, state, run):
    return flake_history.Point(sha * 40, run, "2026-12-18T10:00:00Z", state, ["win-coverage"] if state == "fail" else [])


def history(*states):
    pts = [point(chr(97 + i), s, 100 - i) for i, s in enumerate(states)]
    return flake_history.History(CASE, flake_history.CASE, "main", "ci", 1, pts)


class Hub:
    def __init__(self, files=("src/a.cpp",)):
        self.repo, self.files, self.reruns, self.lost, self.head = "o/r", list(files), [], False, "a" * 40

    def branch_head(self, branch):
        return self.head

    def red_jobs(self, run_id):
        return [{"id": 1, "name": "win-coverage", "conclusion": "failure"}]

    def job_log(self, job_id):
        return "some real failure"

    def commit_files(self, sha):
        return self.files or None

    def pull_files(self, number):
        return self.files or None

    def rerun_failed(self, run_id):
        if self.lost:
            raise TaskError("stopped")
        self.reruns.append(run_id)


def job(kind=ci.REAL, tests=(CASE,)):
    return ci.Job("win-coverage", 1, "failure", "Test", kind, "x", [], list(tests), [])


class FlakeRerunTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.hub, self.sent = Hub(), []
        self.reran = infra_rerun.Reran(Path(tmp.name) / "reran.json")

    def flake(self, jobs=None, hist=None, globs=("src/safety/**",)):
        hist = history("fail", "pass", "fail", "pass") if hist is None else hist
        return flake_rerun.Flake(self.hub, list(globs), Path("inbox"), lambda where, texts: self.sent.append(texts) or "",
                                 jobs_of=lambda run: [job()] if jobs is None else jobs,
                                 history_of=lambda case: hist, today=lambda: datetime.date(2026, 12, 19))

    def go(self, flake, run=RUN):
        return infra_rerun.try_rerun(self.hub, self.reran, [dict(run)], flake=flake)

    def test_an_intermittent_case_is_rerun_once_and_the_task_names_the_first_red(self):
        self.assertEqual(self.go(self.flake()), infra_rerun.STARTED)
        self.assertEqual(self.hub.reruns, [11])
        text = self.sent[0][0]
        self.assertIn(CASE, text)
        self.assertIn("first red cccccccccccc run 98", text)
        self.assertIn(f"{CASE} 2026-12-19 2026-12-26", text)
        self.assertEqual(self.go(self.flake()), "")
        self.assertEqual((self.hub.reruns, len(self.sent)), ([11], 1))

    def test_no_rerun_and_no_task_when_the_case_is_not_proved_flaky_or_the_policy_says_no(self):
        steady = history("fail", "fail", "pass")
        for why, flake in {
            "one red": self.flake(hist=history("fail", "pass")),
            "red since": self.flake(hist=steady),
            "no history": self.flake(hist=history("pass")),
            "other kind": self.flake(jobs=[job(kind=ci.OTHER)]),
            "no case named": self.flake(jobs=[job(tests=())]),
            "no safety globs": self.flake(globs=()),
        }.items():
            with self.subTest(why):
                self.reran.clear()
                self.assertEqual(self.go(flake), "")
        self.assertEqual((self.hub.reruns, self.sent), ([], []))

    def test_a_safety_file_unknown_files_and_a_canceled_run_are_never_rerun(self):
        for why, files, run in (("safety", ["src/safety/x.cpp"], RUN), ("unknown", [], RUN),
                                ("canceled", ["src/a.cpp"], dict(RUN, conclusion="cancelled"))):
            with self.subTest(why):
                self.hub.files = files
                self.reran.clear()
                self.assertEqual(self.go(self.flake(), run), "")
        self.assertEqual((self.hub.reruns, self.sent), ([], []))

    def test_a_pull_request_run_reads_the_pull_requests_files(self):
        self.hub.pull_files = lambda number: ["src/safety/x.cpp"] if number == 7 else ["src/a.cpp"]
        self.assertEqual(self.go(self.flake(), dict(RUN, pull_requests=[{"number": 7}])), "")
        self.assertEqual(self.go(self.flake(), dict(RUN, id=12, pull_requests=[{"number": 8}])), infra_rerun.STARTED)

    def test_a_stopped_write_starts_nothing_and_tells_nothing(self):
        self.hub.lost = True
        self.assertEqual(self.go(self.flake()), "")
        self.assertEqual((self.sent, dict(self.reran)), ([], {}))

    def test_without_a_policy_a_real_failure_is_not_rerun(self):
        self.assertEqual(self.go(None), "")

    def test_the_webhook_line_hook_gives_the_policy_the_run_s_commit_and_pull_requests(self):
        payload = {"action": "completed", "workflow_run": {
            "id": 11, "head_branch": "feat/x", "head_sha": "a" * 40, "conclusion": "failure", "run_attempt": 1,
            "name": "CI", "pull_requests": [{"number": 7}]}}
        for why, number, started in (("a pull request with no safety file", 7, [11]),
                                     ("a pull request with a safety file", 8, [])):
            with self.subTest(why):
                self.setUp()
                self.hub.pull_files = lambda n: ["src/safety/x.cpp"] if n == 8 else ["src/a.cpp"]
                payload["workflow_run"]["pull_requests"] = [{"number": number}]
                run = ci_line.run_of(payload)
                with mock.patch.object(ci_line.flake_rerun, "for_project", return_value=self.flake()), \
                        mock.patch.object(ci_line, "_reran", return_value=self.reran):
                    got = ci_line.rerun(mock.Mock(), "demo", lambda: self.hub, run)
                self.assertEqual((got, self.hub.reruns), (bool(started), started))
        self.hub.commit_files = lambda sha: ["src/a.cpp"] if sha == "a" * 40 else None
        with mock.patch.object(ci_line.flake_rerun, "for_project", return_value=self.flake()), \
                mock.patch.object(ci_line, "_reran", return_value=self.reran):
            self.assertTrue(ci_line.rerun(mock.Mock(), "demo", lambda: self.hub,
                                          (11, "feat/x", "a" * 40, "failure", 1, "CI")))
        self.hub.head = "b" * 40
        self.reran.clear()
        with mock.patch.object(ci_line.flake_rerun, "for_project", return_value=self.flake()), \
                mock.patch.object(ci_line, "_reran", return_value=self.reran):
            self.assertFalse(ci_line.rerun(mock.Mock(), "demo", lambda: self.hub,
                                           (11, "feat/x", "a" * 40, "failure", 1, "CI")))


if __name__ == "__main__":
    unittest.main()
