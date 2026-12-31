"""A job keeps its work and its pull request with no person's step: a stream event with a text message, the one continued round after a lost, failed or tool-stopped round, the cause in a second fault's block, a pull request found by its branch, a head someone pushed on top adopted, a lifted block read again, and a fix round's deep brief."""

import clean_env  # noqa: F401  # isort: skip
import json
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from agent_tools import brief_deep, brief_pr, ci, owner, review  # noqa: E402
from tasks import dispatch, dispatch_job, dispatch_m68, dispatch_retry, dispatch_run, dispatch_state  # noqa: E402
from tasks.dispatch_config import DispatchError  # noqa: E402
from tests import dispatch_fakes  # noqa: E402
from tests.dispatch_fakes import FakeClient, FakeHub, assistant, completed, make_config, raw_pull, result, with_hooks  # noqa: E402

HEAD, NEXT = "a" * 40, "b" * 40
TEXT_EVENT = {"type": "system", "subtype": "notice", "message": "the client says something in plain text"}
FAILED = {"status": "COMPLETED", "conclusion": "FAILURE"}


def job(**kw):
    rec = dispatch_state.new_record("x", kw.pop("kind", "task"), "do x", "sonnet", "high", False, None, kw.pop("round", 0))
    rec.update({"pr": None, "head": None, "lane": "dispatch1", "state": "draft", **kw})
    return rec


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.cfg = make_config(self.root)
        self.tree = self.root / "kept"
        self.tree.mkdir()
        self.sent, self.said = [], []
        self.popen = mock.Mock(return_value=SimpleNamespace(pid=4242))
        for name, value in (("tasks.stop_writes.reason", None), ("tasks.dispatch_end.held_items", [])):
            patcher = mock.patch(name, return_value=value)
            patcher.start()
            self.addCleanup(patcher.stop)

    def notify(self, key, text):
        self.sent.append(text)
        return text

    def disk(self):
        return dispatch_state.read_all(self.cfg.state_dir)

    def keep(self, *records):
        for rec in records:
            dispatch_state.write(self.cfg.state_dir, rec)
        return list(records)

    def git(self, dirty=True, ahead=2):
        def run(cmd, **kw):
            if "status" in cmd:
                return completed(" M a.py\n" if dirty else "")
            return completed(f"{ahead}\n" if "rev-list" in cmd else "")
        return run

    def retry(self, records, hub=None, **kw):
        self.keep(*records)
        dispatch_retry.retry_all(self.cfg, hub or FakeHub(), records, self.notify, self.said.append, self.popen,
                                 self.git(**kw), lambda: 64.0, lambda cfg: None)
        return self.disk()

    def handle(self, hub, *records, extra=None):
        self.keep(*records)
        return dispatch.handle_pull(self.cfg, 7, self.said.append, hub, self.notify, self.popen, extra)


class TextMessage(Base):
    def log(self, events):
        path = self.cfg.state_dir / "logs" / "x-0.stream.log"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("\n".join(json.dumps(e) for e in events) + "\n", encoding="utf-8")
        return path

    def test_an_event_whose_message_is_a_text_is_read_past_by_every_stream_reader(self):
        asked = assistant("m", tool="SendMessage", args={"to": "lane1", "message": "QUESTION: a or b? lean a"}, call_id="s")
        log = self.log([TEXT_EVENT, assistant("m", tool="Edit", args={"file_path": "src/a.py"}, call_id="e"), asked, result()])
        self.assertEqual(dispatch_job.denials(self.cfg, log), (0, None))
        self.assertEqual(dispatch_job.asked(self.cfg, log, "lane1"), "a or b? lean a")
        calls = dispatch_job._named(self.cfg, {"item": "x", "round": 1})
        self.assertIn("src/a.py", calls)

    def test_a_finished_job_with_a_text_event_in_its_stream_ends_at_its_draft_not_lost(self):
        rec = job(lane="dispatch1")
        self.cfg.repo.mkdir(parents=True)

        def git(args, **kw):
            if "add" in args:
                Path(args[args.index("add") + 3]).mkdir(parents=True, exist_ok=True)
            return completed(HEAD + "\n" if "rev-parse" in args else "")
        with mock.patch("tasks.dispatch_job.footer", return_value="You are dispatch1.\n\nTask: x"), \
                mock.patch("tasks.dispatch_job.time.monotonic", lambda: 0.0):
            out = dispatch_run.run_job(self.cfg, mock.Mock(), rec, FakeHub(raw_pull(draft=True)), self.notify, run=git,
                                       popen=lambda *a, **k: FakeClient([TEXT_EVENT, result()]), fill=lambda: None)
        self.assertEqual((out["state"], out["pr"], out["denials"]), ("draft", 7, 0))


