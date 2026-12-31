"""The agent tools' ci digest on gh answers and job logs recorded from Havne's CI (docs/fixtures/agent_ci)."""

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
from types import SimpleNamespace
from unittest import mock
from urllib.parse import quote

REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from agent_tools import __main__ as cli  # noqa: E402
from agent_tools import ci, ci_found, usage_log  # noqa: E402

FIXTURES = REPO_ROOT / "docs" / "fixtures" / "agent_ci"
RED_RUN = "47475688241"
RUNS_PATH = "actions/runs?branch=fix%2Fv091-flash-journal-identity&per_page=100"
MAIN_RUN = "49177475669"
MAIN_SHA = "6d9518138e2e34fa406c0c35903501bd43266b80"


def fixture(name: str) -> bytes:
    return (FIXTURES / name).read_bytes()


def recorded_job(run: str, job_id: int) -> tuple[dict, list[str]]:
    jobs = json.loads(fixture(f"jobs_{run}.json"))["jobs"]
    job = next(j for j in jobs if j["id"] == job_id)
    return job, [j["name"] for j in jobs if ci.failing(j) and j["id"] != job_id]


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

    def test_each_job_type_prints_the_lines_that_name_its_failure(self):
        flake_stderr = "flake gate stderr: FAKE_J2534_DLL_PATH is not set: run this test through ctest"
        cases = [
            ("flake_gate, one binary crashed", 151194415815,
             ["flake gate case: J2534QueryParamTest.MalformedQueriesRejectedAtSessionCreate", flake_stderr]),
            ("flake_gate, two binaries crashed", 150998302837,
             ["flake gate case: J2534QueryParamTest.MalformedQueriesRejectedAtSessionCreate",
              "flake gate case: J2534SurrogateTest.ACloseNamesHowTheChildEnded", flake_stderr]),
            ("docs_size", 151266639523,
             ["FAIL docs/surrogate.md: 304 lines, the cap is 300: cut it or split by purpose"]),
            ("clang-tidy, a function past the threshold", 145493564634,
             ["tidy FAIL 1 function(s) past a size threshold (80 lines, cognitive complexity 40) and not "
              "in scripts/tidy-size-baseline.txt:", "cli/operation_lines.h  operation_services  (81 lines)"]),
            ("clang-tidy, a listed function grew", 151237354185,
             ['tidy FAIL 1 listed function(s) of scripts/tidy-size-baseline.txt grew (lines/complexity, '
              '"-" within the threshold):', "cli/usage.cpp  usage  273/- -> 282/-"]),
            ("gtest", 151287213558,
             ["tests/test_socketcan_clock.cpp:158: Failure", "Expected equality of these values:",
              "c.status", "Which is: 7", "ECUIO_ERR_BAD_URI", "Which is: 12"]),
            ("a test of no known type", 145483074058, []),
            ("a build error", 145534586395, []),
        ]
        for name, job_id, found in cases:
            with self.subTest(name):
                text = (FIXTURES / f"job_{job_id}.txt").read_text(encoding="utf-8")
                job = {"name": "j", "id": job_id, "status": "completed", "conclusion": "failure",
                       "steps": []}
                self.assertEqual(ci.digest_job(job, text, []).found, found)

    def test_a_flake_gate_failing_case_is_named_from_the_summary_line(self):
        lines = ["flake gate: test_a x20: ATest.One ATest.Two",
                 "flake gate: failed under --gtest_repeat=20 --gtest_shuffle: ATest.Two"]
        self.assertEqual(ci_found.flake_gate(lines), ["flake gate case: ATest.Two"])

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

    def test_a_dependency_fetch_failure_is_infra_and_a_missing_class_stays_real(self):
        stamp = "2026-12-14T01:00:00.0000000Z "
        cases = [
            ("infra", ["Execution failed for task ':app:checkDebugAarMetadata'.",
                       "> Could not resolve all artifacts for configuration ':app:debugCompileClasspath'."]),
            ("infra", ["> Could not resolve all files for configuration ':app:debugRuntimeClasspath'.",
                       "   > Could not find org.jetbrains.kotlin:kotlin-stdlib:2.0.0."]),
            ("infra", ["> Could not GET 'https://repo.maven.apache.org/maven2/a.pom'. Received status 503"]),
            ("real", ["e: Main.kt:3:1 Could not find class org.jetbrains.kotlin.Missing"]),
            ("real", ["Execution failed for task ':app:compileDebugKotlin'.",
                      "> Could not find class org.jetbrains.kotlin.Missing in the sources"]),
        ]
        for kind, body in cases:
            with self.subTest(body=body[0]):
                job = {"name": "android", "id": 1, "status": "completed", "conclusion": "failure",
                       "steps": [{"name": "Build debug APK", "conclusion": "failure"}]}
                lines = ["##[group]Run ./gradlew assembleDebug", "##[endgroup]", *body,
                         "##[error]Process completed with exit code 1."]
                text = "\n".join(stamp + x for x in lines)
                self.assertEqual(ci.digest_job(job, text, []).kind, kind)


    def test_a_network_failure_is_infra_in_a_build_or_a_step_and_a_compile_error_stays_real(self):
        stamp = "2026-12-18T19:59:46.0000000Z "
        fetch = ["configure   FAIL    20 s  see D:/a/_temp/havne-logs/coverage/configure.log",
                 "CMake Error at C:/Program Files/CMake/share/cmake-4.5/Modules/FetchContent.cmake:1933 (message):",
                 "CMake Error at googletest-subbuild/googletest-populate-prefix/tmp/googletest-populate-gitclone.cmake:55 (message):"]
        cases = [
            ("infra", "Measure coverage", fetch),
            ("real", "Measure coverage", [fetch[0], "CMake Error at CMakeLists.txt:12 (message):"]),
            ("real", "Measure coverage", ["core/src/a.cpp(9): error C2065: 'x': undeclared identifier", fetch[2]]),
            ("infra", "Install packages", ["E: Failed to fetch http://archive.ubuntu.com/ubuntu/pool/a.deb  403  Forbidden [IP: host 80]"]),
            ("infra", "Install packages", ["Err:1 http://archive.ubuntu.com/ubuntu jammy InRelease", "  403  Forbidden [IP: host 80]"]),
            ("infra", "Fetch tools", ["curl: (7) Failed to connect to github.com port 443 after 55 ms: Connection refused"]),
            ("infra", "Fetch tools", ["fatal: unable to connect", "SSL_ERROR_SYSCALL in connection to objects.githubusercontent.com:443"]),
            ("infra", "Fetch tools", ["The job was not acquired by Runner of type hosted even after multiple attempts"]),
            ("other", "Fetch tools", ["error: 403 Forbidden for the signing key"]),
        ]
        for kind, step, body in cases:
            with self.subTest(body=body[-1][:50]):
                job = {"name": "j", "id": 1, "status": "completed", "conclusion": "failure",
                       "steps": [{"name": step, "conclusion": "failure"}]}
                lines = ["##[group]Run ./ci.sh", "##[endgroup]", *body, "##[error]Process completed with exit code 1."]
                text = "\n".join(stamp + x for x in lines)
                self.assertEqual(ci.digest_job(job, text, []).kind, kind)

    def test_a_failed_job_that_ran_no_step_is_infra_without_a_log(self):
        for steps, kind in [([], "infra"), (None, "other"), ([{"name": "Build", "conclusion": "failure"}], "other")]:
            with self.subTest(steps=steps):
                job = {"name": "j", "id": 1, "status": "completed", "conclusion": "failure"}
                if steps is not None:
                    job["steps"] = steps
                self.assertEqual(ci.read_kind(job, None, []), kind)
                self.assertEqual(ci.digest_job(job, None, []).kind, kind)

    def test_a_failed_job_whose_log_is_missing_is_other_never_infra_to_rerun(self):
        job = {"name": "j", "id": 1, "status": "completed", "conclusion": "failure",
               "steps": [{"name": "Run ctest", "conclusion": "failure"}]}
        for text in (None, ""):
            with self.subTest(text=text):
                got = ci.digest_job(job, text, [])
                self.assertEqual((got.kind, got.line.startswith(ci.NO_LOGS)), ("other", True))
        self.assertEqual(ci.digest_job({**job, "conclusion": "cancelled"}, None, []).kind, "infra")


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
        with mock.patch.object(ci.subprocess, "run", fake), mock.patch.object(cli, "_ci_host", return_value="github.com"), \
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
        self.assertIn("[other] macos-build (1/2): no logs (job failure)", out)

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
        answers = {k: v for k, v in self.answers([]).items() if k != "pulls/86"}
        status, out, err = self.call(FakeGh(answers))
        self.assertEqual((status, out), (2, ""))
        self.assertIn("pass --repo OWNER/NAME or --project NAME", err)

    def test_no_runs_yet_is_a_state_with_its_own_exit_and_next_step(self):
        status, out, err = self.call(FakeGh(self.answers([])))
        self.assertEqual((status, err), (ci.NO_RUNS, ""))
        self.assertIn("no workflow runs yet on fix/v091-flash-journal-identity", out)
        self.assertIn("gh run list --branch fix/v091-flash-journal-identity", out)
        _, raw, _ = self.call(FakeGh(self.answers([])), "--json")
        self.assertEqual(json.loads(raw)["workflows"], [])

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


