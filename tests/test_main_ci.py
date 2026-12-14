"""Tests of main's red streaks (ADR-0082): one line when main turns red naming the merge, one when it is green again, and pr-actions' label for a red main shares."""

import contextlib
import hashlib
import io
import json
import os
import sys
import tempfile
import unittest
from datetime import datetime, timezone
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

TESTS = Path(__file__).resolve().parent
for p in (TESTS.parent, TESTS):
    if str(p) not in sys.path:
        sys.path.insert(0, str(p))

from tasks import main_ci, main_precheck, pr_actions, pr_notify  # noqa: E402
from tasks import __main__ as cli  # noqa: E402
from tasks.board import Board  # noqa: E402
from tasks.pr_github import GitHub  # noqa: E402

A, B, C, D = ("a" * 40, "b" * 40, "c" * 40, "d" * 40)
T0 = datetime(2026, 12, 12, 9, 0, tzinfo=timezone.utc)
LOG = ("2026-12-12T09:00:00.0000000Z ##[group]Run ./fuzz.sh\n"
       "2026-12-12T09:00:00.0000000Z ##[endgroup]\n"
       "2026-12-12T09:00:01.0000000Z ##[error]fuzz_parser: crash on input 3\n")


def run(rid, sha, minute, conclusion="success", flow=1, status="completed"):
    return {"id": rid, "workflow_id": flow, "name": f"wf{flow}", "head_sha": sha,
            "status": status, "conclusion": conclusion if status == "completed" else None,
            "created_at": f"2026-12-12T09:{minute:02d}:00Z", "run_attempt": 1,
            "event": "push", "display_title": f"commit {sha[:4]}"}


def job(jid, name, conclusion="failure"):
    return {"id": jid, "name": name, "status": "completed", "conclusion": conclusion,
            "steps": [{"name": "Run ./fuzz.sh", "conclusion": conclusion}]}


class FakeGh:
    """Stands in for subprocess.run of gh: main's push runs with an ETag that
    answers 304 while unchanged, each run's jobs, job logs and a commit's pulls."""

    def __init__(self):
        self.runs, self.jobs, self.logs, self.pulls, self.calls = [], {}, {}, {}, []
        self.open_pulls = []
        self.strict, self.not_ready = False, 0

    def __call__(self, args, input=None, capture_output=True, env=None, check=False):
        self.calls.append(list(args))
        path = args[-1]
        if "/jobs?" in path:
            jobs = self.jobs[int(path.split("/runs/")[1].split("/")[0])]
            return self.ok(json.dumps({"total_count": len(jobs), "jobs": jobs}))
        if path.endswith("/logs"):
            if self.strict and "--allow-escape-sequences" not in args:
                return SimpleNamespace(returncode=1, stdout=b"", stderr=b"gh: unsafe output")
            if self.not_ready:
                self.not_ready -= 1
                return SimpleNamespace(returncode=1, stdout=b"", stderr=b"gh: HTTP 404")
            return self.ok(self.logs[int(path.split("/jobs/")[1].split("/")[0])])
        if path.endswith("/pulls?state=open&per_page=100"):
            return self.ok(json.dumps(self.open_pulls))
        if "/pulls?" in path:
            return self.ok(json.dumps(self.pulls.get(path.split("/commits/")[1][:40], [])))
        assert "actions/runs?branch=main&event=push&" in path, path
        body = json.dumps({"total_count": len(self.runs), "workflow_runs": self.runs})
        etag = f'W/"{hashlib.sha1(body.encode()).hexdigest()}"'
        if f"If-None-Match: {etag}" in args:
            return SimpleNamespace(returncode=1, stdout=b"HTTP/2.0 304 Not Modified\r\n\r\n",
                                   stderr=b"gh: HTTP 304")
        return self.ok(f"HTTP/2.0 200 OK\r\nEtag: {etag}\r\n\r\n{body}")

    @staticmethod
    def ok(text):
        return SimpleNamespace(returncode=0, stdout=text.encode(), stderr=b"")