class KeptWork(Base):
    def test_a_round_that_left_uncommitted_work_is_continued_once_in_its_worktree(self):
        cases = [
            ("a lost task", job(state="lost", fault="lost"), "task", "lost", None),
            ("a failed task", job(state="failed", fault="failed"), "task", "failed", None),
            ("a tool stop that ended unfinished", job(state="unfinished", stop="tool", stop_call="Bash build"), "task", "tool", "Bash build"),
            ("a lost round an earlier fill left unfinished", job(state="unfinished", fault="lost"), "task", "lost", None),
            ("a lost job with a pull request", job(state="lost", fault="lost", pr=7, head=HEAD), "fix", "lost", None),
            ("a tool-stopped fix round", job(kind="fix", round=1, state="stopped", stop="tool", pr=7, head=HEAD, stop_call="Bash t"), "fix", "tool", "Bash t"),
            ("a retried round that faulted again", job(state="failed", fault="failed", retry="fresh", round=1), "task", "failed", None),
            ("a fix round stopped on its uncommitted work", job(kind="fix", round=1, state="stopped", stop="uncommitted", pr=7, head=HEAD), "fix", "uncommitted", None),
        ]
        for name, rec, kind, stop, avoid in cases:
            with self.subTest(name):
                self.cfg = make_config(self.root, state_dir=self.root / name.replace(" ", "-"))
                self.popen.reset_mock()
                hub = FakeHub(raw_pull(armed=True, branch="dispatch/other"))
                new = self.retry([{**rec, "worktree": str(self.tree)}], hub)[-1]
                self.assertEqual((new["kind"], new["retry"], new["continued"], new["prev_worktree"], new["avoid_call"], new["pr"]),
                                 (kind, "reuse", stop, str(self.tree), avoid, rec["pr"]))
                self.assertEqual(("disarm 7" in hub.calls, self.popen.call_count), (kind == "fix", 1))
                self.assertIn("one automatic round", self.sent[-1])
                self.assertEqual(dispatch_m68.record_steps("x", [new]), [])

    def test_what_keeps_its_old_end(self):
        again = job(state="stopped", stop="wall", continued="wall")
        cases = [
            ("an item that had its continued round", [again, job(state="lost", fault="lost", round=1)], {}, "unfinished"),
            ("a clean tree retries fresh", [job(state="lost", fault="lost")], {"dirty": False, "ahead": 0}, "running"),
            ("a block on a cause that passes", [job(state="blocked", transient=True)], {}, "unfinished"),
            ("a safety job with a pull request", [job(state="lost", fault="lost", pr=7, head=HEAD, safety=True)], {}, "unfinished"),
            ("a safety job stopped on its uncommitted work", [job(state="stopped", stop="uncommitted", pr=7, head=HEAD, safety=True)], {}, "stopped"),
            ("a stop on uncommitted work after the continued round",
             [job(state="stopped", stop="wall", continued="wall"), job(kind="fix", round=1, state="stopped", stop="uncommitted", pr=7, head=HEAD)], {}, "stopped"),
            ("a tool stop left unfinished whose tree is gone", [job(state="unfinished", stop="tool", worktree=str(self.root / "gone"))], {}, None),
            ("an unfinished exit with no fault", [job(state="unfinished")], {}, None),
            ("a pull request that cannot be disarmed", [job(state="lost", fault="lost", pr=7, head=HEAD)], {"hub": FakeHub(raw_pull(armed=True), disarm_works=False)}, None),
        ]
        for name, records, kw, state in cases:
            with self.subTest(name):
                self.cfg = make_config(self.root, state_dir=self.root / name.replace(" ", "-"))
                recs = self.retry([{**r, "worktree": r["worktree"] or str(self.tree)} for r in records], kw.pop("hub", FakeHub(raw_pull())), **kw)
                self.assertFalse(any(r.get("continued") and r["state"] == "running" for r in recs), recs[-1])
                self.assertEqual(recs[-1]["state"] if state else len(recs), state or len(records))

    def test_the_brief_says_what_the_continued_round_holds(self):
        new = job(retry="reuse", continued="lost", round=1)
        with mock.patch("agent_tools.brief.build", side_effect=lambda proj, lane, task_file: Path(task_file).read_text(encoding="utf-8")), \
                mock.patch.object(dispatch_job, "unwritten", return_value=[]):
            text = dispatch_job.footer(None, self.cfg, new, "dispatch1", self.tree)
        self.assertIn("ended with no result (its runner died)", text)
        self.assertNotIn(dispatch_job.RESUMED, text)
        fix = job(kind="fix", pr=7, continued="tool", note="continued by the dispatcher after its tool budget")
        self.assertEqual(dispatch_job.fix_lead(self.cfg, fix), (
            "this round is due: continued by the dispatcher after its tool budget", dispatch_job.CONTINUED.format(stop="tool")))
        kept = job(kind="fix", pr=7, continued="uncommitted", note="n")
        self.assertEqual(dispatch_job.fix_lead(self.cfg, kept), ("this round is due: n", dispatch_job.KEPT))
        took = job(kind="fix", pr=7, kept_work=str(self.tree), note="held")
        self.assertEqual(dispatch_job.fix_lead(self.cfg, took), ("this round is due: held", dispatch_job.RESUMED))

    def test_a_fix_round_takes_the_tree_that_holds_its_branch_and_its_uncommitted_work(self):
        area = self.cfg.worktree_root / "dispatch-area.tests"
        area.mkdir(parents=True)
        mine = self.root / "mine"
        listed = f"worktree {self.cfg.repo}\nbranch refs/heads/main\n\nworktree {area}\nbranch refs/heads/dispatch/x\n"
        fresh = self.cfg.worktree_root / "dispatch-x-2"
        cases = [
            ("its record names the tree", str(area), "dispatch/x", listed, area),
            ("its record names no tree and the area tree holds the branch", None, "dispatch/x", listed, area),
            ("the tree stands on another branch", str(area), "dispatch/y", listed, None),
            ("only a tree outside the dispatcher's holds the branch", None, "dispatch/x", listed.replace(str(area), str(mine)), fresh),
        ]
        for name, prev, branch, listing, want in cases:
            with self.subTest(name):
                calls = []

                def git(cmd, calls=calls, branch=branch, listing=listing, **kw):
                    calls.append(cmd)
                    if "status" in cmd:
                        return completed(" M a.py\n")
                    if "--show-toplevel" in cmd:
                        return completed(f"{cmd[2]}\n")
                    return completed(branch + "\n" if "--abbrev-ref" in cmd else listing if "list" in cmd else "")
                rec = job(kind="fix", round=2, pr=7, head=HEAD, prev_worktree=prev)
                if want is None:
                    with self.assertRaisesRegex(dispatch_job.JobError, "has uncommitted work: finish it there"):
                        dispatch_job.make_worktree(self.cfg, rec, git)
                    continue
                self.assertEqual(dispatch_job.make_worktree(self.cfg, rec, git), want)
                self.assertEqual(rec.get("kept_work"), str(area) if want == area else None)
                self.assertFalse(any("remove" in c or str(mine) in c for c in calls))

    def test_a_failed_exit_with_uncommitted_work_keeps_its_fault_so_the_next_fill_continues_it(self):
        self.cfg.repo.mkdir(parents=True)

        def git(args, **kw):
            if "add" in args:
                Path(args[args.index("add") + 3]).mkdir(parents=True, exist_ok=True)
            return completed(" M a.py\n" if "status" in args else "", 1 if "rev-parse" in args else 0)
        with mock.patch("tasks.dispatch_job.footer", return_value="You are dispatch1.\n\nTask: x"), \
                mock.patch("tasks.dispatch_job.time.monotonic", lambda: 0.0):
            out = dispatch_run.run_job(self.cfg, mock.Mock(), job(), FakeHub(), self.notify,
                                       run=with_hooks(git, self.cfg.repo / "hooks"),
                                       popen=lambda *a, **k: FakeClient([assistant("m")], code=1), fill=lambda: None)
        self.assertEqual((out["state"], out["fault"], dispatch_retry.pause(out)), ("unfinished", "failed", "failed"))
        self.assertEqual(dispatch_retry.paused([out]), [out])


