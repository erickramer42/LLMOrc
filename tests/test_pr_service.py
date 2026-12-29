"""Tests of the scheduled pr-watch pass (ADR-0013): its lock, health, redaction and log."""

import clean_env  # noqa: F401  # isort: skip
import contextlib
import io
import json
import os
import re
import sys
import time
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

TESTS = Path(__file__).resolve().parent
for p in (TESTS.parent, TESTS):
    if str(p) not in sys.path:
        sys.path.insert(0, str(p))

from tasks import pool_budget, pr_actions, pr_github, pr_review, pr_service  # noqa: E402
from tasks.__main__ import main  # noqa: E402
from tasks.projects import Project, ProjectError  # noqa: E402
from test_pr_review import TOKEN, PullTestCase, blocker  # noqa: E402

EXPIRY = "2027-03-03 02:46:55 UTC"
NOW = datetime(2026, 12, 3, 12, 0, tzinfo=timezone.utc)


def at(minutes_ago: float) -> str:
    return (NOW - timedelta(minutes=minutes_ago)).isoformat(timespec="seconds")


def health(result="ok", ok_ago=5.0, errors=0, expires=EXPIRY):
    return {"last_pass": {"result": result, "errors": ["#5 error: boom"] if errors else []},
            "last_ok": None if ok_ago is None else at(ok_ago), "errors_in_a_row": errors,
            "token_expires": expires}


