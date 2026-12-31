"""agent_tools flake-history on gh answers and job logs recorded from Havne's CI (docs/fixtures/agent_flakes)."""

import clean_env  # noqa: F401  # isort: skip
import contextlib
import datetime
import io
import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from agent_tools import __main__ as cli  # noqa: E402
from agent_tools import ci, usage_log  # noqa: E402
from agent_tools import flake_history as fh  # noqa: E402

FIXTURES = REPO_ROOT / "docs" / "fixtures" / "agent_flakes"
CI_FLOW = 371630906
TODAY = datetime.date(2026, 12, 10)
CASE = "CliDumpTest.ARunOnTheEmulatorKeepsRefusesAndLeaves"
SHAS = ["52503716", "81aef797", "2085a937", "cce7e5bd", "b1b22868", "66750740", "d9c9e876",
        "0be09995", "f34104bc", "c8545cb9"]


class FakeGh:
    """subprocess.run for gh, answering from the recorded files; a log or jobs file not recorded is a 404."""

    def __init__(self, missing: tuple[str, ...] = ()):
        self.paths, self.missing = [], missing

    def __call__(self, args, **_):
        path = args[4].split("repos/{owner}/{repo}/", 1)[1]
        self.paths.append(path)
        if path.startswith("actions/runs?branch=") and "branch=main" not in path:
            return subprocess.CompletedProcess(args, 0, b'{"workflow_runs": []}', b"")
        name = self._file(path)
        if name is None or not (FIXTURES / name).exists() or path in self.missing:
            return subprocess.CompletedProcess(args, 1, b"", b"gh: Not Found (HTTP 404)")
        return subprocess.CompletedProcess(args, 0, (FIXTURES / name).read_bytes(), b"")

    @staticmethod
    def _file(path: str) -> str | None:
        if path.startswith("actions/runs?branch=main&event=push"):
            return "runs_main.json"
        if path.startswith(f"actions/workflows/{CI_FLOW}/runs?event=pull_request"):
            return "runs_pr.json"
        if path.startswith("actions/runs/"):
            return f"jobs_{path.split('/')[2].split('?')[0]}.json" if "/jobs" in path else None
        if path.startswith("actions/jobs/"):
            return f"job_{path.split('/')[2]}.txt"
        return None


def history(target: str, kind: str = "auto", runs: int = 10, fake: FakeGh | None = None) -> fh.History:
    return fh.find(ci.Gh("owner/name", run=fake or FakeGh()), target, "main", runs, kind)


def states(hist: fh.History) -> dict[str, str]:
    return {p.sha[:8]: p.state for p in hist.points}


class PureTest(unittest.TestCase):
    def test_a_name_matches_whole_or_without_its_matrix_leg(self):
        cases = [("win-coverage (ctest-1, 1/3)", "win-coverage", True),
                 ("win-coverage (ctest-1, 1/3)", "WIN-coverage (ctest-1, 1/3)", True),
                 ("win-coverage (ctest-1, 1/3)", "win-cov", False),
                 ("macos-app / build", "macos-app", False),
                 ("macos-build (${{ matrix.shard }}/2)", "macos-build", True)]
        for name, target, want in cases:
            with self.subTest(name=name, target=target):
                self.assertEqual(fh.matches(name, target), want)

    def test_a_commit_is_red_when_any_matching_leg_is_red(self):
        cases = [(["success", "failure"], fh.FAIL), (["success", "success"], fh.PASS),
                 (["skipped", "skipped"], fh.SKIPPED), (["success", "skipped"], fh.PASS),
                 (["cancelled", "success"], fh.CANCELED), (["cancelled", "failure"], fh.FAIL),
                 (["timed_out"], fh.FAIL), ([], fh.UNKNOWN), ([None], fh.UNKNOWN)]
        for conclusions, want in cases:
            with self.subTest(conclusions=conclusions):
                self.assertEqual(fh.job_state(conclusions), want)

    def test_the_first_red_is_the_oldest_and_the_shape_says_what_followed(self):
        def pts(*states):
            return [fh.Point(f"{i:040d}", i, "", s) for i, s in enumerate(states)]
        cases = [(("pass", "pass"), None, "no red in the window"),
                 (("fail", "pass", "pass"), 0, "red once, on the newest decided commit"),
                 (("fail", "fail", "pass"), 1, "red on every decided commit since the first red"),
                 (("fail", "pass", "fail", "pass"), 2, "intermittent: it passes on a later commit"),
                 (("fail", "pass", "unknown", "unknown"), 0, "red once")]
        for states_, index, text in cases:
            with self.subTest(states=states_):
                points = pts(*states_)
                red = fh.first_red(points)
                self.assertEqual(red, None if index is None else points[index])
                self.assertIn(text, fh.shape(points))
        self.assertIn("2 older commits unread", fh.shape(pts("fail", "pass", "unknown", "unknown")))