class SafetyRound(Base):
    """A lost or failed safety job with a pull request gets one automatic fix round in its clean kept tree, at most once
    per head, and the round never disarms, arms or marks it ready."""

    def lost(self, **kw):
        return job(**{"state": "lost", "fault": "lost", "pr": 7, "head": HEAD, "safety": True, "intent": "keep x",
                      "worktree": str(self.tree), **kw})

    def no_pull_writes(self, hub):
        self.assertFalse([c for c in hub.calls if c.split()[0] in ("arm", "disarm", "ready", "draft")], hub.calls)

    def test_a_clean_tree_gets_one_fix_round_there_never_disarmed(self):
        for state in ("lost", "failed"):
            with self.subTest(state):
                self.cfg = make_config(self.root, state_dir=self.root / state)
                self.popen.reset_mock()
                hub = FakeHub(raw_pull(armed=self.cfg.owner))
                recs = self.retry([self.lost(state=state, fault=state)], hub, dirty=False)
                new = recs[-1]
                self.assertEqual((new["kind"], new["retry"], new["continued"], new["safety_round"], new["prev_worktree"], new["pr"]),
                                 ("fix", "reuse", state, HEAD, str(self.tree), 7))
                self.assertEqual(self.popen.call_count, 1)
                self.no_pull_writes(hub)
                self.assertIn(dispatch_job.SAFETY_ROUND, dispatch_job.fix_lead(self.cfg, new))

    def test_a_dirty_tree_gets_no_round(self):
        recs = self.retry([self.lost()], FakeHub(raw_pull()), dirty=True)
        self.assertEqual((len(recs), recs[-1]["state"], self.popen.call_count), (1, "unfinished", 0))

    def test_no_second_round_at_a_head(self):
        cases = [
            ("the round itself faulted", [self.lost(), self.lost(kind="fix", round=1, retry="reuse", continued="lost", safety_round=HEAD)]),
            ("a later round faulted at the same head",
             [self.lost(state="draft", fault=None, kind="fix", round=1, retry="reuse", continued="lost", safety_round=HEAD),
              self.lost(kind="fix", round=2, state="failed", fault="failed")]),
        ]
        for name, records in cases:
            with self.subTest(name):
                self.cfg = make_config(self.root, state_dir=self.root / name.replace(" ", "-"))
                self.popen.reset_mock()
                hub = FakeHub(raw_pull())
                recs = self.retry(records, hub, dirty=False)
                self.assertEqual((len(recs), recs[-1]["state"], self.popen.call_count), (len(records), "blocked", 0))
                self.no_pull_writes(hub)
        self.cfg = make_config(self.root, state_dir=self.root / "a-new-head")
        moved = [self.lost(state="draft", fault=None, kind="fix", round=1, retry="reuse", continued="lost", safety_round=HEAD),
                 self.lost(kind="fix", round=2, state="failed", fault="failed", head=NEXT)]
        self.assertEqual(self.retry(moved, FakeHub(raw_pull(head=NEXT)), dirty=False)[-1]["safety_round"], NEXT)

    def test_the_rounds_end_arms_nothing_and_marks_nothing_ready(self):
        hub = FakeHub(raw_pull())
        new = self.retry([self.lost()], hub, dirty=False)[-1]
        for draft in (True, False):
            with self.subTest(draft=draft):
                hub = FakeHub(raw_pull(draft=draft))
                with mock.patch.object(dispatch_run.dispatch_end, "others", return_value=[]):
                    dispatch_run._finish(self.cfg, hub, dict(new), HEAD, self.git(dirty=False))
                self.no_pull_writes(hub)