class ServiceTests(PullTestCase):

    def setUp(self):
        super().setUp()
        self.where = pr_service.paths(self.board, "demo")
        self.clock = iter(NOW + timedelta(minutes=n) for n in range(100))
        fake = self.fake

        def run(args, **kw):
            if "-i" in args:
                return SimpleNamespace(returncode=0, stderr=b"", stdout=(
                    f"HTTP/2.0 200 OK\r\nGithub-Authentication-Token-Expiration: {EXPIRY}\r\n"
                    "\r\n{}").encode())
            return fake(args, **kw)
        self.gh = pr_github.GitHub("owner/demo", token=TOKEN, run=run)

    def run_pass(self, gh=None, **kw):
        return pr_service.run_pass(self.board, "demo", gh=gh or self.gh, secret=TOKEN,
                                   now=lambda: next(self.clock), **kw)

    def test_a_pass_past_its_stack_time_names_the_call_it_waits_in(self):
        def pulls_that_hang():
            time.sleep(1.0)
            return []
        with mock.patch.object(self.gh, "pulls", pulls_that_hang):
            self.run_pass(stacks_after_s=0.3)
        self.assertIn("pulls_that_hang", self.where.stacks.read_text(encoding="utf-8"))
        size = self.where.stacks.stat().st_size
        self.run_pass()
        self.assertEqual(self.where.stacks.stat().st_size, size)

    def test_a_pass_records_its_steps_and_each_failure_counts_until_one_succeeds(self):
        first = self.run_pass()
        self.assertEqual(first["last_pass"]["result"], "ok")
        self.assertRegex(first["last_pass"]["actions"][0], r"^#5 submitted: read task_")
        self.assertEqual((first["token_expires"], first["errors_in_a_row"]), (EXPIRY, 0))
        with mock.patch.object(pr_service.pr_watch, "watch_once",
                               return_value=["#5 error: gh api GET pulls/5 failed: timeout"]):
            for n in (1, 2):
                failed = self.run_pass()
                self.assertEqual((failed["last_pass"]["result"], failed["errors_in_a_row"]),
                                 ("error", n))
                self.assertEqual(failed["last_ok"], first["last_ok"])
        self.assertEqual(self.run_pass()["errors_in_a_row"], 0)
        self.assertEqual(pr_service.read_health(self.where.health)["errors_in_a_row"], 0)
        log = self.where.log.read_text(encoding="utf-8").splitlines()
        self.assertEqual([line.split(" ", 1)[1] for line in log if " pass " in line],
                         ["pass ok", "pass error", "pass error", "pass ok"])

    def test_each_pass_names_the_tasks_finished_since_the_last_and_a_failed_listing_waits(self):
        def board_at(minutes):
            return mock.patch("tasks.board._utc", return_value=NOW + timedelta(minutes=minutes))
        with board_at(0):
            task_id = re.search(r"task_\w+", self.run_pass()["last_pass"]["actions"][0])[0]
        with board_at(1):
            self.board.withdraw(task_id, "the branch moved on")
        with board_at(2), mock.patch.object(self.board, "list", side_effect=OSError("disk")):
            failed = self.run_pass()
        self.assertEqual((failed["last_pass"]["result"], failed["last_pass"]["errors"]),
                         ("error", ["error: finished tasks: disk",
                                    "error: ended pull requests' board work: disk",
                                    "error: old shadow copies: disk",
                                    "error: waiting reads: disk"]))
        with board_at(3):
            named = self.run_pass()["last_pass"]["finished_tasks"]
        with board_at(4):
            self.assertEqual(self.run_pass()["last_pass"]["finished_tasks"], [])
        self.assertEqual(named, [f"finished: {task_id} withdrawn, posted by pr-5"])
        self.assertIn(f"finished: {task_id} withdrawn, posted by pr-5",
                      self.where.log.read_text(encoding="utf-8"))

    def test_each_pass_lists_the_open_reads_waiting_for_a_claim(self):
        read = self.run_pass()["last_pass"]["waiting_reads"]
        task_id = read[0]["task_id"]
        self.assertEqual([{**r, "created_utc": None} for r in read],
                         [{"task_id": task_id, "pr": 5, "poster": "pr-5", "head": self.head[:12],
                           "side": None, "workers": [], "created_utc": None}])
        self.board.reserve(task_id, ["havne-sub-*"])
        self.assertEqual(self.run_pass()["last_pass"]["waiting_reads"][0]["workers"], ["havne-sub-*"])
        self.board.claim(task_id, "havne-sub-1")
        self.assertEqual(self.run_pass()["last_pass"]["waiting_reads"], [])
        log = self.where.log.read_text(encoding="utf-8")
        self.assertIn(f"waiting: {task_id} #5 at {self.head[:12]}, any worker", log)
        self.assertIn(f"waiting: {task_id} #5 at {self.head[:12]}, held for havne-sub-*", log)
        rows = [{"task_id": "t3", "project": "demo", "poster": "cli", "commit": "c3",
                 "created_utc": "u3"},
                {"task_id": "t2", "project": "other", "poster": "pr-9", "commit": "c2",
                 "created_utc": "u2"},
                {"task_id": "t1", "project": "demo", "poster": "pr-7", "commit": "c1",
                 "created_utc": "u1", "side": "B", "workers": ["lumo", "stdio"]}]
        with mock.patch.object(self.board, "list", return_value=rows):
            self.assertEqual(pr_service.waiting(self.board, "demo")[1],
                             ["waiting: t1 #7 at c1, side B, held for lumo, stdio",
                              "waiting: t3 posted by cli at c3, any worker"])

    def pass_at(self, minute, **kw):
        when = NOW + timedelta(minutes=minute)
        with mock.patch("tasks.board._utc", return_value=when):
            return pr_service.run_pass(self.board, "demo", gh=self.gh, secret=TOKEN,
                                       now=lambda: when, **kw)

    def test_the_action_list_names_each_move_and_logs_it_once_when_it_turns_red(self):
        actions = lambda: pr_actions.read(pr_actions.path(self.board, "demo"))
        task_id = self.pass_at(0)["last_pass"]["waiting_reads"][0]["task_id"]
        self.assertEqual([(i["key"], i["move"]) for i in actions()["items"]],
                         [("#5", "worker"), (task_id, "worker")])
        read = json.loads((self.board.dir / f"{task_id}.json").read_text(encoding="utf-8"))
        with mock.patch("tasks.board._utc", return_value=NOW):
            self.board.submit(read["kind"], "demo", read["commit"], read["payload"],
                              caller="m36-fast", workers=["m36-hold"])
        self.assertEqual(self.pass_at(9)["last_pass"]["turned_red"], [])
        self.assertEqual(len(self.pass_at(9)["last_pass"]["waiting_reads"]), 2)
        red = self.pass_at(10)["last_pass"]["turned_red"]
        self.assertEqual(len(red), 1)
        self.assertTrue(red[0].startswith(f"red: read {task_id} (#5) waits on the worker "
                                          "for 10 min"), red)
        self.assertEqual(self.pass_at(11)["last_pass"]["turned_red"], [])
        with mock.patch("tasks.board._utc", return_value=NOW + timedelta(minutes=12)):
            self.answer(task_id, [blocker()])
        self.pass_at(12)
        posted = NOW + timedelta(minutes=12)
        self.assertEqual([(i["key"], i["move"], i["since"]) for i in actions()["items"]],
                         [("#5", "author", posted.strftime("%Y-%m-%dT%H:%M:%SZ"))])
        with mock.patch.object(pr_service.pr_watch, "watch_once", return_value=["error: down"]):
            self.pass_at(13)
        self.assertEqual(actions()["items"][0]["move"], "author")
        self.assertEqual(self.pass_at(71)["last_pass"]["turned_red"], [])
        red = self.pass_at(72)["last_pass"]["turned_red"]
        self.assertEqual(len(red), 1)
        self.assertTrue(red[0].startswith("red: #5 waits on the author for 1 h 0 min"), red)
        later = NOW + timedelta(minutes=73)
        health = self.pass_at(73)
        self.assertEqual(health["last_pass"]["turned_red"], [])
        self.assertEqual(pr_service.problems(health, later, actions=actions())[-1:],
                         [pr_actions.describe(actions()["items"][0], later)])
        self.assertEqual(self.where.log.read_text(encoding="utf-8").count(" red: #5 "), 1)
        env = {"LLMORCH_RECORDS_DIR": str(self.board.dir.parent),
               "LLMORCH_PROJECTS_FILE": str(self.projects)}
        for moves, shown in ((["author"], "red: #5 waits on the author"),
                             (["owner", "worker"], "nothing waits on owner or worker")):
            out = io.StringIO()
            with mock.patch.dict(os.environ, env), contextlib.redirect_stdout(out):
                self.assertEqual(main(["pr-actions", "--project", "demo", "--move", *moves]), 0)
            self.assertIn(shown, out.getvalue())

    def test_a_merged_pull_request_leaves_the_action_list_with_its_reads(self):
        actions = lambda: pr_actions.read(pr_actions.path(self.board, "demo"))
        task_id = self.pass_at(0)["last_pass"]["waiting_reads"][0]["task_id"]
        self.assertEqual(len(actions()["items"]), 2)
        self.fake.pull.update(state="closed", merged_at="2026-12-03T11:00:00Z",
                              merge_commit_sha="b" * 40)
        with mock.patch.object(pr_github.GitHub, "pulls", return_value=[]):
            last = self.pass_at(1)["last_pass"]
        self.assertEqual(actions()["items"], [])
        self.assertEqual(last["waiting_reads"], [])
        self.assertEqual(last["actions"], [f"#5 merged at {'b' * 12} (withdrew {task_id})"])
        self.assertEqual(self.board.peek(task_id)["withdrawn"]["reason"],
                         f"#5 merged at {'b' * 12}")

    def test_the_pool_budget_past_its_warning_share_is_logged_once_per_stage(self):
        where = pool_budget.health_path(self.board, "demo")
        where.parent.mkdir(parents=True, exist_ok=True)
        day = pool_budget.day_of(NOW)
        budget = {"day": day, "spent_usd": 61.0, "reads": 20, "usd_per_read": 3.05,
                  "stage": "warning", "daily_usd": 75.0, "light_overflow_usd": 25.0}
        for stage in ("open", "warning", "warning", "light only"):
            where.write_text(json.dumps({"budget": {**budget, "stage": stage}}), encoding="utf-8")
            last = self.pass_at(0)["last_pass"]
        self.assertEqual(last["pool_budget"], pool_budget.describe({**budget, "stage": "light only"}))
        log = self.where.log.read_text(encoding="utf-8")
        self.assertEqual((log.count("pool budget warning: $61.00 of $100 cap ($75 + $25 light) "
                                    "spent"),
                          log.count("pool budget light only"), log.count("pool budget open")),
                         (1, 1, 0))
        env = {"LLMORCH_RECORDS_DIR": str(self.board.dir.parent),
               "LLMORCH_PROJECTS_FILE": str(self.projects)}
        today = pool_budget.day_of(datetime.now())
        top = [{"pr": 86, "spent_usd": 15.78, "reads": 2}, {"pr": 126, "spent_usd": 7.95, "reads": 1}]
        where.write_text(json.dumps({"budget": {**budget, "day": today, "stage": "light only",
                                                "light_overflow_usd": 0, "top_prs": top}}),
                         encoding="utf-8")
        line = ("pool budget light only: $61.00 of $75 cap spent " + today + ", 20 reads at "
                "$3.05 each; most on #86 $15.78 (2 reads), #126 $7.95 (1 reads)")
        for command in ("pr-actions", "worker-pool-health"):
            out = io.StringIO()
            with mock.patch.dict(os.environ, env), contextlib.redirect_stdout(out):
                main([command, "--project", "demo"])
            self.assertIn(line, out.getvalue())

    def test_inside_a_job_no_token_is_read_and_ci_wait_runs_gh_as_the_users_own_login(self):
        opened = mock.Mock(side_effect=AssertionError("the registry was read"))
        job = {pr_github.TOKEN_VAR: "review", pr_github.JOB_VAR: "deny.json", "GH_TOKEN": "review"}
        fake_reg = SimpleNamespace(OpenKey=opened, HKEY_CURRENT_USER=1, HKEY_LOCAL_MACHINE=2)
        with mock.patch.dict(os.environ, job), mock.patch.object(pr_service, "winreg", fake_reg, create=True):
            self.assertEqual(pr_service.token(), "")
        opened.assert_not_called()
        made, envs = [], []

        def block(github, *a, **k):
            made.append(github())
            made[-1]._run = lambda args, **kw: envs.append(kw["env"]) or SimpleNamespace(returncode=0, stdout=b"[]", stderr=b"")
            made[-1].reviews(1)
            return 0, "CI green"
        env = {"LLMORCH_RECORDS_DIR": str(self.board.dir.parent), "LLMORCH_PROJECTS_FILE": str(self.projects), **job}
        with mock.patch.dict(os.environ, env), mock.patch("tasks.__main__.ci_block.block", block), \
                contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(main(["ci-wait", "--project", "demo", "--branch", "dispatch/x", "--sha", "a" * 40, "--block"]), 0)
        self.assertEqual([k for k in envs[0] if k in pr_github.USER_DROPS], [])

    def test_the_token_never_reaches_the_log_or_the_health_file(self):
        leak = [f"#5 error: gh said {TOKEN} and ghp_{'a' * 36}"]
        with mock.patch.object(pr_service.pr_watch, "watch_once", return_value=leak):
            out = self.run_pass()
        self.assertEqual(out["last_pass"]["errors"], ["#5 error: gh said [token] and [token]"])
        for path in (self.where.log, self.where.health):
            self.assertNotIn(TOKEN, path.read_text(encoding="utf-8"))
            self.assertNotIn("ghp_a", path.read_text(encoding="utf-8"))

    def test_a_missing_or_rejected_token_is_its_own_result(self):
        missing = pr_service.run_pass(self.board, "demo", secret="", now=lambda: NOW)
        self.assertEqual(missing["last_pass"]["result"], "token_missing")
        rejected = pr_github.GitHub("owner/demo", token=TOKEN, run=lambda args, **kw:
                                    SimpleNamespace(returncode=1, stdout=b"",
                                                    stderr=b"gh: Bad credentials (HTTP 401)"))
        out = self.run_pass(gh=rejected)
        self.assertEqual((out["last_pass"]["result"], out["errors_in_a_row"]),
                         ("token_rejected", 2))
        self.assertIn("rejected the token", " ".join(pr_service.problems(out, NOW)))

    def test_one_pass_at_a_time(self):
        with pr_service.lock(self.where.lock):
            with self.assertRaises(pr_service.Busy):
                with pr_service.lock(self.where.lock):
                    pass
            with self.assertRaises(pr_service.Busy):
                self.run_pass()
        self.assertFalse(self.where.health.exists())
        self.assertFalse(self.where.log.exists())
        self.assertEqual(self.run_pass()["last_pass"]["result"], "ok")

    def test_the_pr_watch_command_takes_the_same_lock_as_the_service_and_posts_nothing_when_busy(self):
        env = {"LLMORCH_RECORDS_DIR": str(self.board.dir.parent),
               "LLMORCH_PROJECTS_FILE": str(self.projects)}
        out = io.StringIO()
        with pr_service.lock(self.where.lock), mock.patch.dict(os.environ, env), \
                mock.patch.object(pr_service.pr_watch, "watch_once") as watched, \
                contextlib.redirect_stdout(out):
            code = main(["pr-watch", "--project", "demo", "--once"])
        watched.assert_not_called()
        self.assertEqual(code, 0)
        self.assertIn("busy: another pass holds", out.getvalue())
        self.assertIn("nothing posted", out.getvalue())
        with mock.patch.dict(os.environ, env), \
                mock.patch.object(pr_service.pr_watch, "watch_once", return_value=["#5 ok"]) as watched, \
                contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(main(["pr-watch", "--project", "demo", "--once"]), 0)
        watched.assert_called_once()

    def test_the_log_rotates_and_keeps_a_fixed_number_of_old_files(self):
        for n in range(5):
            pr_service.append_log(self.where.log, [f"line {n}", "x" * 10], max_bytes=10, keep=2)
        names = sorted(p.name for p in self.where.log.parent.glob("demo.log*"))
        self.assertEqual(names, ["demo.log", "demo.log.1", "demo.log.2"])
        self.assertTrue(self.where.log.read_text(encoding="utf-8").startswith("line 4\n"))
        self.assertTrue(self.where.log.with_name("demo.log.2").read_text(
            encoding="utf-8").startswith("line 2\n"))

    def test_fetch_asks_only_for_the_commits_the_clone_lacks(self):
        proj = pr_review.github_project(self.board, "demo")
        absent = "f" * 40
        pulls = [{"number": 5, "head": self.head, "base": self.main_tip},
                 {"number": 6, "head": absent, "base": self.main_tip}]
        self.assertEqual(pr_review.fetch(proj, pulls[:1]), [])
        fetches, real = [], Project.git

        def git(self_, *args, **kw):
            if args[0] != "fetch":
                return real(self_, *args, **kw)
            fetches.append(args)
            raise ProjectError("git fetch --quiet failed: offline")
        with mock.patch.object(Project, "git", git):
            lines = pr_review.fetch(proj, pulls)
        self.assertEqual(fetches, [("fetch", "--quiet", "--no-tags",
                                    "https://github.com/owner/demo.git", absent)])
        self.assertEqual(lines, ["fetch error: git fetch --quiet failed: offline"])


