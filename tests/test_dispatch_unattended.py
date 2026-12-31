"""The fixes for the steps people took on the first dispatched Havne items: a red run still going, a person's review, a warm worktree, a void retry and a continued round."""

import clean_env  # noqa: F401  # isort: skip
import ctypes
import json
import os
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from agent_tools import brief_deep, brief_pr, ci, lane_status, person_review, review  # noqa: E402
from tasks import (  # noqa: E402
    dispatch,
    dispatch_end,
    dispatch_hub,
    dispatch_job,
    dispatch_m68,
    dispatch_retry,
    dispatch_run,
    dispatch_state,
    dispatch_usage,
)
from tasks.dispatch_hub import Hub  # noqa: E402
from tests.dispatch_fakes import FakeHub, completed, make_config, raw_pull  # noqa: E402

HEAD = "a" * 40
FAILED = {"status": "COMPLETED", "conclusion": "FAILURE"}
PASSED = {"status": "COMPLETED", "conclusion": "SUCCESS"}
GOING = {"status": "IN_PROGRESS", "conclusion": None}
ASKED = {"id": 11, "state": "COMMENTED", "body": "Two fixes before ready.",
         "comments": [{"path": "app/Gauge.qml", "line": 40, "body": "Bound the footer to the tile width."}]}
REVIEWS = [
    {"id": 11, "user": {"login": "owner1"}, "state": "COMMENTED", "commit_id": HEAD, "body": "Two fixes\nbefore ready."},
    {"id": 12, "user": {"login": "owner1"}, "state": "COMMENTED", "commit_id": HEAD, "body": ""},
    {"id": 13, "user": {"login": "owner1"}, "state": "CHANGES_REQUESTED", "commit_id": "b" * 40, "body": "an older head"},
    {"id": 14, "user": {"login": "owner1"}, "state": "APPROVED", "commit_id": HEAD, "body": "fine"},
    {"id": 15, "user": {"login": "reader"}, "state": "COMMENTED", "commit_id": HEAD, "body": "another login"},
    {"id": 16, "user": {"login": "owner1"}, "state": "COMMENTED", "commit_id": HEAD, "body": "   "},
]
COMMENTS = [
    {"pull_request_review_id": 12, "path": "app/Gauge.qml", "line": 40, "body": "Bound the footer\nto the tile width."},
    {"pull_request_review_id": 12, "path": "app/Chip.qml", "line": None, "original_line": 7, "body": "word " * 200},
    {"pull_request_review_id": 15, "path": "x.py", "line": 1, "body": "not the owner's"},
]


def job(**kw):
    rec = dispatch_state.new_record("x", kw.pop("kind", "task"), "do x", "sonnet", "high", False, None, kw.pop("round", 0))
    rec.update({"pr": 7, "head": HEAD, "lane": "dispatch1", "state": "draft", **kw})
    return rec


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.cfg = make_config(self.root, owner="owner1")
        self.sent, self.said = [], []
        self.popen = mock.Mock(return_value=SimpleNamespace(pid=4242))
        for name, value in (("tasks.stop_writes.reason", None), ("tasks.dispatch_end.held_items", [])):
            patcher = mock.patch(name, return_value=value)
            patcher.start()
            self.addCleanup(patcher.stop)
        self.posted = mock.patch.object(review, "posted", return_value=[])
        self.posted.start()
        self.addCleanup(self.posted.stop)

    def notify(self, key, text):
        self.sent.append(text)
        return text

    def disk(self):
        return dispatch_state.read_all(self.cfg.state_dir)

    def files(self):
        return sorted(json.loads(p.read_text(encoding="utf-8"))["round"] for p in dispatch_state.jobs_dir(self.cfg.state_dir).glob("*.json"))

    def keep(self, *records):
        for rec in records:
            dispatch_state.write(self.cfg.state_dir, rec)
        return list(records)


