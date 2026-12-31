"""A green CI line at the low notify level (ADR-0191): sent, kept, sent at its job's end, or sent as before when unread."""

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

from tasks import ci_green, ci_line, dispatch_config, dispatch_event, dispatch_run, pr_hand_check, pr_notify  # noqa: E402
from tasks.board import TaskError  # noqa: E402
from tasks.dispatch_config import NoDispatch  # noqa: E402

INBOX = "C:/inbox/coord.json"
REPO = "o/demo"
SHA = "abcdef1234567890abcdef1234567890abcdef12"
OTHER = "1234567890abcdef1234567890abcdef12345678"
LINE = f"CI 11 dispatch/a@{SHA[:12]}: green"
OVER = f"{LINE}; #5 green, its rounds are over: hand-check it"
SAFE = f"{LINE}; #5 green, a safety pull request: hand-check it"


class FakeGitHub:
    def __init__(self, pull=None, fail=False):
        self.repo, self.fail = REPO, fail
        self.the_pull = {"number": 5, "state": "open", "draft": True, "head": SHA, "auto_merge": False, "labels": [],
                         **(pull or {})}

    def sha_runs(self, sha):
        return [{"name": "CI", "status": "completed", "conclusion": "success"}]

    def red_jobs(self, run_id):
        return []

    def branch_head(self, branch):
        return SHA

    def commit_pulls(self, sha):
        return [{"number": 5, "state": "open", "head": {"ref": "dispatch/a"}}]

    def pull(self, number):
        if self.fail:
            raise TaskError("gh api pulls/5 failed")
        return dict(self.the_pull)


def job(state="draft", **extra):
    return {"item": "a", "round": 0, "state": state, "pr": 5, "branch": "dispatch/a", "safety": False,
            "started": "2026-12-30T10:00:00+00:00", **extra}


TABLE = (
    ("a trunk run", "dev", {}, [], False, "kept", "green-trunk"),
    ("no pull request", "dispatch/none", {}, [], False, "kept", "green-no-pull"),
    ("a closed pull request", "dispatch/a", {"state": "closed"}, [job()], False, "kept", "green-closed"),
    ("a head no longer the newest", "dispatch/a", {"head": OTHER}, [job()], False, "kept", "green-not-newest"),
    ("an armed pull request", "dispatch/a", {"auto_merge": True, "draft": False}, [job("armed")], False, "kept", "green-armed"),
    ("a safety job's pull request, its job running", "dispatch/a", {"draft": False}, [job("running", safety=True)], False,
     "sent", SAFE),
    ("a pull request with the safety label", "dispatch/a", {"labels": ["safety"]}, [job()], False, "sent", SAFE),
    ("its job running", "dispatch/a", {}, [job("running")], False, "kept", "green-job"),
    ("its job waiting", "dispatch/a", {}, [job("waiting")], False, "kept", "green-job"),
    ("its job held", "dispatch/a", {}, [job("held")], False, "kept", "green-job"),
    ("notes waiting for its next fix round", "dispatch/a", {}, [job(late_notes=["x"])], False, "kept", "green-job"),
    ("a fix round the start gate keeps", "dispatch/a", {}, [job(fix_due="the gate is shut")], False, "kept", "green-job"),
    ("a pre-read's findings not yet sent", "dispatch/a", {}, [job(pre_read={"state": "findings", "head": SHA})], False,
     "kept", "green-job"),
    ("an older round's running state replaced", "dispatch/a", {}, [job("running"), job(round=1)], False, "sent", OVER),
    ("a ready pull request", "dispatch/a", {"draft": False}, [job("ready")], False, "kept", "green-not-draft"),
    ("a hand check recorded at the head", "dispatch/a", {}, [job()], True, "kept", "green-hand-checked"),
    ("a draft whose rounds are over", "dispatch/a", {}, [job(pre_read={"state": "findings", "posted": "x"})], False,
     "sent", OVER),
    ("a lane's draft in a project with no dispatch block", "dispatch/a", {}, None, False, "sent", OVER),
)