class Causes(Base):
    def test_a_second_fault_keeps_what_the_round_ended_on(self):
        first = job(state="failed", fault="failed")
        second = job(state="blocked", transient=True, retry="resume", round=1,
                     note="the job could not run: git worktree failed: error: failed to delete 'x'")
        recs = self.retry([first, second], dirty=False)
        once = "blocked again after one retry: the job could not run: git worktree failed: error: failed to delete 'x'"
        self.assertEqual(recs[-1]["note"], once)
        self.assertIn("failed to delete", self.sent[-1])
        self.assertEqual(self.retry(recs, dirty=False)[-1]["note"], once)
        stacked = {**recs[-1], "note": "blocked again after one retry: " + once}
        self.assertEqual(self.retry([recs[0], stacked], dirty=False)[-1]["note"], once)
        self.popen.assert_not_called()

    def test_a_lost_record_carries_the_last_line_of_its_runner_log(self):
        for said, note in (("Traceback\n  File x\nAttributeError: 'str' object has no attribute 'get'\n\n",
                            "its runner died; its log ends: AttributeError: 'str' object has no attribute 'get'"),
                           ("", "its runner died"), (None, "its runner died")):
            with self.subTest(said=said):
                rec = job(state="running", runner_pid=99)
                log = self.cfg.state_dir / "logs" / "x-0.runner.log"
                log.parent.mkdir(parents=True, exist_ok=True)
                log.unlink(missing_ok=True)
                if said is not None:
                    log.write_text(said, encoding="utf-8")
                lost = dispatch_state.reap_lost(self.cfg, [rec], lambda pid: False)
                self.assertEqual((lost[0]["state"], lost[0]["note"]), ("lost", note))