class RedRun(Base):
    def test_a_failed_check_starts_no_fix_round_until_its_run_ends(self):
        cases = [
            ("another check still runs", [FAILED, GOING], "held", False),
            ("a status is pending", [FAILED, {"state": "PENDING"}], "held", False),
            ("the run ended", [FAILED, PASSED], "held", True),
            ("running and nothing failed", [PASSED, GOING], "draft", False),
        ]
        for name, rollup, state, starts in cases:
            with self.subTest(name):
                changes = dispatch_end.handle(self.cfg, FakeHub(raw_pull(draft=True, rollup=rollup)), job(), [])
                self.assertEqual((changes.get("state", "draft"), changes.get("trouble") == "red"), (state, starts), changes)
                if state == "held" and not starts:
                    self.assertEqual(changes["note"], dispatch_end.RED_RUNNING)

    def test_the_event_handler_waits_for_the_run_and_then_starts_the_round(self):
        hub = FakeHub(raw_pull(draft=True, rollup=[FAILED, GOING]))
        self.keep(job())
        dispatch.handle_pull(self.cfg, 7, self.said.append, hub, self.notify, self.popen)
        self.assertEqual(([r["kind"] for r in self.disk()], self.disk()[0]["state"]), (["task"], "held"))
        hub.pulls[7]["statusCheckRollup"] = [FAILED, PASSED]
        dispatch.handle_pull(self.cfg, 7, self.said.append, hub, self.notify, self.popen)
        self.assertEqual([(r["kind"], r["note"]) for r in self.disk()][-1], ("fix", "red"))


def docs_map(conclusion, started, status="COMPLETED", run=52215352343):
    """A PR text / docs-map run as Havne #577's rollup lists it."""
    return {"__typename": "CheckRun", "workflowName": "PR text", "name": "docs-map", "status": status, "conclusion": conclusion,
            "startedAt": started, "detailsUrl": f"https://github.com/o/r/actions/runs/{run}/job/1"}


ATTRIBUTION = {"__typename": "CheckRun", "workflowName": "PR text", "name": "attribution", "status": "COMPLETED",
               "conclusion": "SUCCESS", "startedAt": "2026-12-28T03:18:33Z"}
SCOPE = {"__typename": "CheckRun", "workflowName": "CI", "name": "scope", "status": "COMPLETED", "conclusion": "SUCCESS",
         "startedAt": "2026-12-28T03:18:15Z"}
EARLY, LATE = "2026-12-28T03:10:02Z", "2026-12-28T03:18:43Z"


