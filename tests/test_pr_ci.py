"""Tests of CI results pushed to waiting sessions (ADR-0013): the waiter line, conditional asks, results once, supersession and routing."""

import clean_env  # noqa: F401  # isort: skip
import contextlib
import hashlib
import io
import json
import os
import subprocess
import sys
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

TESTS = Path(__file__).resolve().parent
for p in (TESTS.parent, TESTS):
    if str(p) not in sys.path:
        sys.path.insert(0, str(p))

from tasks import infra_rerun, lane_route, pr_ci, pr_notify  # noqa: E402
from tasks.__main__ import main  # noqa: E402
from tasks.board import Board  # noqa: E402
from tasks.pr_github import GitHub  # noqa: E402

SHA, NEXT = "a" * 40, "b" * 40
T0 = datetime(2026, 12, 4, 12, 0, tzinfo=timezone.utc)


def run(rid, flow, sha=SHA, status="completed", conclusion="success",
        created="2026-12-04T12:01:00Z", event="push"):
    return {"id": rid, "workflow_id": flow, "name": f"wf{flow}", "head_sha": sha,
            "status": status, "conclusion": conclusion if status == "completed" else None,
            "created_at": created, "run_attempt": 1, "event": event}


class FakeRuns:
    """Stands in for subprocess.run of gh: a branch's workflow runs with an
    ETag that answers 304 while they are unchanged, and each run's jobs."""

    def __init__(self):
        self.runs, self.jobs, self.calls, self.status = [], {}, [], None
        self.logs, self.reruns = {}, []

    def __call__(self, args, input=None, capture_output=True, env=None, check=False, timeout=None):
        self.calls.append(list(args))
        path = args[-1]
        if "/jobs?" in path:
            jobs = self.jobs[int(path.split("/runs/")[1].split("/")[0])]
            out = json.dumps({"total_count": len(jobs), "jobs": jobs}).encode()
            return SimpleNamespace(returncode=0, stdout=out, stderr=b"")
        if path.endswith("/rerun-failed-jobs"):
            self.reruns.append(int(path.split("/runs/")[1].split("/")[0]))
            return SimpleNamespace(returncode=0, stdout=b"", stderr=b"")
        if path.endswith("/logs"):
            text = self.logs.get(int(path.split("/jobs/")[1].split("/")[0]))
            if text is None:
                return SimpleNamespace(returncode=1, stdout=b"", stderr=b"gh: HTTP 404")
            return SimpleNamespace(returncode=0, stdout=text.encode(), stderr=b"")
        if self.status:
            return SimpleNamespace(returncode=1, stdout=f"HTTP/2.0 {self.status}\r\n\r\n".encode(),
                                   stderr=f"gh: HTTP {self.status}".encode())
        body = json.dumps({"total_count": len(self.runs), "workflow_runs": self.runs})
        etag = self.etag()
        if f"If-None-Match: {etag}" in args:
            return SimpleNamespace(returncode=1, stdout=b"HTTP/2.0 304 Not Modified\r\n\r\n",
                                   stderr=b"gh: HTTP 304")
        out = f"HTTP/2.0 200 OK\r\nContent-Type: application/json\r\nEtag: {etag}\r\n\r\n{body}"
        return SimpleNamespace(returncode=0, stdout=out.encode(), stderr=b"")

    def etag(self):
        body = json.dumps({"total_count": len(self.runs), "workflow_runs": self.runs})
        return f'W/"{hashlib.sha1(body.encode()).hexdigest()}"'

    def asks(self):
        return [c for c in self.calls if "/jobs?" not in c[-1]]