class Case(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.board = SimpleNamespace(projects_file=str(self.tmp / "projects.json"), dir=self.tmp / "records" / "board")
        self.state = self.tmp / "dispatch"
        self.sent = []
        self.level("low")

    def level(self, value):
        notify = {"inbox_file": INBOX, **({"level": value} if value else {})}
        Path(self.board.projects_file).write_text(json.dumps({"projects": {"demo": {"notify": notify}}}), encoding="utf-8")

    def records(self, recs):
        jobs = self.state / "jobs"
        for p in jobs.glob("*.json") if jobs.is_dir() else ():
            p.unlink()
        jobs.mkdir(parents=True, exist_ok=True)
        for r in recs:
            (jobs / f"{r['item']}-{r['round']}.json").write_text(json.dumps(r), encoding="utf-8")

    def cfg(self, dispatch=True):
        cfg = SimpleNamespace(project="demo", state_dir=self.state, safety_label="safety", github=REPO, report_to=None)
        return mock.patch.object(dispatch_config, "load", return_value=cfg) if dispatch else \
            mock.patch.object(dispatch_config, "load", side_effect=NoDispatch("no dispatch block"))

    def wire(self):
        box = mock.patch.object(pr_notify, "read_inbox", return_value=({"socket": "s", "token": "t"}, ""))
        send = mock.patch.object(pr_notify, "send", side_effect=lambda a, d: self.sent.extend(
            json.loads(x)["message"]["content"] for x in d.decode("utf-8").splitlines()[1:]))
        return box, send

    def announce(self, gh, branch="dispatch/a", conclusion="success", dispatch=True):
        run = (11, branch, SHA, conclusion, 1, "CI", (), "")
        box, send = self.wire()
        with box, send, self.cfg(dispatch), mock.patch.object(dispatch_event, "report_line", return_value=None), \
                mock.patch.object(ci_line, "_lane_of", return_value=None):
            return ci_line.announce(self.board, "demo", lambda: gh, run)

    def kept_log(self):
        where = pr_notify.kept_log(self.board, "demo")
        return where.read_text(encoding="utf-8") if where.is_file() else ""

    def check(self, checked):
        where = pr_hand_check._file(self.board.dir.parent, REPO, 5, SHA)
        if checked:
            where.parent.mkdir(parents=True, exist_ok=True)
            where.write_text(json.dumps({"head": SHA, "body": "checked by hand"}), encoding="utf-8")
        else:
            where.unlink(missing_ok=True)


class Table(Case):
    def test_each_state_is_sent_or_kept(self):
        for name, branch, pull, recs, checked, verdict, holds in TABLE:
            with self.subTest(name):
                for p in (pr_notify.noted_path(self.board, "demo"), pr_notify.kept_log(self.board, "demo")):
                    p.unlink(missing_ok=True)
                self.sent.clear()
                self.records(recs or [])
                self.check(checked)
                got = self.announce(FakeGitHub(pull), branch, dispatch=recs is not None)
                if verdict == "sent":
                    self.assertEqual((self.sent, self.kept_log()), ([holds], ""))
                    self.assertEqual(got, [f"noted: {holds}"])
                else:
                    self.assertEqual(self.sent, [])
                    self.assertEqual(len(got), 1)
                    self.assertTrue(got[0].startswith(pr_notify.KEPT) and holds in got[0], got)
                    self.assertIn(f"kept ({holds})", self.kept_log())
                self.assertEqual(self.announce(FakeGitHub(pull), branch, dispatch=recs is not None), [])

    def test_a_state_that_cannot_be_read_sends_the_line_as_before(self):
        for name, gh, recs in (("GitHub unread", FakeGitHub(fail=True), [job("running")]),
                               ("a job record unreadable", FakeGitHub(), [job("running")])):
            with self.subTest(name):
                pr_notify.noted_path(self.board, "demo").unlink(missing_ok=True)
                self.sent.clear()
                self.records(recs)
                if "unreadable" in name:
                    (self.state / "jobs" / "b-0.json").write_text("{not json", encoding="utf-8")
                self.assertEqual(self.announce(gh), [f"noted: {LINE}"])
                self.assertEqual(self.sent, [LINE])

    def test_a_red_line_and_the_all_level_do_not_change(self):
        self.records([job("running")])
        with mock.patch.object(ci_green, "facts", side_effect=AssertionError("read at red")), \
                mock.patch.object(ci_line, "rerun", return_value=False):
            got = self.announce(FakeGitHub(), conclusion="failure")
        self.assertEqual(got, [f"noted: CI 11 dispatch/a@{SHA[:12]}: no job ran (failure)"])
        self.level(None)
        with mock.patch.object(ci_green, "facts", side_effect=AssertionError("read at all")):
            self.assertEqual(self.announce(FakeGitHub(), "dev"), [f"noted: CI 11 dev@{SHA[:12]}: green"])


class Late(Case):
    def notifier(self):
        def notify(key, text):
            box, send = self.wire()
            with box, send:
                return pr_notify.note(self.board, "demo", key, text)
        return notify

    def after(self, gh, recs):
        self.records(recs)
        with self.cfg():
            return dispatch_run.green_after(SimpleNamespace(project="demo", github=REPO), job(), self.notifier(),
                                            self.board, lambda: gh)

    def test_a_line_kept_while_its_job_runs_is_sent_once_when_the_job_ends(self):
        self.records([job("running")])
        self.assertTrue(self.announce(FakeGitHub())[0].startswith(pr_notify.KEPT))
        self.assertEqual(self.sent, [])
        self.assertEqual(self.after(FakeGitHub(), [job("running", round=1)]), [])
        self.assertEqual(self.sent, [])
        self.assertEqual(self.after(FakeGitHub(), [job("draft", round=1)]), [f"noted: {OVER}"])
        self.assertEqual(self.after(FakeGitHub(), [job("draft", round=1)]), [])
        self.assertEqual(self.sent, [OVER])

    def test_a_job_ending_between_the_judge_read_and_the_pending_write_loses_no_line(self):
        """after_end ran on an empty file when the job ended after the judge read it: the judge reads again once its entry is
        written, drops the entry when no job works and sends the line, once; a table of what the second read finds."""
        for name, pull, then, sent, left, kept in (
                ("the job ended, rounds over", {}, job("draft"), [OVER], 0, None),
                ("the job ended, head moved", {"head": OTHER}, job("draft"), [], 0, "green-not-newest"),
                ("the job still runs", {}, job("running"), [], 1, "green-job")):
            with self.subTest(name):
                self.sent.clear()
                for p in (ci_green.pending_path(self.board, "demo"), pr_notify.noted_path(self.board, "demo"),
                          pr_notify.kept_log(self.board, "demo")):
                    p.unlink(missing_ok=True)
                got, reads = self.end_between_reads(pull, then)
                self.assertEqual(reads, 2)
                self.assertEqual(self.sent, sent)
                if kept is None:
                    self.assertEqual((got, self.kept_log()), ([f"noted: {OVER}"], ""))
                else:
                    self.assertEqual(len(got), 1)
                    self.assertTrue(got[0].startswith(pr_notify.KEPT) and kept in got[0], got)
                    self.assertIn(f"kept ({kept})", self.kept_log())
                self.assertEqual(len(ci_green._pending(self.board, "demo")), left)
                self.assertEqual(self.after(FakeGitHub(pull), [then]), [])
                self.assertEqual(self.sent, sent)

    def end_between_reads(self, pull, then):
        """Announce a green line whose job record turns to then right after the judge's first read; (the lines, the reads)."""
        self.records([job("running")])
        real, reads = ci_green.facts, []

        def facts(*args, **kwargs):
            reads.append(1)
            got = real(*args, **kwargs)
            if len(reads) == 1:
                self.records([then])
            return got

        with mock.patch.object(ci_green, "facts", side_effect=facts):
            gh = FakeGitHub()
            gh.the_pull["head"] = SHA
            if "head" in pull:
                real_pull = gh.pull
                gh.pull = lambda number: {**real_pull(number), "head": pull["head"]} if len(reads) > 1 else real_pull(number)
            return self.announce(gh), len(reads)

    def test_a_kept_line_whose_head_moved_by_the_job_end_is_dropped(self):
        self.records([job("running")])
        self.announce(FakeGitHub())
        self.assertEqual(self.after(FakeGitHub({"head": OTHER}), [job("draft")]), [])
        self.assertEqual(self.after(FakeGitHub(), [job("draft")]), [])
        self.assertEqual(self.sent, [])

    def test_a_job_end_whose_state_cannot_be_read_sends_the_line_as_before(self):
        self.records([job("running")])
        self.announce(FakeGitHub())
        self.assertEqual(self.after(FakeGitHub(fail=True), [job("draft")]), [f"noted: {LINE}"])
        self.assertEqual(self.sent, [LINE])

    def test_a_webhook_judge_while_the_job_end_runs_loses_no_line(self):
        """judge and after_end run in two processes: a judge between after_end's read and write of the pending file waits on
        its lock and, past the wait, says its line is unsent without marking it told; the reverse leaves the file as it was."""
        self.records([job("running")])
        self.announce(FakeGitHub())
        pending = ci_green.pending_path(self.board, "demo")
        before = pending.read_text(encoding="utf-8")
        gh, said = FakeGitHub(), []
        real = gh.pull

        def pull(number):
            if not said:
                with mock.patch.object(ci_green, "facts", return_value={"pull": real(number), "working": "its job a runs"}):
                    said.append(ci_green.judge(self.board, "demo", lambda: gh, (12, "dispatch/a", SHA), "CI 12", LINE))
            return real(number)

        gh.pull = pull
        with mock.patch.object(ci_green.notice_hold, "LOCK_WAIT_S", 0.0):
            self.assertEqual(self.after(gh, [job("draft", round=1)]), [f"noted: {OVER}"])
            self.assertEqual(said[0][0], None)
            self.assertTrue(pr_notify.unsent(said[0][1]), said)
            self.assertFalse(pr_notify.told(self.board, "demo", "CI 12"))
            pending.write_text(before, encoding="utf-8")
            with ci_green.notice_hold.locked(ci_green.pending_lock(self.board, "demo")):
                got = self.after(FakeGitHub(), [job("draft", round=1)])
        self.assertTrue(got[0].startswith("notify: the green lines kept for #5 are unsent"), got)
        self.assertEqual(pending.read_text(encoding="utf-8"), before)


if __name__ == "__main__":
    unittest.main()