class LatestRun(Base):
    """Havne #577 and #584: GitHub lists both runs of PR text / docs-map at one head, FAILURE then SUCCESS."""

    CASES = [
        ("failed then passed", [docs_map("FAILURE", EARLY, run=1), docs_map("SUCCESS", LATE)], "green"),
        ("passed then failed", [docs_map("SUCCESS", EARLY, run=1), docs_map("FAILURE", LATE)], "red"),
        ("failed, a newer run still running", [docs_map("FAILURE", EARLY, run=1), docs_map(None, LATE, "IN_PROGRESS")], "pending"),
        ("failed, a newer run queued at the zero time", [docs_map("FAILURE", EARLY, run=1),
                                                         docs_map(None, "0001-01-01T00:00:00Z", "QUEUED")], "red"),
        ("failed with no time", [docs_map("FAILURE", None, run=1), docs_map("SUCCESS", LATE)], "red"),
        ("failed with an unreadable time", [docs_map("FAILURE", "soon", run=1), docs_map("SUCCESS", LATE)], "red"),
        ("failed and passed at the same time", [docs_map("FAILURE", LATE, run=1), docs_map("SUCCESS", LATE)], "red"),
        ("failed with no name", [{**docs_map("FAILURE", EARLY, run=1), "name": ""}, docs_map("SUCCESS", LATE)], "red"),
        ("a failed status context", [{"__typename": "StatusContext", "context": "docs-map", "state": "FAILURE",
                                      "startedAt": EARLY}, docs_map("SUCCESS", LATE)], "red"),
        ("same name in another workflow", [{**docs_map("FAILURE", EARLY, run=1), "workflowName": "CI"},
                                           docs_map("SUCCESS", LATE)], "red"),
    ]

    def test_only_the_newest_run_of_each_check_decides_and_an_unsure_entry_is_kept(self):
        for name, runs, want in self.CASES:
            with self.subTest(name):
                pull = dispatch_hub._pull(raw_pull(rollup=[SCOPE, ATTRIBUTION, *runs]))
                self.assertEqual(pull.checks, want)
                self.assertEqual(pull.running, want == "pending" or "queued" in name)

    def test_a_superseded_red_starts_no_fix_round_and_is_not_in_the_trouble_notes_red_list(self):
        rollup = [SCOPE, ATTRIBUTION, docs_map("FAILURE", EARLY, run=1), docs_map("SUCCESS", LATE)]
        changes = dispatch_end.handle(self.cfg, FakeHub(raw_pull(draft=True, rollup=rollup)), job(), [])
        self.assertNotIn("trouble", changes)
        with mock.patch("tasks.main_ci.red_on_main", return_value={"sha": "b" * 40, "jobs": ["docs-map"]}):
            self.assertEqual(dispatch_end._main_failed(self.cfg, dispatch_hub._pull(raw_pull(rollup=rollup))), (None, []))
            again = [SCOPE, docs_map("SUCCESS", EARLY, run=1), docs_map("FAILURE", LATE)]
            self.assertEqual(dispatch_end._main_failed(self.cfg, dispatch_hub._pull(raw_pull(rollup=again)))[1], ["docs-map"])
        failed_scope = {**SCOPE, "conclusion": "FAILURE"}
        still_red = [failed_scope, ATTRIBUTION, docs_map("FAILURE", EARLY, run=1), docs_map("SUCCESS", LATE)]
        with mock.patch("tasks.main_ci.red_on_main", return_value={"sha": "b" * 40, "jobs": ["docs-map", "scope"]}):
            self.assertEqual(dispatch_end._main_failed(self.cfg, dispatch_hub._pull(raw_pull(rollup=still_red)))[1], ["scope"])

    def test_the_fix_briefs_red_list_leaves_out_a_superseded_red_run(self):
        def run(run_id, conclusion, created):
            return {"id": run_id, "workflow_id": 9, "name": "PR text", "status": "completed", "conclusion": conclusion,
                    "created_at": created}
        proj, answer = SimpleNamespace(github="o/r", github_host="github.com"), SimpleNamespace(pr=7)
        for runs, want in (([run(1, "failure", EARLY), run(2, "success", LATE)], ["ci: green"]),
                           ([run(1, "success", EARLY), run(2, "failure", LATE)], ["ci red now:", "- PR text red, jobs not read"])):
            with self.subTest(want[0]), mock.patch.object(ci, "report", return_value=SimpleNamespace(flows=ci.flows(runs))), \
                    mock.patch.object(brief_pr, "_main_red", return_value=(set(), "")):
                self.assertEqual(brief_deep.red(proj, answer)[:len(want)], want)

    def test_the_event_handler_starts_no_fix_round_on_a_superseded_red(self):
        hub = FakeHub(raw_pull(draft=True, rollup=[docs_map("FAILURE", EARLY, run=1), docs_map("SUCCESS", LATE)]))
        self.keep(job())
        dispatch.handle_pull(self.cfg, 7, self.said.append, hub, self.notify, self.popen)
        self.assertEqual([r["kind"] for r in self.disk()], ["task"])
        self.popen.assert_not_called()