class CiTestCase(unittest.TestCase):

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.tmp = Path(tmp.name)
        self.own, self.fallback = self.tmp / "lane.inbox.json", self.tmp / "havne1.inbox.json"
        self.projects = self.tmp / "projects.json"
        self.projects.write_text(json.dumps({"projects": {"demo": {
            "github": "o/demo", "notify": {"inbox_file": str(self.fallback)}}}}),
            encoding="utf-8")
        self.board = Board(self.tmp / "records" / "tasks", self.projects)
        self.save(self.own, "pipe-own", T0 - timedelta(hours=1))
        self.save(self.fallback, "pipe-havne1", T0 - timedelta(hours=1))
        self.gh, self.sent, self.closed = FakeRuns(), [], set()
        self.lanes = {}

    def save(self, where, socket, when):
        pr_notify.write_inbox(where, {pr_notify.SOCKET_VAR: socket, pr_notify.TOKEN_VAR: "tok"},
                              when)

    def wait(self, sha=SHA, branch="dev", **kw):
        pr_ci.register(self.board, "demo",
                       pr_ci.waiter(str(self.own), branch, sha, kw.get("run_id"), T0,
                                    kw.get("dispatch", False)))

    def poll(self, minutes=1):
        def send(address, data):
            if address in self.closed:
                raise FileNotFoundError(2, "gone")
            self.sent.append((address, [json.loads(x)["message"]["content"]
                                        for x in data.decode("utf-8").splitlines()[1:]]))
        with mock.patch.object(pr_notify, "send", side_effect=send),                 mock.patch.object(lane_route, "inbox_of", return_value=self.lanes.get):
            return pr_ci.poll(self.board, "demo", lambda: GitHub("o/demo", "tok", run=self.gh),
                              now=lambda: T0 + timedelta(minutes=minutes))

    def waiting(self):
        where = pr_ci.waiters_path(self.board, "demo")
        return [json.loads(x) for x in where.read_text(encoding="utf-8").splitlines()]


class WaiterTests(CiTestCase):

    def cli(self, *args):
        env = {"LLMORCH_RECORDS_DIR": str(self.tmp / "records"),
               "LLMORCH_PROJECTS_FILE": str(self.projects)}
        out = io.StringIO()
        with mock.patch.dict(os.environ, env), contextlib.redirect_stdout(out):
            code = main(list(args))
        return code, json.loads(out.getvalue())

    def test_the_waiter_line_and_the_fields_it_refuses(self):
        code, out = self.cli("ci-wait", "--project", "demo", "--session", str(self.own),
                             "--branch", "feat/x", "--sha", SHA, "--run-id", "42")
        self.assertEqual(code, 0, out)
        line = self.waiting()[0]
        self.assertEqual(sorted(line), ["branch", "registered_utc", "run_id", "session", "sha"])
        self.assertEqual((line["session"], line["branch"], line["sha"], line["run_id"]),
                         (str(self.own), "feat/x", SHA, 42))
        for name, session, sha in (("a short sha", str(self.own), SHA[:12]),
                                   ("an upper-case sha", str(self.own), SHA.upper()),
                                   ("a relative session", "lane.inbox.json", SHA)):
            with self.subTest(name):
                code, out = self.cli("ci-wait", "--project", "demo", "--session", session,
                                     "--branch", "dev", "--sha", sha)
                self.assertEqual(code, 1)
                self.assertEqual(len(self.waiting()), 1)

    def test_the_hook_saves_a_session_to_its_own_inbox_file(self):
        with mock.patch.dict(os.environ, {pr_notify.SOCKET_VAR: "pipe-x",
                                          pr_notify.TOKEN_VAR: "tok"}):
            code, _ = self.cli("pr-notify-inbox", "--project", "demo", "--to",
                               str(self.tmp / "x.inbox.json"))
            self.assertEqual(code, 0)
            self.assertEqual(self.cli("pr-notify-inbox", "--project", "demo", "--to",
                                      "x.inbox.json")[0], 1)
        self.assertEqual(pr_notify.read_inbox(self.tmp / "x.inbox.json")[0]["socket"], "pipe-x")
        self.assertEqual(pr_notify.read_inbox(self.fallback)[0]["socket"], "pipe-havne1")