class FoundPull(Base):
    def test_a_pull_request_on_an_ended_jobs_branch_is_the_jobs(self):
        hub = FakeHub(raw_pull(head=NEXT))
        with mock.patch.object(dispatch_retry, "_ahead", return_value=True):
            self.assertEqual(self.handle(hub, job(state="lost", fault="lost")), 0)
        first, new = self.disk()
        self.assertEqual((first["pr"], first["head"], first["found_pr"]), (7, NEXT, True))
        self.assertEqual((new["kind"], new["retry"], new["pr"]), ("fix", "resume", 7))

    def test_which_pull_requests_are_no_jobs(self):
        cases = [
            ("another branch", job(state="lost", fault="lost"), raw_pull(branch="feature/y")),
            ("a merged one", job(state="lost", fault="lost"), raw_pull(state="MERGED")),
            ("a job that still runs", job(state="running", runner_pid=1), raw_pull()),
            ("a dropped job", job(state="dropped"), raw_pull()),
            ("a report job", job(state="blocked", report=True), raw_pull()),
        ]
        for name, rec, pull in cases:
            with self.subTest(name):
                self.cfg = make_config(self.root, state_dir=self.root / name.replace(" ", "-"))
                with mock.patch("agent_tools.lane_status.alive", return_value=True):
                    self.assertEqual(self.handle(FakeHub(pull), rec), 1)
                self.assertEqual((self.disk()[0]["pr"], self.popen.called), (None, False))

    def test_fill_finds_the_pull_request_of_a_lost_job_before_its_retry(self):
        recs = self.retry([job(state="lost", fault="lost", worktree=str(self.tree))], FakeHub(raw_pull(head=NEXT)))
        self.assertEqual((recs[0]["pr"], recs[-1]["kind"], recs[-1]["pr"], recs[-1]["head"]), (7, "fix", 7, NEXT))
        self.assertIn("pull request #7, taken as the job's", self.said[0])


class Adopted(Base):
    def hub(self, commits, **kw):
        hub = FakeHub(raw_pull(head=NEXT, **kw))
        hub.commit_lists[7] = [(sha, "2026-12-22T10:00:00Z") for sha in commits]
        return hub

    def test_a_head_pushed_on_top_of_the_jobs_is_adopted_and_the_checks_go_on_at_it(self):
        hub = self.hub([HEAD, "c" * 40, NEXT])
        self.handle(hub, job(pr=7, head=HEAD, state="ready"))
        rec = self.disk()[0]
        self.assertEqual((rec["state"], rec["head"], rec["adopted"]), ("armed", NEXT, [NEXT]))
        self.assertIn("arm 7", hub.calls)
        steps = dispatch_m68.record_steps("x", [rec])
        self.assertEqual([(s.kind, s.sources) for s in steps], [("push", ["records"])])
        self.assertEqual(len(dispatch_m68.push_steps("x", [rec], [(NEXT, "2020-01-01T00:00:00+00:00")], dispatch_m68.when("2031-01-01T00:00:00+00:00"))), 1)

    def test_an_adopted_head_with_trouble_starts_the_fix_round_at_that_head(self):
        hub = self.hub([HEAD, NEXT], rollup=[FAILED])
        self.handle(hub, job(pr=7, head=HEAD, state="ready"))
        first, fix = self.disk()
        self.assertEqual((first["adopted"], fix["kind"], fix["head"], fix["note"]), ([NEXT], "fix", NEXT, "red"))

    def test_a_head_that_dropped_the_jobs_push_or_cannot_be_traced_is_moved(self):
        down = self.hub([HEAD, NEXT])
        down.commits = mock.Mock(side_effect=dispatch.HubError("network down"))
        for name, hub in (("a rewrite", self.hub(["c" * 40, NEXT], armed=True)), ("the head under the job's push", self.hub([NEXT, HEAD])),
                          ("commits unread", down)):
            with self.subTest(name):
                self.cfg = make_config(self.root, state_dir=self.root / name.replace(" ", "-"))
                self.handle(hub, job(pr=7, head=HEAD, state="ready"))
                rec = self.disk()[0]
                self.assertEqual((rec["state"], rec["head"], rec.get("adopted")), ("blocked", HEAD, None))
                self.assertTrue(rec["note"].startswith("moved:"))
                self.assertNotIn("arm 7", hub.calls)


