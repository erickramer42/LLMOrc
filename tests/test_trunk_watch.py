"""The trunk watch over real temporary bare repositories: each row of the table, and each row with its own check removed."""

import clean_env  # noqa: F401  # isort: skip
import contextlib
import os
import tempfile
import threading
import time
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

from tasks import change_record as cr
from tasks import dispatch_scheduled, job_guard, stop_writes
from tasks import trunk_watch as tw
from test_change_land import Repo


def landed(repo: Repo) -> None:
    repo.land()


def moved(repo: Repo) -> None:
    repo.move_trunk(repo.other)


def accepted(repo: Repo) -> None:
    moved(repo)
    tw.accept(repo.records, "plain", repo.other, "landed by hand")


def remote_gone(repo: Repo) -> None:
    gone = str(Path(repo.records).parent / "missing.git")
    repo.hooks["argv:ls-remote"] = lambda argv: [gone if a == "origin" else a for a in argv]


def record_broken(repo: Repo) -> None:
    landed(repo)
    cr.path(repo.records, "plain", 2).write_text("{not json", encoding="utf-8")


def landing_meanwhile(repo: Repo) -> None:
    """A change-land holding the land queue's lock, the trunk already moved and its record not yet written, while the pass starts."""
    pushed = threading.Event()
    repo.hooks["after:push"] = lambda: (pushed.set(), time.sleep(1.5))
    repo.thread = threading.Thread(target=repo.land)
    repo.thread.start()
    if not pushed.wait(60):
        raise AssertionError("the landing never pushed")


def skipping_unreadable(records: Path, project: str) -> set:
    got = set()
    for n in cr.numbers(records, project):
        with contextlib.suppress(cr.RecordError):
            rec = cr.read(records, project, n)
            if rec["state"] == cr.LANDED:
                got.add(rec["landed"]["commit"])
    return got


ROW_FIELDS = ("name", "arrange", "passes", "(check in trunk_watch, its stand-in)",
              "want: (verdict kind, switch on, lines told, words in the last verdict)")
ROWS = [
    ("a recorded tip", landed, 1, ("landed_commits", lambda r, p: set()), (tw.RECORDED, False, 0, "a recorded tip")),
    ("an unknown tip", moved, 1, ("stop", lambda *a: None), (tw.UNKNOWN, True, 1, "which no landing recorded")),
    ("the same unknown tip twice", moved, 2, ("read_state", lambda r, p: {"accepted": [], "told": ""}),
     (tw.UNKNOWN, True, 1, "which no landing recorded")),
    ("an accepted tip", accepted, 1, ("known_tips", lambda r, p: tw.landed_commits(r, p)),
     (tw.RECORDED, False, 0, "a recorded tip")),
    ("an unreadable remote", remote_gone, 1, ("read_tip", cr.remote_head),
     (tw.UNREADABLE, False, 1, "cannot read origin's dev as one commit")),
    ("an unreadable record", record_broken, 1, ("landed_commits", skipping_unreadable),
     (tw.UNREADABLE, False, 1, "2.json is unreadable")),
    ("a landing in progress", landing_meanwhile, 1, (cr, "locked", lambda r, p: contextlib.nullcontext()),
     (tw.RECORDED, False, 0, "a recorded tip")),
]


def attempt(tmp: str, row: tuple, removed: bool):
    """(kind, switch on, lines told, the last verdict's text, the told lines, the trunk moved to) of the row's passes."""
    _, arrange, passes, check, _ = row
    owner, name, stand_in = check if len(check) == 3 else (tw, *check)
    repo, told = Repo(tmp), []
    with mock.patch.object(owner, name, stand_in) if removed else contextlib.nullcontext():
        arrange(repo)
        for _ in range(passes):
            got = tw.watch(repo.records, "plain", repo.clone, "dev", lambda k, t: told.append((k, t)) or "", repo.run,
                           repo.stop)
        if getattr(repo, "thread", None):
            repo.thread.join(60)
    return got.kind, stop_writes.project_set("plain", repo.stop), len(told), got.text, [t for _, t in told], repo.other


