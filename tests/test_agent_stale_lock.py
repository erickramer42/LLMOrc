"""agent_tools stale_lock and its two users: a crashed holder's lock broken once, with no window where two holders both hold it."""

import clean_env  # noqa: F401  # isort: skip
import os
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from agent_tools import board_edit, roadmap, stale_lock  # noqa: E402
from tasks import pool_live  # noqa: E402


def make_stale(lock: Path) -> None:
    lock.write_text("", encoding="utf-8")
    old = time.time() - 3600
    os.utime(lock, (old, old))


class BreakTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.lock = Path(tmp.name) / "x.lock"

    def test_a_fresh_or_missing_lock_is_kept_and_a_stale_one_is_broken_once(self):
        self.assertFalse(stale_lock.break_stale(self.lock, 60))
        self.lock.write_text("", encoding="utf-8")
        self.assertFalse(stale_lock.break_stale(self.lock, 60))
        self.assertTrue(self.lock.exists())
        make_stale(self.lock)
        self.assertTrue(stale_lock.break_stale(self.lock, 60))
        self.assertFalse(self.lock.exists())
        self.assertFalse(stale_lock.break_stale(self.lock, 60))

    def test_a_break_waits_while_another_break_of_the_same_lock_holds_the_os_lock(self):
        make_stale(self.lock)
        with open(stale_lock.breaker(self.lock), "a+b") as rival:
            pool_live.flock(rival, True)
            try:
                self.assertFalse(stale_lock.break_stale(self.lock, 60))
                self.assertTrue(self.lock.exists())
            finally:
                pool_live.flock(rival, False)
        self.assertTrue(stale_lock.break_stale(self.lock, 60))

    def test_a_second_break_that_looked_before_the_first_took_the_lock_keeps_the_winners_lock(self):
        make_stale(self.lock)
        real, once = stale_lock._age, []

        def first_look_then_a_rival_breaks_and_takes_it(lock):
            age = real(lock)
            if not once:
                once.append(1)
                self.assertTrue(stale_lock.break_stale(lock, 60))
                os.close(os.open(lock, os.O_CREAT | os.O_EXCL | os.O_WRONLY))
            return age

        with mock.patch.object(stale_lock, "_age", first_look_then_a_rival_breaks_and_takes_it):
            self.assertFalse(stale_lock.break_stale(self.lock, 60))
        self.assertTrue(self.lock.exists())
        self.assertLess(time.time() - self.lock.stat().st_mtime, 60)


class UserTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.file = Path(tmp.name) / "b.md"
        self.file.write_text("x\n", encoding="utf-8")
        self.lock = self.file.with_name(self.file.name + ".lock")

    def test_the_board_lock_keeps_a_rivals_lock_taken_after_its_stale_look(self):
        make_stale(self.lock)
        real, once = stale_lock._age, []

        def rival_takes_it(lock):
            age = real(lock)
            if not once:
                once.append(1)
                lock.unlink()
                os.close(os.open(lock, os.O_CREAT | os.O_EXCL | os.O_WRONLY))
            return age

        entered = []
        with mock.patch.object(stale_lock, "_age", rival_takes_it), self.assertRaises(BlockingIOError):
            with board_edit.locked(self.file, wait=0.2):
                entered.append(1)
        self.assertEqual(entered, [])
        self.assertTrue(self.lock.exists())

    def test_a_windows_delete_pending_create_on_the_board_lock_refuses_with_retry(self):
        with mock.patch.object(board_edit.os, "open", side_effect=PermissionError(13, "delete pending")), \
                mock.patch.object(board_edit.locked.__wrapped__, "__defaults__", (0.1, board_edit.LOCK_STALE_S)):
            got = board_edit.apply(self.file, None, lambda t: t)
        self.assertEqual(got.status, 1)
        self.assertIn("retry", got.lines[0])

    def test_the_roadmap_lock_breaks_a_stale_lock_through_the_shared_break(self):
        make_stale(self.lock)
        with mock.patch.object(stale_lock, "break_stale", wraps=stale_lock.break_stale) as broke:
            with roadmap.locked(self.file):
                self.assertTrue(self.lock.exists())
        self.assertEqual(broke.call_args.args, (self.lock, roadmap.LOCK_STALE_S))
        self.assertFalse(self.lock.exists())


if __name__ == "__main__":
    unittest.main()