class Reread(Base):
    def test_a_block_the_pull_request_lifts_is_read_again_and_any_other_waits_for_a_person(self):
        cases = [
            ("the fix-round cap, now clear", {"stop": "fix_rounds", "note": "red after 2 fix rounds"}, {}, "armed"),
            ("a refused arm", {"note": "no auto-merge: gh pr merge failed: Merge method merge commits are not allowed"}, {}, "armed"),
            ("a moved head that reads as the job's again", {"note": "moved: head bbbbbbb is not the job's last push aaaaaaa"}, {}, "armed"),
            ("the cap on a draft", {"stop": "fix_rounds", "note": "held after 2 fix rounds"}, {"draft": True}, "draft"),
            ("the cap with the check still red", {"stop": "fix_rounds", "note": "red after 2 fix rounds"}, {"rollup": [FAILED]}, "blocked"),
            ("a job that skipped the draft", {"note": "#7 is not a draft at exit"}, {}, "blocked"),
            ("a second fault", {"note": "failed again after one retry"}, {}, "blocked"),
        ]
        for name, fields, pull, state in cases:
            with self.subTest(name):
                self.cfg = make_config(self.root, state_dir=self.root / name.replace(" ", "-"))
                self.sent.clear()
                hub = FakeHub(raw_pull(**pull))
                self.handle(hub, job(pr=7, head=HEAD, state="blocked", **fields))
                rec = self.disk()[-1]
                self.assertEqual((rec["state"], len(self.disk()), "arm 7" in hub.calls), (state, 1, state == "armed"))
                self.assertEqual(rec["stop"], None if state != "blocked" else fields.get("stop"))
                self.popen.assert_not_called()

    def test_a_note_alone_starts_a_round_and_only_still_needs_the_extra_round(self):
        def args(**kw):
            return SimpleNamespace(action="fix", target="7", project="demo", **{"only": [], "note": None, "extra_round": False, "dry_run": False, **kw})
        self.keep(job(pr=7, head=HEAD, state="ready"))
        with mock.patch.object(dispatch.dispatch_config, "load", return_value=self.cfg), mock.patch("sys.stderr"), \
                mock.patch.object(dispatch, "handle_pull", return_value=0) as handle:
            self.assertEqual(dispatch.command(args(note="keep the 12-18 clause"), self.said.append), 0)
            self.assertEqual(handle.call_args.kwargs["extra"], {"only": [], "note": "keep the 12-18 clause"})
            self.assertEqual(dispatch.command(args(), self.said.append), 0)
            self.assertIsNone(handle.call_args.kwargs["extra"])
            self.assertEqual(dispatch.command(args(only=["a.py:1"]), self.said.append), 1)
        self.handle(FakeHub(raw_pull()), extra={"only": [], "note": "keep the 12-18 clause"})
        fix = self.disk()[-1]
        self.assertEqual((fix["kind"], fix["owner_note"], fix["extra_round"]), ("fix", "keep the 12-18 clause", False))
        self.assertEqual([s.kind for s in dispatch_m68.record_steps("x", [fix])], ["fix"])