class WatchTable(unittest.TestCase):
    def test_each_row_and_each_row_fails_with_its_check_removed(self):
        for row in ROWS:
            kind, on, count, words = row[4]
            with self.subTest(row[0]), tempfile.TemporaryDirectory() as tmp:
                got = attempt(tmp, row, removed=False)
                self.assertEqual(got[:3], (kind, on, count), got[3])
                self.assertIn(words, got[3])
                if kind == tw.UNKNOWN:
                    self.assertIn(got[5], got[4][0])
            with self.subTest(row[0], removed=row[3][-2]), tempfile.TemporaryDirectory() as tmp:
                got = attempt(tmp, row, removed=True)
                self.assertNotEqual(got[:3], (kind, on, count), got[3])

    def test_an_unknown_tip_names_the_tip_in_the_switch_and_keeps_an_owners_switch_text(self):
        with tempfile.TemporaryDirectory() as tmp:
            repo = Repo(tmp)
            moved(repo)
            tw.watch(repo.records, "plain", repo.clone, "dev", lambda k, t: "", repo.run, repo.stop)
            self.assertIn(repo.other, stop_writes.reason("plain", records=repo.stop))
        with tempfile.TemporaryDirectory() as tmp:
            repo = Repo(tmp)
            moved(repo)
            stop_writes.set_switch(True, "plain", "owner", repo.stop)
            tw.watch(repo.records, "plain", repo.clone, "dev", lambda k, t: "", repo.run, repo.stop)
            self.assertEqual(stop_writes.reason("plain", records=repo.stop), "STOP_WRITES.plain is set: owner")

    def test_a_tell_that_did_not_go_through_is_told_again(self):
        with tempfile.TemporaryDirectory() as tmp:
            repo, told = Repo(tmp), []
            moved(repo)
            for said in ("notify: no inbox", ""):
                tw.watch(repo.records, "plain", repo.clone, "dev", lambda k, t, s=said: told.append(k) or s, repo.run,
                         repo.stop)
            self.assertEqual(len(told), 2)


class Accept(unittest.TestCase):
    def test_a_job_is_refused_and_nothing_is_written(self):
        with tempfile.TemporaryDirectory() as tmp, mock.patch.dict(os.environ, {job_guard.ENV: "x"}):
            with self.assertRaises(job_guard.JobRefused):
                tw.accept(Path(tmp), "plain", "a" * 40)
            self.assertFalse(tw.state_path(Path(tmp), "plain").exists())

    def test_the_command_refuses_a_github_project_and_accepts_a_full_tip_of_a_git_one(self):
        with tempfile.TemporaryDirectory() as tmp:
            board = SimpleNamespace(dir=Path(tmp) / "tasks", projects_file=None)
            for kind, tip, code in (("github", "a" * 40, 1), ("git", "a" * 12, 1), ("git", "a" * 40, 0)):
                proj = SimpleNamespace(name="plain", host=SimpleNamespace(kind=kind))
                with self.subTest(kind=kind, tip=tip), mock.patch.object(tw, "load_project", return_value=proj), \
                        mock.patch("builtins.print"):
                    self.assertEqual(tw.command(board, SimpleNamespace(project="plain", tip=tip, note="")), code)
            self.assertEqual([a["tip"] for a in tw.read_state(Path(tmp), "plain")["accepted"]], ["a" * 40])


class ScheduledPass(unittest.TestCase):
    def test_a_github_project_is_never_read_and_a_git_one_is(self):
        for kind, calls in (("github", 0), ("git", 1)):
            cfg = SimpleNamespace(host_kind=kind, records=Path("r"), project="p", repo=Path("."), trunk="dev")
            with self.subTest(kind), mock.patch.object(tw, "watch", return_value=tw.Verdict(tw.UNKNOWN, "x", "moved")) as w:
                said = []
                dispatch_scheduled._trunk_watch(cfg, said.append, lambda k, t: "", lambda *a, **k: None)
                self.assertEqual((w.call_count, said), (calls, ["moved"] * calls))


if __name__ == "__main__":
    unittest.main()