class HealthTests(unittest.TestCase):

    def test_each_pr_watch_step_names_whose_move_it_is(self):
        ready = "; " + pr_actions.READY
        cases = [("reviewed: APPROVE at abc" + ready, False, "owner"),
                 ("reapproved: abc from the approval at def" + ready, False, "owner"),
                 ("reviewed: APPROVE at abc", False, "checks"),
                 ("reapproved: abc from the approval at def", False, "checks"),
                 ("reviewed: COMMENT at abc", False, "author"),
                 ("reviewed: COMMENT at abc", True, "reviewer"),
                 ("posted: REQUEST_CHANGES at abc, refused text in title after the approval",
                  False, "author"),
                 ("blocked: refused text in title; the comment naming it is posted", False,
                  "author"),
                 ("checks failed, the approval is not posted: build", False, "author"),
                 ("skipped: a draft", False, "author"),
                 ("waiting: read task_1 is open (withdrew task_0)", False, "worker"),
                 ("submitted: read task_1 at abc", False, "worker"),
                 ("waiting on checks for the approval: build", False, "checks"),
                 ("settling: abc waits for its checks (1 pending) or 9 more quiet minutes "
                  "(skipped def, replaced before it settled)", False, "checks"),
                 ("held: waits on the owner", False, "reviewer"),
                 ("a line pr-watch does not write yet", False, "reviewer")]
        for step, failed, move in cases:
            with self.subTest(step):
                self.assertEqual(pr_actions.classify(step, failed)[0], move)
        self.assertEqual(pr_actions.classify("reviewed: COMMENT at abc", in_part=True)[0],
                         "reviewer")
        self.assertEqual(pr_actions.classify("reviewed: COMMENT at abc", for_owner=True)[0],
                         "owner")

    def test_each_threshold_alerts_with_its_reason(self):
        cases = [
            ("a fresh good pass", health(), []),
            ("no health file", None, ["no pass has written"]),
            ("stale", health(ok_ago=21), ["the last good pass was 21 minutes ago"]),
            ("never succeeded", health(result="error", ok_ago=None, errors=1),
             ["no pass has succeeded yet"]),
            ("two errors in a row", health(result="error", errors=2), []),
            ("three errors in a row", health(result="error", errors=3),
             ["3 passes in a row failed; the last: #5 error: boom"]),
            ("token missing", health(result="token_missing", errors=1), ["is not set"]),
            ("token rejected", health(result="token_rejected", errors=1), ["rejected the token"]),
            ("token expires in a week", health(expires="2026-12-10 11:00:00 UTC"),
             ["the token expires at 2026-12-10 11:00:00 UTC"]),
            ("token expires in eight days", health(expires="2026-12-11 12:00:00 UTC"), []),
            ("no expiry", health(expires=None), []),
        ]
        for name, h, wanted in cases:
            with self.subTest(name):
                found = pr_service.problems(h, NOW)
                self.assertEqual(len(found), len(wanted), found)
                for text, want in zip(found, wanted):
                    self.assertIn(want, text)

    def test_the_command_exits_nonzero_and_says_why(self):
        out = io.StringIO()
        with mock.patch.object(pr_service, "read_health", return_value=health(ok_ago=600)), \
                contextlib.redirect_stdout(out):
            code = main(["pr-watch-health", "--project", "demo", "--stale-minutes", "30"])
        printed = json.loads(out.getvalue())
        self.assertEqual(code, 1)
        self.assertFalse(printed["healthy"])
        self.assertIn("minutes ago", printed["problems"][0])


if __name__ == "__main__":
    unittest.main()