class DeepBrief(Base):
    REVIEWS = [
        {"id": 1, "user": {"login": "owner1"}, "state": "CHANGES_REQUESTED", "commit_id": HEAD,
         "body": "Hand check: two fixes, nothing else changes.\n\n1. docs/architecture.md: the last sentence reads broken.\n"
                 + "\n".join(f"{n}. fix number {n} {'x' * 90}" for n in range(2, 60))},
        {"id": 2, "user": {"login": "LLMOrc"}, "state": "CHANGES_REQUESTED", "commit_id": NEXT, "body": "Blocker: the cap is off by one.\nSecond line."},
        {"id": 3, "user": {"login": "reader"}, "state": "CHANGES_REQUESTED", "commit_id": HEAD, "body": "superseded"},
        {"id": 4, "user": {"login": "reader"}, "state": "APPROVED", "commit_id": HEAD, "body": "fine now"},
    ]
    COMMENTS = [{"pull_request_review_id": 1, "path": "docs/a.md", "line": n, "body": f"comment {n}"} for n in range(1, 9)]

    def setUp(self):
        super().setUp()
        self.proj = SimpleNamespace(github="o/demo", github_host="github.com", owner="owner1")
        self.answer = SimpleNamespace(pr=7, state="open", head=HEAD, title="t", branch="dispatch/x", holders=[], cross_repo=False)
        for target in (mock.patch.object(review, "posted", return_value=[]),
                       mock.patch.object(brief_deep.pr_hand_check, "read", return_value={"body": "checked by hand:\nrow two"}),
                       mock.patch.object(brief_deep, "Board")):
            target.start()
            self.addCleanup(target.stop)

    def run_gh(self, args, **kw):
        data = self.COMMENTS if "/comments" in args[-1] else self.REVIEWS
        return SimpleNamespace(returncode=0, stdout=json.dumps(data).encode(), stderr=b"")

    def test_what_was_written_is_whole_line_by_line_and_each_standing_request_is_named(self):
        lines = brief_deep.said(self.proj, self.answer, self.run_gh)
        self.assertEqual(lines[:3], ["a person's review at the head:", "  Hand check: two fixes, nothing else changes.",
                                     "  1. docs/architecture.md: the last sentence reads broken."])
        self.assertEqual(lines[brief_deep.BODY_LINES + 1], "  ... 20 more lines on the pull request")
        self.assertEqual(sum(ln.startswith("- docs/a.md:") for ln in lines), 8)
        asks = lines.index("LLMOrc asks for changes (at an earlier head, bbbbbbbb):")
        self.assertEqual(lines[asks + 1:], ["  Blocker: the cap is off by one.", "  Second line.", "hand check at the head:",
                                            "  checked by hand:", "  row two"])
        self.assertFalse(any("superseded" in ln or "reader" in ln or "owner1 asks" in ln for ln in lines))

    def test_reviews_and_comments_are_read_page_by_page_to_a_short_page(self):
        asked = []

        def paged(args, **kw):
            path = args[4]
            asked.append(path.split("/")[-1])
            late = {"id": 200, "user": {"login": "owner1"}, "commit_id": HEAD, "state": "CHANGES_REQUESTED", "body": "the late ask"}
            rows = [late, late, late] if path.endswith("page=2") else [{"id": n, "user": {"login": "x"}} for n in range(100)]
            return SimpleNamespace(returncode=0, stdout=json.dumps(rows).encode(), stderr=b"")
        reviews, comments = brief_deep._reviews(self.proj, self.answer, paged)
        self.assertEqual((len(reviews), len(comments)), (103, 103))
        self.assertEqual(asked, ["reviews?per_page=100&page=1", "reviews?per_page=100&page=2",
                                 "comments?per_page=100&page=1", "comments?per_page=100&page=2"])
        self.assertIn("the late ask", "\n".join(brief_pr.person_lines(self.proj, self.answer, paged)))
        with self.assertRaisesRegex(ci.CiError, "more than 1 pages"):
            ci.Gh("o/demo", paged).pages("pulls/7/reviews", 1)

    def test_a_part_that_cannot_be_read_says_so(self):
        def down(args, **kw):
            return SimpleNamespace(returncode=1, stdout=b"", stderr=b"HTTP 502")
        self.assertEqual(brief_deep.said(self.proj, self.answer, down)[0][:29], "reviews on GitHub: not read (")
        with mock.patch.object(ci, "report", side_effect=ci.CiError("no runs")):
            self.assertEqual(brief_deep.red(self.proj, self.answer), ["ci: not read (no runs)"])

    def flow(self, jobs, red=True):
        return ci.Flow("CI", {"status": "completed", "head_sha": HEAD}, {"id": 1} if red else None, False, jobs)

    def test_each_red_job_carries_its_step_tests_and_failing_lines_and_the_round_is_told_to_reproduce(self):
        long = ci.Job("linux", 2, "failure", "Test", "test", "QmlTest driveview failed", [f"context {n}" for n in range(30)],
                      ["driveview", "panes"], ["FAIL driveview.qml:40 compare()"])
        jobs = [ci.Job("tidy", 1, "failure", "Run clang-tidy", "build", "a.cpp:3: error: x"), long,
                *(ci.Job(f"extra {n}", 10 + n, "failure", None, "other", "boom") for n in range(6))]
        with mock.patch.object(ci, "report", return_value=SimpleNamespace(flows=[self.flow(jobs)])), \
                mock.patch.object(brief_pr, "_main_red", return_value=({"tidy"}, "8265ca9f")):
            lines = brief_deep.red(self.proj, self.answer)
        self.assertEqual(lines[:5], ["ci red now:", "- [build] tidy, step Run clang-tidy: a.cpp:3: error: x [also red on main at 8265ca9f]",
                                     "- [test] linux, step Test: QmlTest driveview failed", "    failed tests: driveview, panes",
                                     "    > FAIL driveview.qml:40 compare()"])
        self.assertEqual((sum(ln.startswith("    ") for ln in lines), sum(ln.startswith("- [") for ln in lines)),
                         (brief_deep.JOB_LINES, brief_deep.JOBS))
        self.assertEqual(lines[-2:], ["- ... 2 more red jobs", brief_deep.REPRODUCE.format(pr=7)])
        with mock.patch.object(ci, "report", return_value=SimpleNamespace(flows=[self.flow([], red=False)])):
            self.assertEqual(brief_deep.red(self.proj, self.answer), ["ci: green"])

    def test_the_fix_job_gets_the_deep_task_with_its_lead_first_and_a_lane_gets_the_short_one(self):
        with mock.patch.object(review, "report", return_value=SimpleNamespace(items=[])), mock.patch.object(review, "repo_at"), \
                mock.patch.object(owner, "find", return_value=self.answer), mock.patch.object(owner, "where", return_value="tree"), \
                mock.patch.object(brief_pr.pr_hand_check, "open_blockers", return_value=[]), \
                mock.patch.object(brief_pr.pr_hand_check, "read", return_value=None), \
                mock.patch.object(brief_deep, "red", return_value=["ci: green"]), mock.patch.object(brief_pr, "ci_lines", return_value=["ci: green"]):
            deep = brief_pr.task(self.proj, 7, self.run_gh, deep=brief_deep.Deep(("this round is due: red", ""))).splitlines()
            lane = brief_pr.task(self.proj, 7, self.run_gh).splitlines()
        self.assertEqual(deep[2:4], ["this round is due: red", "review items: none hold at the head"])
        self.assertIn(f"  39. fix number 39 {'x' * 90}", deep)
        self.assertEqual(deep[-1], "ci: green")
        self.assertGreater(len("\n".join(deep).encode("utf-8")), brief_pr.TASK_BYTES)
        self.assertEqual((len([ln for ln in lane if "fix number" in ln or "Hand check" in ln]), "this round is due: red" in lane), (brief_pr.SAID_LINES, False))
        self.assertLessEqual(len("\n".join(deep).encode("utf-8")), brief_deep.BYTES)

    def test_the_dispatcher_asks_for_the_deep_brief_and_says_what_the_round_is_due_for(self):
        cases = [("red", "this round is due: red (fix what each red job below shows)"),
                 ("conflict", "this round is due: conflict (merge origin/main into the branch, resolve each conflict keeping what both "
                              "sides mean, then build and test the files that conflicted)"),
                 ("held: 2 review items hold at the head: blocker a.py:1: x", "this round is due: held: 2 review items hold at the head: blocker a.py:1: x")]
        for note, line in cases:
            with self.subTest(note), mock.patch.object(dispatch_job.brief, "build", return_value="b") as build:
                dispatch_job.footer(object(), self.cfg, job(kind="fix", pr=7, note=note), "lane", self.tree, 7)
                self.assertEqual(build.call_args.kwargs["deep"], brief_deep.Deep((line,)))
        self.assertEqual(dispatch_job.fix_lead(self.cfg, job(kind="fix", pr=7)), ())


class NotePast(Base):
    def test_a_note_past_the_cap_is_the_one_extra_round(self):
        self.cfg = self.cfg._replace(round_cap=10)
        fixes = [job(kind="fix", round=n, pr=7, head=HEAD, state="blocked") for n in (1, 2)]
        self.handle(FakeHub(raw_pull()), *fixes, extra={"only": [], "note": "one more thing"})
        self.assertEqual(self.disk()[-1]["extra_round"], True)
        with self.assertRaisesRegex(DispatchError, "had its extra round"):
            self.handle(FakeHub(raw_pull()), {**self.disk()[-1], "state": "blocked"}, extra={"only": [], "note": "again"})


def setUpModule():
    dispatch_fakes.unguarded()


if __name__ == "__main__":
    unittest.main()