class PersonReview(Base):
    def test_only_the_owners_review_at_the_head_that_says_something_counts(self):
        found = person_review.at_head(REVIEWS, COMMENTS, "owner1", HEAD)
        self.assertEqual([(r["id"], r["body"], len(r["comments"])) for r in found], [(11, "Two fixes\nbefore ready.", 0), (12, "", 2)])
        self.assertEqual(found[1]["comments"][1]["line"], 7)
        self.assertEqual(person_review.at_head(REVIEWS, COMMENTS, "", HEAD), [])
        self.assertEqual(person_review.first_words(found, 60), "app/Gauge.qml:40: Bound the footer to the tile width.")
        self.assertEqual([r["id"] for r in person_review.not_ours(found, [{"review": {"id": "11"}}])], [12])

    def test_a_persons_review_at_the_head_holds_the_pull_request_for_a_fix_round(self):
        cases = [
            ("a review at the head", [ASKED], [], "owner1", True),
            ("a review of another head", [{**ASKED, "head": "b" * 40}], [], "owner1", False),
            ("a review the records posted", [ASKED], [{"review": {"id": "11", "event": "COMMENT"}}], "owner1", False),
            ("a project with no owner login", [ASKED], [], None, False),
            ("no review", [], [], "owner1", False),
        ]
        for name, reviews, posted, login, holds in cases:
            with self.subTest(name):
                hub = FakeHub(raw_pull(draft=True))
                hub.person[7] = reviews
                review.posted.return_value = posted
                changes = dispatch_end.handle(make_config(self.root, owner=login), hub, job(), [])
                self.assertEqual("trouble" in changes, holds, changes)
                if holds:
                    self.assertEqual(changes["trouble"], "held: a person's review at the head asks for changes: Two fixes before ready.")

    def test_a_review_that_cannot_be_read_holds_the_pull_request_unarmed(self):
        hub = FakeHub(raw_pull())
        real, hub.person_reviews = hub.person_reviews, mock.Mock(side_effect=dispatch_end.HubError("gh api failed"))
        changes = dispatch_end.handle(self.cfg, hub, job(state="ready"), [])
        self.assertEqual((changes["state"], "trouble" in changes, hub.calls.count("arm 7")), ("held", False, 0))
        hub.person_reviews = real
        self.assertEqual(dispatch_end.handle(self.cfg, hub, job(state="ready"), [])["state"], "armed")

    def test_the_hub_reads_reviews_then_their_inline_comments(self):
        asked = []

        def run(args, **kw):
            asked.append(args[-1])
            return completed(json.dumps(COMMENTS if "/comments" in args[-1] else REVIEWS))
        found = Hub("o/demo", run).person_reviews(7, "owner1", HEAD)
        self.assertEqual(([r["id"] for r in found], asked),
                         ([11, 12], ["repos/o/demo/pulls/7/reviews?per_page=100&page=1", "repos/o/demo/pulls/7/comments?per_page=100&page=1"]))
        asked.clear()
        self.assertEqual((Hub("o/demo", run).person_reviews(7, "nobody", HEAD), len(asked)), ([], 1))

    def test_the_fix_brief_carries_the_review_body_and_each_inline_comment(self):
        def run(args, **kw):
            data = COMMENTS if "/comments" in args[-1] else REVIEWS
            return SimpleNamespace(returncode=0, stdout=json.dumps(data).encode(), stderr=b"")
        proj = SimpleNamespace(github="o/demo", github_host="github.com", owner="owner1")
        answer = SimpleNamespace(pr=7, head=HEAD)
        lines = brief_pr.person_lines(proj, answer, run)
        self.assertEqual(lines[:3], ["a person's review at the head:", "  Two fixes before ready.",
                                     "- app/Gauge.qml:40: Bound the footer to the tile width."])
        self.assertTrue(lines[3].startswith("- app/Chip.qml:7: word word"))
        self.assertEqual((len(lines), lines[-1].endswith("...")), (3 + brief_pr.COMMENT_LINES, True))
        self.assertEqual(brief_pr.said_lines(proj, answer, run)[:1], ["a person's review at the head:"])
        self.assertEqual(brief_pr.person_lines(SimpleNamespace(github="o/demo", github_host="github.com", owner=None), answer, run), [])
        review.posted.return_value = [{"review": {"id": 11}}, {"review": {"id": 12}}]
        self.assertEqual(brief_pr.person_lines(proj, answer, run), [])


class WarmWorktree(Base):
    def make(self, kind, on_branch="dispatch/x", merges=True):
        old = self.root / "old"
        old.mkdir(exist_ok=True)
        calls = []

        def run(cmd, **kw):
            calls.append(cmd[3:])
            if "--abbrev-ref" in cmd:
                return completed(on_branch + "\n")
            return completed("", 0 if merges or "merge" not in cmd else 1, "not a fast-forward")
        tree = dispatch_job.make_worktree(self.cfg, job(kind=kind, round=1, prev_worktree=str(old), retry=None if kind == "fix" else "fresh"), run)
        return tree == old, calls

    def test_a_fix_round_takes_the_earlier_rounds_clean_worktree_at_the_remote_head(self):
        warm, calls = self.make("fix")
        self.assertTrue(warm)
        self.assertIn(["merge", "--ff-only", "origin/dispatch/x"], calls)
        self.assertFalse(any(c[:2] == ["worktree", "remove"] or c[:2] == ["worktree", "add"] for c in calls), calls)

    def test_a_worktree_that_cannot_be_moved_forward_or_belongs_to_a_task_retry_is_replaced(self):
        for name, kw in (("diverged", {"kind": "fix", "merges": False}), ("another branch", {"kind": "fix", "on_branch": "main"}),
                         ("a task retry", {"kind": "task"})):
            with self.subTest(name):
                warm, calls = self.make(**kw)
                self.assertFalse(warm)
                self.assertEqual([c[:2] for c in calls if c[0] == "worktree" and c[1] in ("remove", "add")],
                                 [["worktree", "remove"], ["worktree", "add"]])