class JobHistoryTest(unittest.TestCase):
    def test_a_job_is_read_by_its_name_with_all_its_legs_per_commit(self):
        hist = history("win-coverage")
        self.assertEqual((hist.kind, hist.workflow), (fh.JOB, "CI"))
        self.assertEqual(list(states(hist)), SHAS)
        self.assertEqual(states(hist), dict(zip(SHAS, [
            "fail", "fail", "pass", "fail", "fail", "pass", "fail", "fail", "fail", "unknown"])))
        red = fh.first_red(hist.points)
        self.assertEqual((red.sha[:8], red.run), ("f34104bc", 48588042417))
        self.assertEqual(red.jobs, ["win-coverage (ctest-2, 2/3)", "win-coverage (ctest-1, 1/3)",
                                    "win-coverage (ctest-3, 3/3)"])

    def test_a_main_only_leg_is_told_apart_from_a_job_pull_requests_run(self):
        legs = {"win-coverage": False, "core-and-tests": True, "win-build": True}
        for name, runs_it in legs.items():
            with self.subTest(job=name):
                (check,) = history(name).pr
                self.assertEqual(check.runs_it, runs_it)
                self.assertEqual(check.seen, 3)
        self.assertEqual(history("core-and-tests").pr[0].newest, 48703371097)
        self.assertIn("never runs win-coverage", history("win-coverage").pr[0].note)

    def test_the_window_is_the_newest_n_commits_and_each_costs_one_jobs_call(self):
        fake = FakeGh()
        hist = history("core-and-tests", runs=4, fake=fake)
        self.assertEqual(list(states(hist)), SHAS[:4])
        read = {p.split("/")[2] for p in fake.paths if p.startswith("actions/runs/")}
        pr_runs = {str(r["id"]) for r in json.loads((FIXTURES / "runs_pr.json").read_text())["workflow_runs"]}
        self.assertEqual(read, {str(p.run) for p in hist.points} | pr_runs)

    def test_a_run_whose_jobs_were_not_recorded_is_unknown_never_green(self):
        hist = history("win-coverage")
        self.assertEqual(states(hist)["c8545cb9"], "unknown")
        self.assertEqual(history("core-and-tests").points[-1].state, "unknown")