class ResultTests(CiTestCase):

    def test_nothing_waiting_asks_github_nothing(self):
        def github():
            raise AssertionError("asked GitHub")
        self.assertEqual(pr_ci.poll(self.board, "demo", github), [])

    def test_a_finished_commit_sends_its_result_once(self):
        older_red = run(9, 1, conclusion="failure", created="2026-12-04T12:00:30Z")
        cases = [
            ("green", [older_red, run(11, 1), run(12, 2, conclusion="skipped")], {},
             f"CI 11,12 dev@{SHA[:12]}: green"),
            ("red", [run(11, 1, conclusion="failure"), run(12, 2)],
             {11: [{"name": "build (linux)", "status": "completed", "conclusion": "failure",
                    "steps": [{"name": "Build", "conclusion": "failure"}]},
                   {"name": "lint", "status": "completed", "conclusion": "success"}]},
             f"CI 11,12 dev@{SHA[:12]}: red: build (linux)"),
            ("red with no failed job", [run(11, 1, conclusion="startup_failure")], {11: []},
             f"CI 11 dev@{SHA[:12]}: red: run 11 startup_failure"),
        ]
        for name, runs, jobs, said in cases:
            with self.subTest(name):
                self.setUp()
                self.gh.runs, self.gh.jobs = runs, jobs
                self.wait()
                self.assertEqual(self.poll(), [f"sent: {said}"])
                self.assertEqual(self.sent, [("pipe-own", [said]),
                                             ("pipe-havne1", [f"for lane.inbox.json: {said}"])])
                self.assertEqual(self.waiting(), [])
                asked = len(self.gh.calls)
                self.assertEqual(self.poll(2), [])
                self.assertEqual((len(self.sent), len(self.gh.calls)), (2, asked))

    def test_a_run_failing_only_infra_jobs_is_rerun_once_and_told_when_the_rerun_ends(self):
        infra = "\n".join(["2026-12-14T01:00:00.0000000Z ##[group]Run ./gradlew build",
                           "2026-12-14T01:00:00.0000000Z ##[endgroup]",
                           "2026-12-14T01:00:01.0000000Z > Could not resolve all artifacts for configuration ':a'.",
                           "2026-12-14T01:00:02.0000000Z ##[error]Process completed with exit code 1."])
        crash = infra.replace("> Could not resolve all artifacts for configuration ':a'.", "tests failed: 3")
        failed = [{"id": 501, "name": "android", "status": "completed", "conclusion": "failure",
                   "steps": [{"name": "Build", "conclusion": "failure"}]}]
        again = dict(run(11, 1, conclusion="failure"), run_attempt=2)
        cases = [
            ("infra, then green", failed, {501: infra}, dict(run(11, 1), run_attempt=2), "green"),
            ("infra, then red", failed, {501: infra}, again, "red after one infra rerun: android"),
        ]
        for name, jobs, logs, ended, said in cases:
            with self.subTest(name):
                self.setUp()
                self.gh.runs, self.gh.jobs, self.gh.logs = [run(11, 1, conclusion="failure")], {11: jobs}, logs
                self.wait()
                self.assertEqual((self.poll(1), self.gh.reruns, self.sent), ([], [11], []))
                self.assertEqual((self.poll(2), self.gh.reruns, self.sent, len(self.waiting())), ([], [11], [], 1))
                self.gh.runs = [dict(run(11, 1, status="in_progress"), run_attempt=2)]
                self.assertEqual((self.poll(3), self.gh.reruns, self.sent), ([], [11], []))
                self.gh.runs = [ended]
                self.assertEqual(self.poll(4), [f"sent: CI 11 dev@{SHA[:12]}: {said}"])
                self.assertEqual((self.poll(5), self.gh.reruns, self.waiting()), ([], [11], []))
        with self.subTest("a restart keeps the record"):
            self.setUp()
            self.gh.runs, self.gh.jobs, self.gh.logs = [run(11, 1, conclusion="failure")], {11: failed}, {501: infra}
            self.wait()
            self.poll(1)
            self.gh.runs = [dict(run(11, 1, conclusion="failure"), run_attempt=2)]
            self.assertEqual(self.poll(2), [f"sent: CI 11 dev@{SHA[:12]}: red after one infra rerun: android"])
            self.assertEqual(self.gh.reruns, [11])
        mixed = failed + [{"id": 502, "name": "tests", "status": "completed", "conclusion": "failure",
                           "steps": [{"name": "Run tests", "conclusion": "failure"}]}]
        for name, jobs, logs in [("infra and real", mixed, {501: infra, 502: crash}),
                                 ("real alone", mixed[1:], {502: crash}),
                                 ("a log gh cannot read", failed, {})]:
            with self.subTest(name):
                self.setUp()
                self.gh.runs, self.gh.jobs, self.gh.logs = [run(11, 1, conclusion="failure")], {11: jobs}, logs
                self.wait()
                got = self.poll(1)
                self.assertEqual(self.gh.reruns, [])
                self.assertEqual(got, [f"sent: CI 11 dev@{SHA[:12]}: red: {', '.join(j['name'] for j in jobs)}"])

    def test_a_run_another_watcher_reran_is_waited_on_and_not_rerun_again(self):
        infra = "\n".join(["2026-12-14T01:00:00.0000000Z ##[group]Run ./gradlew build",
                           "2026-12-14T01:00:00.0000000Z ##[endgroup]",
                           "2026-12-14T01:00:01.0000000Z > Could not resolve all artifacts for configuration ':a'.",
                           "2026-12-14T01:00:02.0000000Z ##[error]Process completed with exit code 1."])
        failed = [{"id": 501, "name": "android", "status": "completed", "conclusion": "failure",
                   "steps": [{"name": "Build", "conclusion": "failure"}]}]
        self.gh.runs, self.gh.jobs, self.gh.logs = [run(11, 1, conclusion="failure")], {11: failed}, {501: infra}
        infra_rerun.Reran(pr_ci._file(self.board, "demo", "reran.json")).claim([run(11, 1, conclusion="failure")])
        self.wait()
        self.assertEqual((self.poll(1), self.gh.reruns, self.sent, len(self.waiting())), ([], [], [], 1))
        self.gh.runs = [dict(run(11, 1, conclusion="failure"), run_attempt=2)]
        self.assertEqual(self.poll(2), [f"sent: CI 11 dev@{SHA[:12]}: red after one infra rerun: android"])
        self.assertEqual(self.gh.reruns, [])

    def test_a_roll_up_whose_log_is_not_yet_readable_waits_for_it_and_is_red_once_the_grace_passes(self):
        cancelled = {"id": 501, "name": "win-build-prune", "status": "completed", "conclusion": "cancelled",
                     "completed_at": "2026-12-04T12:00:20Z",
                     "steps": [{"name": "Run actions/checkout", "conclusion": "cancelled"}]}
        gate = {"id": 502, "name": "ci-result", "status": "completed", "conclusion": "failure",
                "completed_at": "2026-12-04T12:00:30Z", "steps": [{"name": "Judge", "conclusion": "failure"}]}
        rollup = "\n".join(["2026-12-04T12:00:30.0000000Z ##[group]Run python3 scripts/ci_result.py",
                            "2026-12-04T12:00:30.0000000Z ##[endgroup]",
                            "2026-12-04T12:00:31.0000000Z FAILED   win-build-prune: completed cancelled",
                            "2026-12-04T12:00:32.0000000Z ##[error]Process completed with exit code 1."])
        self.gh.runs, self.gh.jobs = [run(11, 1, conclusion="failure")], {11: [cancelled, gate]}
        with self.subTest("readable in a later pass"):
            self.wait()
            self.assertEqual((self.poll(1), self.gh.reruns, self.sent, len(self.waiting())), ([], [], [], 1))
            self.gh.logs = {502: rollup}
            self.assertEqual((self.poll(2), self.gh.reruns, self.sent, len(self.waiting())), ([], [11], [], 1))
        with self.subTest("never readable"):
            self.setUp()
            self.gh.runs, self.gh.jobs = [run(11, 1, conclusion="failure")], {11: [cancelled, gate]}
            self.wait()
            self.assertEqual((self.poll(1), self.gh.reruns), ([], []))
            self.assertEqual(self.poll(15), [f"sent: CI 11 dev@{SHA[:12]}: red: win-build-prune, ci-result"])
            self.assertEqual(self.gh.reruns, [])

    def test_a_failed_run_whose_jobs_were_all_canceled_is_told_once_and_red_when_it_repeats(self):
        def job(jid, name, conclusion):
            return {"id": jid, "name": name, "status": "completed", "conclusion": conclusion,
                    "steps": [{"name": "Build", "conclusion": conclusion}]}
        twice = f"sent: CI 11 dev@{SHA[:12]}: red after one infra rerun, jobs canceled twice: macos"
        cases = [
            ("canceled only", [job(501, "macos", "cancelled")], [twice]),
            ("two canceled", [job(501, "macos", "cancelled"), job(502, "macos (2/2)", "cancelled")],
             [twice.replace("macos", "macos, macos (2/2)")]),
            ("failed beside canceled", [job(501, "android", "failure"), job(502, "macos", "cancelled")],
             [f"sent: CI 11 dev@{SHA[:12]}: red: android, macos"]),
            ("timed out beside canceled", [job(501, "android", "timed_out"), job(502, "macos", "cancelled")],
             [f"sent: CI 11 dev@{SHA[:12]}: red after one infra rerun: android, macos"]),
        ]
        for name, jobs, want in cases:
            with self.subTest(name):
                self.setUp()
                self.gh.runs, self.gh.jobs = [run(11, 1, conclusion="failure")], {11: jobs}
                self.wait()
                got = self.poll(1)
                if self.gh.reruns:
                    self.assertEqual((got, self.sent), ([], []))
                    self.gh.runs = [dict(run(11, 1, conclusion="failure"), run_attempt=2)]
                    got = self.poll(2)
                self.assertEqual((got, len(self.waiting())), (want, 0))
        with self.subTest("canceled only, then the rerun passes"):
            self.setUp()
            self.gh.runs, self.gh.jobs = [run(11, 1, conclusion="failure")], {11: [job(501, "macos", "cancelled")]}
            self.wait()
            self.poll(1)
            self.gh.runs = [dict(run(11, 1), run_attempt=2)]
            self.assertEqual(self.poll(2), [f"sent: CI 11 dev@{SHA[:12]}: green"])
        with self.subTest("no rerun to wait on: told once, kept, red when it repeats, stale otherwise"):
            self.setUp()
            self.gh.runs, self.gh.jobs = [run(11, 1, conclusion="failure")], {11: [job(501, "macos", "cancelled")]}
            self.wait()
            said = f"CI 11 dev@{SHA[:12]}: jobs canceled, not judged: macos"
            with mock.patch.object(pr_ci.infra_rerun, "try_rerun", return_value=False):
                self.assertEqual((self.poll(1), len(self.waiting())), ([f"sent: {said}"], 1))
                self.assertEqual((self.poll(2), len(self.waiting())), ([], 1))
                self.assertEqual(self.poll(13 * 60),
                                 [f"sent: CI 11 dev@{SHA[:12]}: no finished run in 12 h; no longer waited on"])
                self.setUp()
                self.gh.runs, self.gh.jobs = [run(11, 1, conclusion="failure")], {11: [job(501, "macos", "cancelled")]}
                self.wait()
                self.poll(1)
                self.gh.runs = [dict(run(11, 1, conclusion="failure"), run_attempt=2)]
                self.assertEqual(self.poll(2), [f"sent: CI 11 dev@{SHA[:12]}: red, jobs canceled twice: macos"])

    def test_a_canceled_run_whose_job_no_runner_took_is_never_red(self):
        stuck = {"id": 501, "name": "core-macos", "status": "completed", "conclusion": "cancelled", "steps": []}
        said = f"sent: CI 11 dev@{SHA[:12]}: jobs canceled, not judged: core-macos"
        self.gh.runs, self.gh.jobs = [run(11, 1, conclusion="cancelled")], {11: [stuck]}
        self.wait()
        self.assertEqual((self.poll(1), self.gh.reruns, len(self.waiting())), ([said], [], 1))
        self.gh.runs = [dict(run(11, 1, conclusion="cancelled"), run_attempt=3)]
        self.assertEqual((self.poll(2), len(self.waiting())), ([], 1))
        self.gh.runs = [dict(run(11, 1), run_attempt=4)]
        self.assertEqual(self.poll(3), [f"sent: CI 11 dev@{SHA[:12]}: green"])

    def test_a_failed_run_whose_failed_jobs_ran_no_step_is_never_red_on_any_attempt(self):
        stuck = {"id": 501, "name": "core-macos", "status": "completed", "conclusion": "failure", "steps": []}
        gate = {"id": 502, "name": "ci-ok", "status": "completed", "conclusion": "failure",
                "steps": [{"name": "Check", "conclusion": "failure"}]}
        real = {"id": 503, "name": "tests", "status": "completed", "conclusion": "failure",
                "steps": [{"name": "Build", "conclusion": "failure"}]}
        said = f"sent: CI 11 dev@{SHA[:12]}: no runner took the jobs, not judged: "
        cases = [("alone", [stuck], 1, said + "core-macos"),
                 ("alone, second attempt", [stuck], 2, said + "core-macos"),
                 ("beside ci-ok", [stuck, gate], 1, said + "core-macos, ci-ok"),
                 ("beside ci-ok, second attempt", [stuck, gate], 2, said + "core-macos, ci-ok"),
                 ("a real failure beside", [stuck, real], 1, None),
                 ("a real failure beside, second attempt", [stuck, real], 2, None)]
        for name, jobs, attempt, want in cases:
            with self.subTest(name):
                self.setUp()
                self.gh.runs = [dict(run(11, 1, conclusion="failure"), run_attempt=attempt)]
                self.gh.jobs = {11: jobs}
                self.wait()
                with mock.patch.object(pr_ci.infra_rerun, "try_rerun", return_value=False):
                    got = self.poll(1)
                if want is None:
                    self.assertEqual((len(got), "red" in got[0], len(self.waiting())), (1, True, 0), got)
                else:
                    self.assertEqual((got, len(self.waiting())), ([want], 1))

    def test_an_unfinished_commit_waits_and_asks_again_with_its_etag(self):
        self.gh.runs = [run(11, 1, status="in_progress"), run(12, 2)]
        self.wait()
        self.assertEqual(self.poll(1), [])
        self.assertEqual(self.poll(2), [])
        self.assertNotIn("-H", self.gh.asks()[0])
        self.assertIn(f"If-None-Match: {self.gh.etag()}", self.gh.asks()[1])
        self.assertEqual((self.sent, len(self.waiting())), ([], 1))
        self.gh.status = "502 Bad Gateway"
        self.assertTrue(self.poll(3)[0].startswith("error: ci: runs of dev: gh api GET "))
        self.assertEqual(len(self.waiting()), 1)
        self.gh.status, self.gh.runs = None, [run(11, 1), run(12, 2)]
        self.assertEqual(self.poll(4), [f"sent: CI 11,12 dev@{SHA[:12]}: green"])

    def test_a_gh_that_never_returns_or_is_rate_limited_gives_an_error_line_and_keeps_the_waiter(self):
        def never(args, timeout=None, **kw):
            if timeout is None:
                raise AssertionError("a gh call with no timeout can block the pass for good")
            raise subprocess.TimeoutExpired(args, timeout)

        def limited(args, **kw):
            return SimpleNamespace(returncode=1, stdout=b"",
                                   stderr=b"You have exceeded a secondary rate limit (HTTP 403)")
        self.wait()
        self.wait(branch="feat/x")
        for name, hang, want in (("never returns", never, "timed out after 120 s"),
                                 ("rate limited", limited, "secondary rate limit")):
            with self.subTest(name), mock.patch.object(self, "gh", mock.Mock(side_effect=hang)):
                lines = self.poll()
                self.assertEqual(len(lines), 2, lines)
                self.assertIn(want, lines[0])
                self.assertIn("not run", lines[1])
                self.assertEqual((self.gh.call_count, len(self.waiting()), self.sent), (1, 2, []))

    def test_a_named_run_is_waited_on_alone(self):
        self.gh.runs = [run(11, 1), run(12, 2, status="queued")]
        self.wait(run_id=11)
        self.assertEqual(self.poll(), [f"sent: CI 11 dev@{SHA[:12]}: green"])

    def test_a_dispatch_waiter_waits_on_the_dispatched_run_alone(self):
        code, out = WaiterTests.cli(self, "ci-wait", "--project", "demo", "--session", str(self.own),
                                    "--branch", "tmp/x", "--sha", SHA, "--dispatch")
        self.assertEqual((code, self.waiting()[0].get("dispatch")), (0, True), out)
        self.setUp()
        old = run(10, 1, created="2026-12-04T11:50:00Z", event="workflow_dispatch")
        self.gh.runs = [run(11, 1), old]
        self.wait(dispatch=True)
        self.wait(sha=NEXT)
        self.assertEqual(self.poll(1), [])
        self.assertEqual((self.sent, len(self.waiting())), ([], 2))
        self.gh.runs = [run(11, 1), old, run(12, 1, status="queued", event="workflow_dispatch",
                                             created="2026-12-04T11:59:00Z")]
        self.assertEqual(self.poll(2), [])
        self.gh.runs[2] = run(12, 1, conclusion="failure", event="workflow_dispatch",
                              created="2026-12-04T11:59:00Z")
        self.gh.jobs[12] = [{"name": "mutants", "conclusion": "failure", "status": "completed",
                             "steps": [{"name": "Run", "conclusion": "failure"}]}]
        self.assertEqual(self.poll(3), [f"sent: CI 11,12 dev@{SHA[:12]}: red: mutants"])
        self.assertEqual([w["sha"] for w in self.waiting()], [NEXT])

    def test_a_dispatch_waiter_is_red_when_the_commits_pull_request_run_failed(self):
        dispatched = dict(event="workflow_dispatch", created="2026-12-04T11:59:00Z")
        gating = run(11, 1, conclusion="failure", event="pull_request")
        self.gh.jobs[11] = [{"name": "diff-coverage", "conclusion": "failure", "status": "completed",
                             "steps": [{"name": "Run", "conclusion": "failure"}]}]
        self.gh.runs = [gating, run(13, 2, status="in_progress", event="pull_request"), run(12, 1, **dispatched)]
        self.wait(dispatch=True)
        self.assertEqual(self.poll(1), [])
        self.gh.runs[1] = run(13, 2, event="pull_request")
        self.assertEqual(self.poll(2), [f"sent: CI 11,12,13 dev@{SHA[:12]}: red: diff-coverage"])

    def test_a_superseded_commit_is_dropped_unsent(self):
        self.gh.runs = [run(11, 1, status="in_progress")]
        self.wait()
        self.wait(sha=NEXT)
        self.assertEqual(self.poll(), [f"dropped: dev@{SHA[:12]}, superseded by {NEXT[:12]}"])
        self.assertEqual([w["sha"] for w in self.waiting()], [NEXT])
        self.setUp()
        self.gh.runs = [run(11, 1), run(12, 1, sha=NEXT, status="queued",
                                       created="2026-12-04T12:05:00Z")]
        self.wait()
        self.assertEqual(self.poll(), [f"dropped: dev@{SHA[:12]}, a later commit's run started "
                                       "on dev"])
        self.assertEqual((self.sent, self.waiting()), ([], []))

    def test_a_commit_with_no_finished_run_stops_being_waited_on(self):
        self.gh.runs = [run(11, 1, status="queued")]
        self.wait()
        self.assertEqual(self.poll(pr_ci.WAIT_HOURS * 60 - 1), [])
        self.assertEqual(self.poll(pr_ci.WAIT_HOURS * 60), [
            f"sent: CI 11 dev@{SHA[:12]}: no finished run in {pr_ci.WAIT_HOURS} h; "
            "no longer waited on"])