class VoidRetry(Base):
    def rounds(self, first_state, first_ended, retry="resume", state="blocked"):
        live = job(kind="fix", round=1, state=first_state, started="2026-12-21T15:09:12-06:00", ended=first_ended)
        ghost = job(kind="fix", round=2, state=state, transient=True, retry=retry, started="2026-12-21T15:09:16-06:00",
                    ended="2026-12-21T15:09:18-06:00", note="the job could not run: git worktree failed")
        return self.keep(job(state="held", started="2026-12-21T13:43:46-06:00"), live, ghost)

    def test_an_ended_retry_that_began_while_its_round_still_ran_counts_for_nothing(self):
        cases = [
            ("the round still runs", "running", None, "resume", "blocked", [0, 1]),
            ("the round ended after the retry began", "stopped", "2026-12-21T15:55:44-06:00", "resume", "blocked", [0, 1]),
            ("the round ended before the retry began", "lost", "2026-12-21T15:09:16-06:00", "resume", "blocked", [0, 1, 2]),
            ("a round a person resumed", "stopped", "2026-12-21T15:55:44-06:00", "reuse", "blocked", [0, 1, 2]),
            ("the retry itself still runs", "running", None, "resume", "running", [0, 1, 2]),
        ]
        for name, state, ended, retry, ghost, kept in cases:
            with self.subTest(name):
                self.cfg = make_config(self.root, state_dir=self.root / name.replace(" ", "-"))
                self.rounds(state, ended, retry, ghost)
                self.assertEqual(([r["round"] for r in self.disk()], self.files()), (kept, [0, 1, 2]))

    def test_a_void_retry_that_still_runs_holds_its_slot_and_is_the_items_latest(self):
        self.rounds("running", None, state="running")
        records = self.disk()
        self.assertEqual((dispatch_state.latest(records, "x")["round"], sum(r["state"] == "running" for r in records)), (2, 2))

    def test_the_round_that_ran_decides_and_the_void_retry_blocks_nothing(self):
        self.rounds("stopped", "2026-12-21T15:55:44-06:00")
        tool = self.disk()[-1]
        tool.update(stop="tool", stop_call="verify --changed")
        self.keep(tool)
        with mock.patch.object(dispatch_job, "make_worktree"), mock.patch.object(dispatch_retry, "unpushed", return_value=False):
            dispatch_retry.retry_all(self.cfg, FakeHub(raw_pull()), self.disk(), self.notify, self.said.append, self.popen,
                                     lambda cmd, **kw: completed("2\n" if "rev-list" in cmd else ""), lambda: 64.0, lambda cfg: None)
        new = self.disk()[-1]
        self.assertEqual((new["round"], new["retry"], new["state"], new["avoid_call"]), (2, "resume", "running", "verify --changed"))
        self.assertFalse(any("blocked" in line for line in self.said + self.sent), self.said)