class CaseHistoryTest(unittest.TestCase):
    def test_a_case_is_red_where_a_failed_jobs_ctest_log_names_it(self):
        hist = history(CASE)
        self.assertEqual(hist.kind, fh.CASE)
        self.assertEqual(states(hist), dict(zip(SHAS, [
            "pass", "fail", "pass", "fail", "fail", "pass", "unknown", "unknown", "unknown",
            "canceled"])))
        self.assertEqual(fh.first_red(hist.points).sha[:8], "b1b22868")
        self.assertEqual([c.job for c in hist.pr], ["win-coverage"])
        self.assertFalse(hist.pr[0].runs_it)

    def test_a_failed_job_without_a_log_makes_the_commit_unknown_not_a_pass(self):
        fake = FakeGh(missing=("actions/jobs/149665684036/logs",))
        self.assertEqual(states(history(CASE, fake=fake))["81aef797"], "unknown")

    def test_a_case_in_a_failed_job_past_the_read_cap_is_unknown_not_a_pass(self):
        total = ci.MAX_JOBS + 1
        jobs = {"jobs": [{"id": n, "name": f"j{n}", "status": "completed", "conclusion": "failure",
                          "steps": [{"name": "Run ctest", "conclusion": "failure"}]} for n in range(total)]}

        def gh_run(args, **_):
            path = args[4]
            if path.endswith("/jobs?per_page=100"):
                return subprocess.CompletedProcess(args, 0, json.dumps(jobs).encode(), b"")
            return subprocess.CompletedProcess(args, 0, b"2026-12-10T01:00:00.0000000Z ##[error]Process completed with exit code 1.", b"")

        run = {"id": 7, "conclusion": "failure", "head_sha": "a" * 40, "created_at": "2026-12-10T00:00:00Z"}
        (point,) = fh.case_points(ci.Gh("owner/name", run=gh_run), [run], CASE)
        self.assertEqual(point.state, "unknown")

    def test_two_cases_failing_in_one_run_are_told_apart(self):
        other = "CliConnectTest.AConnectPastItsDeadlineEnds"
        self.assertEqual(states(history(other))["cce7e5bd"], "fail")
        self.assertEqual(states(history(CASE))["cce7e5bd"], "fail")
        self.assertEqual(states(history(other))["b1b22868"], "pass")

    def test_the_draft_is_one_line_the_havne_checker_accepts(self):
        line = fh.draft(history(CASE), TODAY)
        name, added, expiry, note = line.split(None, 3)
        self.assertEqual(name, CASE)
        self.assertEqual((added, expiry), ("2026-12-10", "2026-12-17"))
        self.assertEqual((datetime.date.fromisoformat(expiry) - datetime.date.fromisoformat(added)).days, 7)
        self.assertIn("b1b22868", note)
        self.assertIn("win-coverage (ctest-1, 1/3)", note)
        self.assertIsNone(fh.draft(history("core-and-tests"), TODAY))

    def test_a_case_no_failed_log_names_has_no_red_in_the_window(self):
        for kind in ("auto", "case"):
            with self.subTest(kind=kind):
                hist = history("NoSuchTest.case", kind)
                self.assertEqual((hist.kind, hist.workflow, fh.first_red(hist.points)), (fh.CASE, fh.ANY, None))
                self.assertEqual(len(hist.points), 10)
                self.assertNotIn(fh.FAIL, states(hist).values())
                self.assertIn("no job is named NoSuchTest.case either", "\n".join(fh.describe(hist, TODAY)))
        with self.assertRaises(fh.FlakeError) as caught:
            history("NoSuchTest.case", "job")
        self.assertIn("pass a job's name or its name without", str(caught.exception))

    def test_a_misspelled_job_reads_as_a_clean_case_that_names_the_nearest_jobs(self):
        hist = history("win-coverag")
        self.assertEqual((hist.kind, hist.near[:1]), (fh.CASE, ["win-coverage"]))
        self.assertIn("nearest job names: win-coverage", "\n".join(fh.describe(hist, TODAY)))

    def test_kind_case_reads_a_job_name_as_a_case(self):
        hist = history("win-coverage", "case")
        self.assertEqual((hist.kind, fh.first_red(hist.points)), (fh.CASE, None))

    def test_no_target_lists_every_case_a_failed_log_names_most_commits_first(self):
        rows, read, unread = fh.failed_cases(ci.Gh("owner/name", run=FakeGh()), "main", 10)
        named = {r.case: r for r in rows}
        self.assertGreaterEqual(read, 10)
        self.assertGreater(unread, 0)
        self.assertEqual(named[CASE].commits, 3)
        self.assertEqual(named[CASE].jobs, ["win-coverage"])
        self.assertIn("CliConnectTest.AConnectPastItsDeadlineEnds", named)
        self.assertEqual(rows, sorted(rows, key=lambda r: (-r.commits, r.case)))

    def test_red_runs_whose_logs_are_gone_are_counted_not_read_as_a_clean_window(self):
        jobs = {"jobs": [{"id": 5, "name": "win-coverage (ctest-1, 1/3)", "status": "completed",
                          "conclusion": "failure", "steps": [{"name": "Run ctest", "conclusion": "failure"}]}]}
        runs = {"workflow_runs": [{"id": n, "workflow_id": 1, "name": "CI", "status": "completed",
                                   "conclusion": "failure", "head_sha": f"{n:040d}",
                                   "created_at": f"2026-12-1{n}T00:00:00Z"} for n in (1, 2)]}

        def gh_run(args, **_):
            path = args[4]
            if "actions/runs?branch=" in path:
                return subprocess.CompletedProcess(args, 0, json.dumps(runs).encode(), b"")
            if path.endswith("/jobs?per_page=100"):
                return subprocess.CompletedProcess(args, 0, json.dumps(jobs).encode(), b"")
            return subprocess.CompletedProcess(args, 1, b"", b"gh: Not Found (HTTP 404)")

        rows, read, unread = fh.failed_cases(ci.Gh("owner/name", run=gh_run), "main", 10)
        self.assertEqual((rows, read, unread), ([], 2, 2))
        text = "\n".join(fh.describe_failed(rows, read, "main", unread))
        self.assertIn("0 ctest cases failed in a job log of the last 2 commits, 2 red runs", text)
        self.assertIn("not a clean window", text)
        out = io.StringIO()
        with mock.patch.dict(os.environ, {usage_log.ENV: "off"}), \
                mock.patch.object(cli.review, "project", lambda name: SimpleNamespace(name="h", github="o/n", github_host="github.com")), \
                mock.patch.object(ci.subprocess, "run", gh_run), contextlib.redirect_stdout(out):
            status = cli.run(["flake-history", "--json"])
        self.assertEqual((status, json.loads(out.getvalue())["unread_runs"]), (1, 2))