class MainCiTestCase(unittest.TestCase):

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.tmp = Path(tmp.name)
        self.inbox = self.tmp / "havne1.inbox.json"
        self.projects = self.tmp / "projects.json"
        self.projects.write_text(json.dumps({"projects": {"demo": {
            "root": ".", "github": "o/demo", "notify": {"inbox_file": str(self.inbox)}}}}), encoding="utf-8")
        self.board = Board(self.tmp / "records" / "tasks", self.projects)
        pr_notify.write_inbox(self.inbox, {pr_notify.SOCKET_VAR: "pipe-havne1",
                                           pr_notify.TOKEN_VAR: "tok"}, T0)
        self.gh, self.sent, self.closed = FakeGh(), [], False
        patch = mock.patch.object(main_precheck, "run", return_value=[])
        self.prechecks = patch.start()
        self.addCleanup(patch.stop)
        self.gh.jobs = {12: [job(501, "fuzz"), job(502, "lint", "success")], 13: [job(503, "fuzz")]}
        self.gh.logs = {501: LOG, 503: LOG}
        self.gh.pulls = {B: [{"number": 256, "title": "fuzz: grow the corpus",
                              "merge_commit_sha": B, "merged_at": "2026-12-12T08:59:00Z"}]}

    def send(self, address, data):
        if self.closed:
            raise FileNotFoundError(2, "gone")
        self.sent += [json.loads(x)["message"]["content"]
                      for x in data.decode("utf-8").splitlines()[1:]]

    def poll(self):
        with mock.patch.object(pr_notify, "send", side_effect=self.send):
            return main_ci.poll(self.board, "demo", lambda: GitHub("o/demo", "tok", run=self.gh))


class PrecheckHookTests(MainCiTestCase):
    def test_each_new_main_commit_runs_the_pull_request_checks_once(self):
        self.gh.runs = [run(1, A, 0)]
        self.poll()
        self.poll()
        self.assertEqual([c.args[2] for c in self.prechecks.call_args_list], [A])
        self.gh.runs = [run(2, B, 5), run(1, A, 0)]
        self.poll()
        self.assertEqual([c.args[2] for c in self.prechecks.call_args_list], [A, B])

    def test_a_precheck_that_cannot_run_is_one_error_line_and_tried_again(self):
        self.gh.runs = [run(1, A, 0)]
        self.prechecks.side_effect = main_precheck.ProjectError("no clone")
        self.assertEqual(self.poll(), [f"sent: main green at {A[:12]}",
                                       "error: main precheck: no clone"])
        self.prechecks.side_effect = None
        self.poll()
        self.assertEqual(self.prechecks.call_count, 2)


class StreakTests(MainCiTestCase):

    def test_the_latest_decided_commit_and_the_first_red_after_green(self):
        cases = [
            ("green", [run(11, A, 1)], (A, "green"), None),
            ("red since the first red after green",
             [run(10, "e" * 40, 0, "failure"), run(11, A, 1), run(12, B, 2, "failure"),
              run(13, C, 3, "failure")], (C, "red"), B),
            ("a running or canceled commit decides nothing",
             [run(12, B, 2, "failure"), run(13, C, 3, "cancelled"), run(14, D, 4, status="queued")],
             (B, "red"), B),
            ("a rerun at a commit is its newest run",
             [run(12, B, 2, "failure"), dict(run(15, B, 2), run_attempt=2)], (B, "green"), None),
            ("one workflow red makes the commit red",
             [run(11, A, 1), run(16, A, 1, "failure", flow=2)], (A, "red"), A),
        ]
        for name, runs, latest, first in cases:
            with self.subTest(name):
                got, got_first = main_ci.streak(runs)
                self.assertEqual((got[0], got[1], got_first), (*latest, first))
        self.assertEqual(main_ci.streak([run(14, D, 4, status="in_progress")]), (None, None))


