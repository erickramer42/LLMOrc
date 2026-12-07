"""The agent tools' ci digest on gh answers and job logs recorded from Havne's CI (docs/fixtures/agent_ci)."""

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

REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from agent_tools import __main__ as cli  # noqa: E402
from agent_tools import ci, usage_log  # noqa: E402

FIXTURES = REPO_ROOT / "docs" / "fixtures" / "agent_ci"
RED_RUN = "47475688241"
RUNS_PATH = "actions/runs?branch=fix%2Fv091-flash-journal-identity&per_page=100"


def fixture(name: str) -> bytes:
    return (FIXTURES / name).read_bytes()


def recorded_job(run: str, job_id: int) -> tuple[dict, list[str]]:
    jobs = json.loads(fixture(f"jobs_{run}.json"))["jobs"]
    job = next(j for j in jobs if j["id"] == job_id)
    return job, [j["name"] for j in jobs if ci._failing(j) and j["id"] != job_id]


class FakeGh:
    def __init__(self, answers: dict, old_gh: bool = False):
        self.answers, self.old_gh, self.paths = answers, old_gh, []

    def __call__(self, args, **_):
        path = args[4].split("repos/{owner}/{repo}/", 1)[1]
        self.paths.append(path)
        if self.old_gh and "--allow-escape-sequences" in args:
            return subprocess.CompletedProcess(args, 1, b"", b"unknown flag: --allow-escape-sequences")
        body = self.answers.get(path)
        if body is None:
            return subprocess.CompletedProcess(args, 1, b"", b"gh: Not Found (HTTP 404)")
        return subprocess.CompletedProcess(args, 0, body, b"")


class JobDigestTest(unittest.TestCase):
    def test_each_recorded_job_gets_its_class_first_line_and_context(self):
        cases = [
            ("47475688241", 145534586395, "real",
             "tests/test_session_recovery_image.cpp:257: trigraph", "257 |"),
            ("47475688241", 145534586415, "real",
             "tests/test_session_recovery_image.cpp:257: trigraph ignored [-Werror,-Wtrigraphs]",
             "257 |"),
            ("47459985143", 145483074058, "real",
             "Failed TurnScriptsTest.SelfTest: turn scripts selftest: --run passes the exit code on",
             "turn scripts selftest: --run's result"),
            ("47459985143", 145483074166, "real",
             "Timeout QmlTest.phone: last case started: app::PhoneConnect::test_theListsSayTheSet",
             "PASS   : app::PhoneConnect::"),
            ("47404148252", 145290117526, "refusal",
             "the branch grows the test suite; cut as many cases and lines as it adds",
             "test_lines: 218143 -> 218182"),
            ("47459985143", 145489820326, "rollup", "FAILED   macos-build (2/2): completed failure",
             "FAILED   win-build (1/2)"),
            ("47463154470", 145493564634, "real", "tidy        FAIL  1 function(s) past a size",
             "cli/operation_lines.h"),
            ("47409038911", 145307987382, "infra", "no logs (job cancelled)", None),
        ]
        for run, job_id, kind, line, context in cases:
            with self.subTest(job=job_id):
                job, others = recorded_job(run, job_id)
                log = FIXTURES / f"job_{job_id}.txt"
                text = log.read_text(encoding="utf-8") if log.exists() else None
                got = ci.digest_job(job, text, others)
                self.assertEqual(got.kind, kind)
                self.assertTrue(got.line.startswith(line), got.line)
                self.assertEqual(got.context[0][:len(context)] if got.context else None, context)
                self.assertLessEqual(len(got.context), ci.CONTEXT_LINES)
                named = line.split(":")[0].split()[1:] if line.startswith(("Failed ", "Timeout ")) else []
                self.assertEqual(got.tests[:1], named)

    def test_infra_failures_are_told_from_the_step_or_its_text(self):
        stamp = "2026-12-05T01:00:00.0000000Z "
        cases = [
            ("Run tests", ["Run python -m unittest", "fatal: unable to access "
                           "'https://github.com/o/r/': The requested URL returned error: 502"]),
            ("Run actions/checkout@v4", ["Run actions/checkout@v4", "Syncing repository"]),
        ]
        for step, body in cases:
            with self.subTest(step=step):
                job = {"name": "j", "id": 1, "status": "completed", "conclusion": "failure",
                       "steps": [{"name": step, "conclusion": "failure"}]}
                text = "\n".join(stamp + x for x in ["##[group]" + body[0], "##[endgroup]",
                                                     *body[1:],
                                                     "##[error]Process completed with exit code 1."])
                self.assertEqual(ci.digest_job(job, text, []).kind, "infra")