class RefusedPid(Base):
    def alive(self, log, denied=True, alive=False):
        rec = job(state="running", runner_pid=4242, log=log and str(log))
        return dispatch_state.runner_alive(rec, lambda pid: alive, denied=lambda pid: denied)

    def test_a_pid_the_caller_may_not_open_is_alive_only_while_the_stream_log_is_fresh(self):
        log = self.root / "x-0.stream.log"
        log.write_bytes(b"")
        self.assertEqual((self.alive(log), self.alive(log, denied=False), self.alive(None), self.alive(self.root / "none.log")),
                         (True, False, False, False))
        os.utime(log, (time.time() - dispatch_state.BEAT_FRESH_S - 60,) * 2)
        self.assertEqual((self.alive(log), self.alive(log, alive=True)), (False, True))
        dispatch_job.touch(log)
        self.assertTrue(self.alive(log))

    def test_a_pid_this_process_may_open_or_that_ended_is_not_refused_and_the_lane_check_stays_strict(self):
        ended = subprocess.Popen([sys.executable, "-c", "pass"])
        ended.wait()
        self.assertEqual((dispatch_state.refused(os.getpid()), dispatch_state.refused(ended.pid), dispatch_state.refused(0)),
                         (False, False, False))
        if os.name == "nt":
            # trap: the hosted runner's elevated administrator token may open pid 4, which an ordinary user is refused
            elevated = bool(ctypes.windll.shell32.IsUserAnAdmin())
            self.assertEqual((dispatch_state.refused(4), lane_status.alive(4)), (not elevated, elevated))

    def fresh_soon(self, log: Path, wait_s: float = 5.0) -> bool:
        """Whether the log reads fresh to a refused pid's check within `wait_s`, the beat being a thread of its own."""
        end = time.time() + wait_s
        while not self.alive(log) and time.time() < end:
            time.sleep(0.01)
        return self.alive(log)

    def test_the_runners_beat_makes_a_missing_log_and_touches_it_each_beat_until_it_ends(self):
        log = self.root / "logs" / "x-0.stream.log"
        old = (time.time() - dispatch_state.BEAT_FRESH_S - 60,) * 2
        with dispatch_job.Beat(log, period=0.01):
            self.assertTrue(self.alive(log))
            os.utime(log, old)
            self.assertTrue(self.fresh_soon(log))
        os.utime(log, old)
        time.sleep(0.1)
        self.assertFalse(self.alive(log))

    def test_a_refused_runner_pid_reads_live_through_the_rounds_pre_read_after_its_client_exited(self):
        """The client's log last changed when the client exited; the pre-read, up to 15 minutes, runs after it."""
        cfg = make_config(self.root)
        cfg.repo.mkdir(parents=True)
        seen = []

        def pre_read(cfg, rec, changes, tree, run):
            log = Path(dispatch_state.on_disk(cfg.state_dir, rec)["log"])
            os.utime(log, (time.time() - dispatch_state.BEAT_FRESH_S - 60,) * 2)
            seen.append(self.fresh_soon(log))
            return {}
        self.run_round(cfg, "x", pre_read)
        self.assertEqual(seen, [True])

    def run_round(self, cfg, item: str, pre_read=lambda cfg, rec, changes, tree, run: {}, free=None) -> dict:
        """One round of `item` through run_job with its client, worktree and pre-read faked; its record on disk."""
        rec = dispatch_state.new_record(item, "task", f"do {item}", "sonnet", "high", False, None)
        rec.update(lane="dispatch1")
        with mock.patch("tasks.dispatch_run.dispatch_env.build", return_value=mock.Mock()), \
                mock.patch("tasks.dispatch_run.dispatch_job.make_worktree", return_value=self.root / "tree"), \
                mock.patch("tasks.dispatch_run.dispatch_job.footer", return_value="You are dispatch1."), \
                mock.patch("tasks.dispatch_run.dispatch_job.run_client", return_value=dispatch_job.Client(0, None, 5)), \
                mock.patch("tasks.dispatch_run.dispatch_job.dirty", return_value=False), \
                mock.patch("tasks.dispatch_unpushed.changed", return_value=False), \
                mock.patch("tasks.dispatch_run.dispatch_job.free_gb", return_value=free), \
                mock.patch("tasks.dispatch_run.dispatch_preread.fields", side_effect=pre_read), \
                mock.patch("tasks.dispatch_run.dispatch_env.guard"), \
                mock.patch("tasks.dispatch_run.dispatch_leave.rebase", return_value=""), \
                mock.patch("tasks.dispatch_run.dispatch_prepare.prepare"), \
                mock.patch("tasks.dispatch_run.dispatch_strand.tree_head", return_value=HEAD), \
                mock.patch.object(dispatch_state, "BEAT_S", 0.01):
            dispatch_run.run_job(cfg, mock.Mock(), rec, FakeHub(raw_pull(draft=True)), self.notify, run=mock.Mock(),
                                 fill=lambda: None)
        return dispatch_state.on_disk(cfg.state_dir, rec)

    def test_the_usage_read_orders_a_round_whose_pre_read_closes_late_at_its_clients_exit(self):
        """x's client exits first and its pre-read runs while y's round runs and closes; x's beat touches its log after y's
        close, yet x's usage windows are the older and must not pass y's."""
        cfg = make_config(self.root)
        cfg.repo.mkdir(parents=True)
        later = []

        def pre_read(cfg, rec, changes, tree, run):
            later.append(self.run_round(cfg, "y"))
            log, other, end = Path(rec["log"]), Path(later[0]["log"]), time.time() + 5.0
            while os.path.getmtime(log) <= os.path.getmtime(other) and time.time() < end:
                time.sleep(0.01)
            self.assertGreater(os.path.getmtime(log), os.path.getmtime(other))
            return {}
        x = self.run_round(cfg, "x", pre_read)
        self.assertEqual(dispatch_usage.recent_logs(dispatch_state.read_all(cfg.state_dir)),
                         [Path(x["log"]), Path(later[0]["log"])])

    def test_a_new_rounds_log_is_made_empty_at_its_claim_when_an_earlier_job_left_one_of_its_name(self):
        """A requeued item starts at round 0 again; a round that ends before its client (the memory gate here) leaves no
        dropped job's events under its record's log."""
        cfg = make_config(self.root, min_free_gb=8)
        cfg.repo.mkdir(parents=True)
        log = cfg.state_dir / "logs" / "x-0.stream.log"
        log.parent.mkdir(parents=True)
        log.write_bytes(b'{"type": "result"}\n')
        rec = self.run_round(cfg, "x", free=1.0)
        self.assertEqual((rec["state"], rec["log"], log.read_bytes()), ("blocked", str(log), b""))