class ReposGh(FakeGh):
    """gh answering per repository: GH_REPO's, or the checkout's ("here")."""

    def __init__(self, by_repo: dict):
        super().__init__({})
        self.by_repo = by_repo

    def __call__(self, args, env=None, **kw):
        self.answers = self.by_repo.get((env or {}).get("GH_REPO") or "here", {})
        return super().__call__(args, **kw)


class CallShapeTest(unittest.TestCase):
    RUN = "48831687683"
    BRANCH = "fix/v091-flash-journal-identity"

    def setUp(self):
        log = mock.patch.dict(os.environ, {usage_log.ENV: "off"})
        log.start()
        self.addCleanup(log.stop)
        found = mock.patch.object(cli.review, "project",
                                  lambda name: SimpleNamespace(github="owner/name", github_host="github.com"))
        found.start()
        self.addCleanup(found.stop)

    def answers(self, run_pulls=None) -> dict:
        runs = json.loads(fixture("runs_86.json"))["workflow_runs"]
        out = {"pulls/86": fixture("pull_86.json"),
               RUNS_PATH: json.dumps({"workflow_runs": runs}).encode("utf-8"),
               f"actions/runs/{RED_RUN}/jobs?per_page=100": fixture(f"jobs_{RED_RUN}.json")}
        if run_pulls is not None:
            run = {"id": int(self.RUN), "head_branch": self.BRANCH, "pull_requests": run_pulls,
                   "head_repository": {"owner": {"login": "owner"}}}
            out[f"actions/runs/{self.RUN}"] = json.dumps(run).encode("utf-8")
            out[f"pulls?head=owner:{quote(self.BRANCH, safe='')}&state=all&per_page=1"] = (
                json.dumps([{"number": 86}] if not run_pulls else []).encode("utf-8"))
        return out

    def call(self, by_repo: dict, *argv: str):
        out, err = io.StringIO(), io.StringIO()
        with mock.patch.object(ci.subprocess, "run", ReposGh(by_repo)), \
                contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            status = cli.run(["ci", *argv])
        return status, out.getvalue(), err.getvalue()

    def test_a_pull_request_is_named_by_number_hash_or_url_and_a_run_by_id_or_url(self):
        cases = [("225", ci.Target(225)), ("#225", ci.Target(225)),
                 ("https://github.com/o/havne/pull/225", ci.Target(225, "o/havne")),
                 ("https://github.com/o/havne/pull/225/files#diff", ci.Target(225, "o/havne")),
                 ("https://github.com/o/havne/actions/runs/4883/job/1", ci.Target(4883, "o/havne", True)),
                 ("6d951813", ci.Target(0, sha="6d951813")),
                 ("6D9518138E2E34FA406C0C35903501BD43266B80",
                  ci.Target(0, sha="6d9518138e2e34fa406c0c35903501bd43266b80")),
                 ("https://github.com/o/havne/commit/6d951813", ci.Target(0, "o/havne", sha="6d951813")),
                 ("1234567", ci.Target(1234567))]
        for text, want in cases:
            with self.subTest(text):
                self.assertEqual(ci.target(text), want)

    def test_each_common_call_shape_answers(self):
        here_has_none = {"here": {}, "owner/name": self.answers()}
        cases = [
            ("hash", {"owner/name": self.answers()}, ["#86", "--repo", "owner/name"], ""),
            ("url", {"owner/name": self.answers()}, ["https://github.com/owner/name/pull/86"], ""),
            ("project", {"owner/name": self.answers()}, ["86", "--project", "havne", "--json"], ""),
            ("another checkout", here_has_none, ["86"], "read from owner/name"),
            ("run id", {"here": {}, "owner/name": self.answers([{"number": 86}])}, [self.RUN],
             f"run {self.RUN} is pull request 86's"),
            ("dispatched run", {"owner/name": self.answers([])}, [self.RUN, "--repo", "owner/name"],
             f"run {self.RUN} is pull request 86's"),
        ]
        for name, by_repo, argv, note in cases:
            with self.subTest(name):
                status, out, err = self.call(by_repo, *argv)
                self.assertEqual((status, err), (0, ""))
                text = "\n".join(json.loads(out)["digest"]) if "--json" in argv else out
                self.assertTrue(text.startswith("ci #86 "), text)
                self.assertIn(note, text)
                self.assertEqual("pass --superseded" in text, "run" not in name, text)

    def test_every_refusal_names_the_fix(self):
        cases = [("branch", {}, ["fix/x"], "N, #N or its URL"),
                 ("nowhere", {"here": {}, "owner/name": {}}, ["999"],
                  "pass --repo OWNER/NAME or --project NAME"),
                 ("commit nowhere", {"here": {}, "owner/name": {}}, ["abcdef1"],
                  "pass --repo OWNER/NAME or --project NAME")]
        for name, by_repo, argv, fix in cases:
            with self.subTest(name):
                status, out, err = self.call(by_repo, *argv)
                self.assertEqual((status, out), (2, ""))
                self.assertIn(fix, err)

    def test_a_run_of_no_pull_request_still_names_its_log_to_the_commands_that_need_one(self):
        gh = ci.Gh("owner/name", run=FakeGh(self.main_answers()))
        with self.assertRaises(ci.NoPull) as caught:
            ci.locate([gh], ci.Target(int(MAIN_RUN), run=True))
        self.assertIn(f"gh run view {MAIN_RUN} --log-failed", str(caught.exception))

    def main_answers(self) -> dict:
        return {f"actions/runs/{MAIN_RUN}": fixture(f"run_{MAIN_RUN}.json"),
                "pulls?head=erickramer42:main&state=all&per_page=1": b"[]",
                f"actions/runs/{MAIN_RUN}/jobs?per_page=100": fixture(f"jobs_{MAIN_RUN}.json"),
                "actions/jobs/151287213558/logs": fixture("job_151287213558.txt"),
                f"commits/{MAIN_SHA[:8]}": fixture(f"commit_{MAIN_SHA[:8]}.json"),
                f"commits/{MAIN_SHA}": fixture(f"commit_{MAIN_SHA[:8]}.json"),
                f"actions/runs?head_sha={MAIN_SHA}&per_page=100": fixture(f"runs_{MAIN_SHA[:8]}.json")}

    def test_a_run_of_no_pull_request_and_a_commit_on_main_are_read_by_their_runs(self):
        by_repo = {"owner/name": self.main_answers()}
        head = f"at {MAIN_SHA[:12]}: "
        cases = [("run id", [MAIN_RUN, "--repo", "owner/name"], f"ci run {MAIN_RUN} main {head}1 workflows",
                  f"(run {MAIN_RUN} belongs to no pull request)"),
                 ("run url", [f"https://github.com/owner/name/actions/runs/{MAIN_RUN}"],
                  f"ci run {MAIN_RUN} main {head}1 workflows", f"(run {MAIN_RUN} belongs"),
                 ("short sha", [MAIN_SHA[:8], "--repo", "owner/name"],
                  f"ci commit {MAIN_SHA[:8]} main {head}2 workflows", ""),
                 ("full sha", [MAIN_SHA, "--repo", "owner/name"],
                  f"ci commit {MAIN_SHA[:8]} main {head}2 workflows", ""),
                 ("commit url", [f"https://github.com/owner/name/commit/{MAIN_SHA}"],
                  f"ci commit {MAIN_SHA[:8]} main {head}2 workflows", "")]
        for name, argv, header, note in cases:
            with self.subTest(name):
                status, out, err = self.call(by_repo, *argv)
                self.assertEqual((status, err), (1, ""))
                self.assertTrue(out.startswith(header), out)
                self.assertIn(note, out)
                self.assertIn(f"CI: failure, run {MAIN_RUN} at the head", out)
                self.assertIn("  [real] core-and-tests: Failed SocketCanTest.TheUriIsCheckedBeforeAnyInterface:",
                              out)
                self.assertIn("    > Expected equality of these values:\n    > c.status\n    > Which is: 7\n"
                              "    > ECUIO_ERR_BAD_URI\n    > Which is: 12\n", out)
                self.assertIn("[other] core-sanitizers (2/2): no logs (job failure)", out)

    def test_json_names_the_commit_not_a_pull_request(self):
        status, out, _ = self.call({"owner/name": self.main_answers()}, MAIN_SHA[:8], "--repo",
                                   "owner/name", "--json")
        answer = json.loads(out)
        self.assertEqual((status, answer["pull"], answer["target"], answer["head"]),
                         (1, None, f"commit {MAIN_SHA[:8]}", MAIN_SHA))


if __name__ == "__main__":
    unittest.main()