class NoticeTests(MainCiTestCase):

    def test_a_red_streak_is_named_once_and_its_end_once(self):
        red = (f"main red from {B[:12]}, merged in #256 fuzz: grow the corpus: "
               "fuzz: fuzz_parser: crash on input 3")
        still = f"main still red at {C[:12]}, same failures"
        again = f"main green again at {D[:12]} (red from {B[:12]})"
        self.gh.runs = [run(11, A, 1)]
        self.assertEqual(self.poll(), [f"sent: main green at {A[:12]}"])
        self.gh.runs.append(run(12, B, 2, "failure"))
        self.assertEqual(self.poll(), [f"sent: {red}"])
        self.gh.runs.append(run(13, C, 3, "failure"))
        self.assertEqual(self.poll(), [f"sent: {still}"])
        asked = len(self.gh.calls)
        self.assertEqual(self.poll(), [])
        self.assertEqual(len(self.gh.calls), asked + 1)
        self.gh.runs.append(run(14, D, 4))
        self.assertEqual(self.poll(), [f"sent: {again}"])
        self.assertEqual(self.poll(), [])
        self.assertEqual(self.sent, [f"main green at {A[:12]}", red, still, again])

    def test_a_log_gh_refuses_without_the_escape_flag_is_read_with_it(self):
        self.gh.strict = True
        self.gh.runs = [run(11, A, 1), run(12, B, 2, "failure")]
        self.assertIn("fuzz: fuzz_parser: crash on input 3", self.poll()[0])

    def test_logs_not_ready_are_read_again_before_the_notice_goes(self):
        self.gh.not_ready = 2
        self.gh.runs = [run(11, A, 1), run(12, B, 2, "failure")]
        self.assertEqual((self.poll(), self.poll(), self.sent), ([], [], []))
        self.assertIn("crash on input 3", self.poll()[0])
        self.gh.not_ready = 99
        self.tearDown()
        self.setUp()
        self.gh.not_ready = 99
        self.gh.runs = [run(11, A, 1), run(12, B, 2, "failure")]
        self.assertEqual([self.poll(), self.poll()], [[], []])
        self.assertIn("fuzz: no logs", self.poll()[0])

    def test_pr_watch_health_names_the_fix_for_an_unsent_main_notice(self):
        self.gh.runs = [run(11, A, 1), run(12, B, 2, "failure")]
        self.closed = True
        self.poll()
        self.assertIn("run python -m tasks pr-notify-inbox --project demo in the session",
                      main_ci.unsent_problem(self.board, "demo"))
        self.closed = False
        self.poll()
        self.assertIsNone(main_ci.unsent_problem(self.board, "demo"))

    def test_main_green_at_the_first_look_is_told_for_the_latest_push_only(self):
        self.gh.runs = [run(11, A, 1), run(12, B, 2)]
        self.assertEqual((self.poll(), self.sent), ([f"sent: main green at {B[:12]}"],
                                                    [f"main green at {B[:12]}"]))

    def test_a_red_no_pipe_takes_is_logged_once_and_sent_later(self):
        self.gh.runs = [run(11, A, 1), run(12, B, 2, "failure")]
        self.closed = True
        self.assertEqual(self.poll(), ["main: unsent, pipe pipe-havne1 closed (FileNotFoundError)"])
        self.assertEqual(self.poll(), [])
        self.closed = False
        self.assertEqual(len(self.poll()), 1)
        self.assertEqual(self.poll(), [])
        self.assertEqual(len(self.sent), 1)

    def test_a_push_line_no_pipe_takes_is_retried_and_sent_once(self):
        self.gh.runs = [run(11, A, 1)]
        self.poll()
        self.gh.runs.append(run(12, B, 2))
        self.closed = True
        self.assertEqual(self.poll(), ["main: unsent, pipe pipe-havne1 closed (FileNotFoundError)"])
        self.assertEqual(self.poll(), [])
        self.closed = False
        self.assertEqual(self.poll(), [f"sent: main green at {B[:12]}"])
        self.assertEqual((self.poll(), self.sent), ([], [f"main green at {A[:12]}",
                                                         f"main green at {B[:12]}"]))

    def test_ci_watch_runs_the_main_pass_beside_the_waiters(self):
        self.gh.runs = [run(11, A, 1), run(12, B, 2, "failure")]
        env = {"LLMORCH_RECORDS_DIR": str(self.tmp / "records"),
               "LLMORCH_PROJECTS_FILE": str(self.projects), "LLMORC_GH_TOKEN": "tok"}
        out = io.StringIO()
        with mock.patch.dict(os.environ, env), contextlib.redirect_stdout(out), \
                mock.patch.object(cli, "GitHub", lambda repo, tok: GitHub(repo, tok, run=self.gh)), \
                mock.patch.object(pr_notify, "send", side_effect=self.send):
            code = cli.main(["ci-watch", "--project", "demo"])
        self.assertEqual(code, 0, out.getvalue())
        self.assertEqual(len(json.loads(out.getvalue())["lines"]), 1)
        self.assertTrue(self.sent[0].startswith(f"main red from {B[:12]}"))