class RouteTests(CiTestCase):

    def test_a_session_gone_or_cleared_gets_its_result_through_the_notify_inbox(self):
        said = f"CI 11 dev@{SHA[:12]}: green"
        cases = [
            ("the session is there", lambda: None, "pipe-own", said),
            ("the session was cleared", lambda: self.save(self.own, "pipe-own",
                                                          T0 + timedelta(seconds=30)),
             "pipe-havne1", f"for lane.inbox.json (cleared): {said}"),
            ("the inbox file is gone", lambda: self.own.unlink(), "pipe-havne1",
             f"for lane.inbox.json (gone): {said}"),
            ("the pipe is closed", lambda: self.closed.add("pipe-own"), "pipe-havne1",
             f"for lane.inbox.json (gone): {said}"),
        ]
        copy = ("pipe-havne1", [f"for lane.inbox.json: {said}"])
        for name, change, pipe, content in cases:
            with self.subTest(name):
                self.setUp()
                self.gh.runs = [run(11, 1)]
                self.wait()
                change()
                self.poll()
                self.assertEqual(self.sent, [(pipe, [content])] + [copy] * (pipe == "pipe-own"))
                self.assertEqual(self.waiting(), [])

    def test_a_result_for_a_session_that_is_gone_goes_to_the_lane_holding_the_branch_before_the_project_inbox(self):
        said = f"CI 11 dev@{SHA[:12]}: green"
        cases = [
            ("the lane's file is there", lambda lane: self.save(lane, "pipe-lane", T0), [
                ("pipe-lane", [said]), ("pipe-havne1", [f"for havne4.json (lane.inbox.json gone): {said}"])]),
            ("the lane's file is gone too", lambda lane: None, [
                ("pipe-havne1", [f"for lane.inbox.json (gone), havne4.json (gone): {said}"])]),
            ("the lane's pipe is closed", lambda lane: (self.save(lane, "pipe-lane", T0), self.closed.add("pipe-lane")), [
                ("pipe-havne1", [f"for lane.inbox.json (gone), havne4.json (gone): {said}"])]),
        ]
        for name, prepare, want in cases:
            with self.subTest(name):
                self.setUp()
                lane = self.lanes["dev"] = self.tmp / "havne4.json"
                self.gh.runs = [run(11, 1)]
                self.wait()
                self.own.unlink()
                prepare(lane)
                self.poll()
                self.assertEqual(self.sent, want)
                self.assertEqual(self.waiting(), [])

    def test_a_waiter_that_is_the_lane_file_keeps_its_result_when_the_lane_s_session_was_replaced(self):
        said = f"CI 11 dev@{SHA[:12]}: green"
        lane = self.tmp / "havne4.json"
        self.lanes["dev"] = lane
        self.gh.runs = [run(11, 1)]
        pr_ci.register(self.board, "demo", pr_ci.waiter(str(lane), "dev", SHA, None, T0))
        self.save(lane, "pipe-lane2", T0 + timedelta(seconds=30))
        self.poll()
        self.assertEqual(self.sent, [("pipe-lane2", [said]), ("pipe-havne1", [f"for havne4.json: {said}"])])
        self.assertEqual(self.waiting(), [])

    def test_a_result_no_session_takes_is_kept_and_logged_once(self):
        self.gh.runs = [run(11, 1)]
        self.wait()
        self.closed |= {"pipe-own", "pipe-havne1"}
        self.assertEqual(self.poll(1), ["ci: 1 unsent, pipe pipe-havne1 closed "
                                        "(FileNotFoundError)"])
        self.assertEqual(self.poll(2), [])
        self.assertEqual(len(self.waiting()), 1)
        self.closed.clear()
        self.assertEqual(self.poll(3), [f"sent: CI 11 dev@{SHA[:12]}: green"])

    def test_a_result_is_copied_to_the_project_inbox_and_the_copy_is_retried(self):
        said = f"CI 11 dev@{SHA[:12]}: green"
        self.gh.runs = [run(11, 1)]
        self.wait()
        self.closed.add("pipe-havne1")
        self.assertEqual(self.poll(1), [f"sent: {said}", "ci: 1 copies unsent, pipe pipe-havne1 "
                                                        "closed (FileNotFoundError)"])
        self.assertEqual((self.sent, self.waiting()), ([("pipe-own", [said])], []))
        self.assertEqual(self.poll(2), [])
        self.closed.clear()
        asked = len(self.gh.calls)
        self.assertEqual(self.poll(3), [])
        self.assertEqual(self.sent[1:], [("pipe-havne1", [f"for lane.inbox.json: {said}"])])
        self.assertEqual((self.poll(4), len(self.sent), len(self.gh.calls)), ([], 2, asked))

    def test_a_waiter_that_is_the_project_inbox_gets_no_copy(self):
        self.gh.runs = [run(11, 1)]
        pr_ci.register(self.board, "demo", pr_ci.waiter(str(self.fallback), "dev", SHA, None, T0))
        self.poll()
        self.assertEqual(self.sent, [("pipe-havne1", [f"CI 11 dev@{SHA[:12]}: green"])])

    def test_a_line_added_during_a_pass_is_kept(self):
        self.gh.runs = [run(11, 1)]
        self.wait()
        line = pr_ci.waiter(str(self.own), "feat/y", NEXT, None, T0)
        added = []

        def send(address, data):
            if added:
                return
            added.append(1)
            with open(pr_ci.waiters_path(self.board, "demo"), "a", encoding="utf-8") as out:
                out.write(json.dumps(line) + "\n")
        with mock.patch.object(pr_notify, "send", side_effect=send):
            pr_ci.poll(self.board, "demo", lambda: GitHub("o/demo", "tok", run=self.gh),
                       now=lambda: T0 + timedelta(minutes=1))
        self.assertEqual(self.waiting(), [line])


if __name__ == "__main__":
    unittest.main()