class ReportTest(unittest.TestCase):
    def setUp(self):
        self.runs = json.loads(fixture("runs_86.json"))
        log = mock.patch.dict(os.environ, {usage_log.ENV: "off"})
        log.start()
        self.addCleanup(log.stop)

    def answers(self, runs: list) -> dict:
        return {"pulls/86": fixture("pull_86.json"),
                RUNS_PATH: json.dumps({"workflow_runs": runs}).encode("utf-8"),
                f"actions/runs/{RED_RUN}/jobs?per_page=100": fixture(f"jobs_{RED_RUN}.json"),
                "actions/jobs/145534586395/logs": fixture("job_145534586395.txt")}

    def call(self, fake: FakeGh, *flags: str):
        out, err = io.StringIO(), io.StringIO()
        with mock.patch.object(ci.subprocess, "run", fake), \
                contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            status = cli.run(["ci", "86", "--repo", "owner/name", *flags])
        return status, out.getvalue(), err.getvalue()

    def test_a_red_run_a_newer_run_superseded_is_named_and_left_unread(self):
        fake = FakeGh(self.answers(self.runs["workflow_runs"]))
        status, out, _ = self.call(fake)
        self.assertEqual(status, 0)
        self.assertIn("0 red now", out)
        self.assertIn(f"red run {RED_RUN} (failure, at 4c112b27) is superseded by it", out)
        self.assertFalse([p for p in fake.paths if p.endswith("/logs")])

    def test_the_newest_red_run_is_read_job_by_job(self):
        older = [r for r in self.runs["workflow_runs"] if r["created_at"] < "2026-12-05T04"]
        status, out, _ = self.call(FakeGh(self.answers(older)))
        self.assertEqual(status, 1)
        self.assertIn("CI: failure, run 47475688241 at 4c112b27", out)
        self.assertIn("[real] core-and-tests: tests/test_session_recovery_image.cpp:257:", out)
        self.assertIn("[infra] macos-build (1/2): no logs (job failure)", out)

    def test_a_red_run_is_read_while_the_run_that_supersedes_it_is_running(self):
        runs = [dict(r) for r in self.runs["workflow_runs"]]
        runs[0].update(status="in_progress", conclusion=None)
        status, out, _ = self.call(FakeGh(self.answers(runs)))
        self.assertEqual(status, 0)
        self.assertIn("0 red now, 1 running", out)
        self.assertIn("[real] core-and-tests:", out)

    def test_errors_name_the_step_and_give_context_only_when_asked(self):
        older = [r for r in self.runs["workflow_runs"] if r["created_at"] < "2026-12-05T04"]
        _, plain, _ = self.call(FakeGh(self.answers(older)))
        status, out, _ = self.call(FakeGh(self.answers(older)), "--errors")
        self.assertEqual(status, 1)
        self.assertNotIn("    | ", plain)
        self.assertIn("[real] core-and-tests, step Build core + tests (no Qt present): tests/", out)
        self.assertIn("    | 257 |", out)
        _, raw, _ = self.call(FakeGh(self.answers(older)), "--json")
        _, both, _ = self.call(FakeGh(self.answers(older)), "--errors", "--json")
        jobs = [j for f in json.loads(raw)["workflows"] for j in f["jobs"]]
        self.assertFalse([j for j in jobs if "context" in j])
        jobs = [j for f in json.loads(both)["workflows"] for j in f["jobs"]]
        self.assertTrue(jobs[0]["context"][0].startswith("257 |"))

    def test_errors_keep_every_job_line_and_cut_context_to_the_budget(self):
        jobs = [ci.Job(f"job {n}", n, "failure", "Run tests", "real", "x" * 100, ["y" * 160] * 3)
                for n in range(3)]
        rep = ci.Report(1, "open", "b", "h", [ci.Flow("CI", {}, {}, False, jobs)])
        ci.fit_context(rep, ci.ERRORS_BYTES)
        out = ci.describe(rep, errors=True)
        blocks = [x for x in out if x.startswith("  ")]
        self.assertLessEqual(sum(len(x) + 1 for x in blocks), ci.ERRORS_BYTES)
        self.assertEqual(len([x for x in blocks if x.startswith("  [real]")]), 3)
        self.assertEqual([len(j.context) for j in jobs], [3, 0, 0])
        self.assertEqual(out[-1], f"(context cut short for 2 jobs, to about {ci.ERRORS_BYTES} bytes)")

    def test_an_old_gh_without_the_escape_flag_still_reads_logs(self):
        older = [r for r in self.runs["workflow_runs"] if r["created_at"] < "2026-12-05T04"]
        _, out, _ = self.call(FakeGh(self.answers(older), old_gh=True))
        self.assertIn("[real] core-and-tests: tests/test_session_recovery_image.cpp:257:", out)

    def test_what_cannot_be_read_never_reads_as_green(self):
        cases = [("no runs", self.answers([])),
                 ("no pull request", {k: v for k, v in self.answers([]).items() if k != "pulls/86"})]
        for name, answers in cases:
            with self.subTest(name):
                status, out, err = self.call(FakeGh(answers))
                self.assertEqual((status, out), (2, ""))
                self.assertTrue(err)

    def test_the_usage_log_counts_what_gh_returned_as_input(self):
        fake = FakeGh(self.answers(self.runs["workflow_runs"]))
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "usage.jsonl"
            with mock.patch.dict(os.environ, {usage_log.ENV: str(path)}):
                self.call(fake)
            [row] = [json.loads(x) for x in path.read_text(encoding="utf-8").splitlines()]
        self.assertEqual(row["command"], "ci")
        self.assertEqual(row["in_bytes"], len(fixture("pull_86.json")) + len(
            json.dumps(self.runs).encode("utf-8")))


if __name__ == "__main__":
    unittest.main()