class CommandTest(unittest.TestCase):
    def setUp(self):
        for patch in (mock.patch.dict(os.environ, {usage_log.ENV: "off"}),
                      mock.patch.object(cli.review, "project", lambda name: SimpleNamespace(
                          name="havne", github="owner/name", github_host="github.com"))):
            patch.start()
            self.addCleanup(patch.stop)

    def call(self, *argv: str, fake: FakeGh | None = None):
        out, err = io.StringIO(), io.StringIO()
        with mock.patch.object(ci.subprocess, "run", fake or FakeGh()), \
                contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            status = cli.run(["flake-history", *argv])
        return status, out.getvalue(), err.getvalue()

    def test_a_red_in_the_window_exits_1_and_its_digest_fits_about_1_kb(self):
        status, out, _ = self.call(CASE, "--project", "havne")
        self.assertEqual(status, 1)
        self.assertLess(len(out.encode("utf-8")), 1800)
        self.assertIn("first red: b1b22868", out)
        self.assertIn("draft for scripts/known-flakes.txt (not written", out)

    def test_a_job_with_no_red_exits_0_and_drafts_nothing(self):
        status, out, _ = self.call("core-and-tests")
        self.assertEqual(status, 0)
        self.assertIn("first red: none", out)
        self.assertNotIn("draft for", out)

    def test_json_carries_the_states_the_first_red_and_the_pr_answer(self):
        status, out, _ = self.call(CASE, "--json", "--runs", "6")
        data = json.loads(out)
        self.assertEqual((status, data["kind"], len(data["commits"])), (1, "case", 6))
        self.assertEqual(data["first_red"]["sha"][:8], "b1b22868")
        self.assertEqual(data["pr_ci"], [{"job": "win-coverage", "runs_it": False, "ran": 0, "seen": 3,
                                          "newest_run": None}])
        self.assertTrue(data["draft"].startswith(CASE))

    def test_runs_past_the_cap_read_the_cap_and_say_so(self):
        clean = history("core-and-tests")
        with mock.patch.object(fh, "find", return_value=clean) as find:
            status, out, err = self.call("core-and-tests", "--runs", "40")
        self.assertEqual((status, find.call_args.args[3]), (0, fh.MAX_RUNS))
        self.assertIn("--runs 40 is past 30: reading 30", err)
        self.assertIn("first red: none", out)

    def test_a_clean_case_exits_0_and_no_target_lists_the_failed_cases(self):
        status, out, _ = self.call("NoSuchTest.case")
        self.assertEqual(status, 0)
        self.assertIn("first red: none", out)
        status, out, _ = self.call("--kind", "case")
        self.assertEqual(status, 1)
        self.assertIn(f"  {CASE}: red on 3 of", out)
        self.assertLess(len(out.encode("utf-8")), 1800)

    def test_misuse_exits_2_and_names_the_fix(self):
        cases = [(("x", "--runs", "0"), "--runs is 1 to 30"),
                 (("--kind", "job"), "--kind job needs a job's name"),
                 (("x", "--branch", "nope"), "name the branch with --branch")]
        for argv, text in cases:
            with self.subTest(argv=argv):
                status, _, err = self.call(*argv)
                self.assertEqual(status, 2)
                self.assertIn(text, err)

    def test_it_only_reads_and_its_usage_line_counts_what_gh_returned(self):
        fake = FakeGh()
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "usage.jsonl"
            with mock.patch.dict(os.environ, {usage_log.ENV: str(path)}):
                self.call("core-and-tests", "--caller", "havne1", fake=fake)
            entry = json.loads(path.read_text(encoding="utf-8").splitlines()[-1])
        self.assertEqual((entry["command"], entry["caller"]), ("flake-history", "havne1"))
        self.assertGreater(entry["in_bytes"], 10000)
        self.assertTrue(all(p.startswith("actions/") for p in fake.paths))


if __name__ == "__main__":
    unittest.main()