class Continued(Base):
    def stopped(self, **kw):
        tree = self.root / "tree"
        tree.mkdir(exist_ok=True)
        return job(pr=None, head=None, state="stopped", stop="wall", worktree=str(tree), **kw)

    def retry(self, records, ahead=2, **kw):
        self.keep(*records)
        dispatch_retry.retry_all(self.cfg, FakeHub(), records, self.notify, self.said.append, self.popen,
                                 lambda cmd, **k: completed(f"{ahead}\n" if "rev-list" in cmd else ""),
                                 kw.get("free", lambda: 64.0), lambda cfg: kw.get("held"))
        return self.disk()

    def test_a_task_that_stopped_at_its_wall_or_token_budget_is_continued_once_in_its_worktree(self):
        first = self.stopped()
        recs = self.retry([first])
        new = recs[-1]
        self.assertEqual((new["round"], new["kind"], new["retry"], new["continued"], new["prev_worktree"], new["state"]),
                         (1, "task", "reuse", "wall", first["worktree"], "running"))
        self.assertIn("one automatic round", self.sent[-1])
        self.assertEqual([s.kind for s in dispatch_m68.record_steps("x", [first, new, {**new, "continued": None}])], ["resume"])
        new.update(state="unfinished", stop="tokens", worktree=first["worktree"])
        self.assertEqual(len(self.retry([first, new])), 2)

    def test_what_is_not_continued(self):
        gone = self.stopped()
        gone["worktree"] = str(self.root / "gone")
        cases = [
            ("no commit on the branch", [self.stopped()], {"ahead": 0}),
            ("a fix round", [self.stopped(kind="fix")], {}),
            ("a job with a pull request", [{**self.stopped(), "pr": 7}], {}),
            ("a stall stop", [{**self.stopped(), "stop": "stall"}], {}),
            ("its worktree is gone", [gone], {}),
            ("the build slot is held", [self.stopped()], {"held": "the build slot is held"}),
            ("a retried round while the build slot is held", [self.stopped(retry="fresh")], {"held": "the build slot is held"}),
        ]
        for name, records, kw in cases:
            with self.subTest(name):
                self.cfg = make_config(self.root, state_dir=self.root / name.replace(" ", "-"))
                self.assertEqual(len(self.retry(records, **kw)), 1)

    def test_uncommitted_work_alone_is_continued_and_the_brief_says_what_the_round_is(self):
        recs = self.retry([{**self.stopped(), "state": "unfinished"}], ahead=0)
        self.assertEqual(recs[-1]["continued"], "wall")
        with mock.patch("agent_tools.brief.build", side_effect=lambda proj, lane, task_file: Path(task_file).read_text(encoding="utf-8")):
            text = dispatch_job.footer(None, self.cfg, recs[-1], "dispatch1", self.root / "tree")
        self.assertIn("stopped at its wall budget", text)
        self.assertNotIn(dispatch_job.RESUMED, text)


if __name__ == "__main__":
    unittest.main()