class PushLineTests(MainCiTestCase):

    def streak_then(self, third, jobs, logs):
        if not self.gh.runs:
            self.gh.runs = [run(11, A, 1), run(12, B, 2, "failure")]
            self.poll()
        self.gh.runs.append(third)
        self.gh.jobs[third["id"]], self.gh.logs = jobs, {**self.gh.logs, **logs}
        return self.poll()

    def test_a_red_push_in_a_streak_says_still_red_or_what_changed(self):
        scope = ("2026-12-12T09:00:01.0000000Z ##[error]scope: file outside the lane\n")
        other = LOG.replace("crash on input 3", "crash on input 9")
        cases = [
            ("the same job with the same first line", [job(503, "fuzz")], {},
             f"sent: main still red at {C[:12]}, same failures"),
            ("a job added", [job(503, "fuzz"), job(504, "scope")], {504: scope},
             ("changed", "scope")),
            ("the first error line of a job changed", [job(503, "fuzz")], {503: other},
             ("changed", "crash on input 9")),
            ("another job instead", [job(504, "scope")], {504: scope}, ("changed", "scope")),
        ]
        for name, jobs, logs, want in cases:
            with self.subTest(name):
                self.tearDown()
                self.setUp()
                got = self.streak_then(run(13, C, 3, "failure"), jobs, logs)
                self.assertEqual(len(got), 1, got)
                if isinstance(want, str):
                    self.assertEqual(got, [want])
                else:
                    self.assertTrue(got[0].startswith(f"sent: main red changed at {C[:12]}: "))
                    self.assertTrue(all(w in got[0] for w in want), got)
                    again = self.streak_then(run(14, D, 4, "failure"), jobs, logs)
                    self.assertEqual(again, [f"sent: main still red at {D[:12]}, same failures"])

    def test_a_rerun_of_the_red_commit_holds_the_red_state_until_it_finishes(self):
        self.gh.runs = [run(11, A, 1), run(12, B, 2, "failure")]
        self.assertEqual(len(self.poll()), 1)
        self.gh.runs = [run(11, A, 1), dict(run(12, B, 2, status="queued"), run_attempt=2)]
        self.assertEqual((self.poll(), self.poll()), ([], []))
        self.gh.runs[1]["status"] = "in_progress"
        self.assertEqual(self.poll(), [])
        self.gh.runs[1] = dict(run(12, B, 2), run_attempt=2)
        again = f"main green again at {B[:12]} (red from {B[:12]})"
        self.assertEqual((self.poll(), self.poll(), self.sent[1:]), ([f"sent: {again}"], [], [again]))

    def test_a_rerun_that_fails_again_tells_nothing_more(self):
        self.gh.runs = [run(11, A, 1), run(12, B, 2, "failure")]
        self.poll()
        self.gh.runs[1] = dict(run(12, B, 2, status="queued"), run_attempt=2)
        self.poll()
        self.gh.runs[1] = dict(run(12, B, 2, "failure"), run_attempt=2)
        self.assertEqual((self.poll(), len(self.sent)), ([], 1))

    def test_pushes_decided_between_passes_are_each_told_oldest_first(self):
        self.gh.runs = [run(11, A, 1)]
        self.poll()
        self.gh.runs += [run(12, B, 2), run(13, C, 3)]
        self.assertEqual(self.poll(), [f"sent: main green at {B[:12]}",
                                       f"sent: main green at {C[:12]}"])
        self.assertEqual(self.sent[1:], [f"main green at {B[:12]}", f"main green at {C[:12]}"])


class LabelTests(MainCiTestCase):

    def test_a_failed_check_main_shares_is_labeled_and_stays_red(self):
        self.gh.runs = [run(11, A, 1), run(13, C, 3, "failure")]
        self.poll()
        main = main_ci.red_on_main(self.board, "demo")
        self.assertEqual(main, {"sha": C, "jobs": ["fuzz"]})
        item = {"key": "#258", "what": "pull", "pr": 258, "head": "e" * 40, "move": "author",
                "need": "fix the failed checks and push", "since": "2026-12-12T07:00:00Z",
                "state": "checks failed, the review is not posted: fuzz=failure, build=failure"}
        later = datetime(2026, 12, 12, 9, 0, tzinfo=timezone.utc)
        said = pr_actions.describe(item, later, main)
        self.assertTrue(said.startswith("red: #258 waits on the author"), said)
        self.assertTrue(said.endswith(f"; main's red, not the author's: fuzz also red on main "
                                      f"at {C[:12]}"), said)
        for name, state in (("another job failed", "checks failed, the review is not posted: "
                                                   "fuzz-extra=failure"),
                            ("not a checks line", "waiting on checks for the review: 2 queued")):
            with self.subTest(name):
                self.assertNotIn("main's red", pr_actions.describe(dict(item, state=state),
                                                                   later, main))
        self.gh.runs.append(run(14, D, 4))
        self.poll()
        self.assertIsNone(main_ci.red_on_main(self.board, "demo"))


if __name__ == "__main__":
    unittest.main()
