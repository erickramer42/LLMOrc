"""agent_tools turn_locks: a turn that needs the build slot, its memory floor and the test lock takes them together and never holds one while it waits on another."""

import clean_env  # noqa: F401  # isort: skip
import shutil
import sys
import threading
import time
import unittest
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from agent_tools import build_lock, test_lock, turn  # noqa: E402
from tests.test_agent_build_lock import BuildCase  # noqa: E402
from tests.test_agent_turn import DEAD, LIVE, Child  # noqa: E402

OTHER = LIVE + 1


def alive(pid: int) -> bool:
    return pid != DEAD


class TogetherCase(BuildCase):
    def other_tests(self) -> test_lock.Queue:
        me = test_lock.Who(OTHER, OTHER, "/w/b", 3600.0)
        return test_lock.Queue(self.root, "verify", me, is_alive=alive, sleep=self.fail_sleep, table=lambda: None,
                               start_of=lambda pid: None)

    def other_takes_the_test_lock(self) -> bool:
        other = self.other_tests()
        other.take_lock(False, "", self.said.append)
        taken = other.held is not None
        other.release()
        return taken

    def whole(self, slot, sleep):
        seen = []

        def popen(argv, cwd, env):
            seen.append(((self.root / "verify.lock").is_dir(), (self.root / "build.lock").is_dir()))
            return Child(0, [], self.root / "verify.lock")

        done = turn.turn(self.queue(sleep=sleep), turn.Plan("verify", {"test": ["t"]}), "whole", [], ".", "f", {},
                         popen, self.said.append, build=slot)
        return done.rc, seen


class WaitHoldsNothingTests(TogetherCase):
    def test_a_turn_queued_on_the_build_slot_holds_no_test_lock_and_lets_the_test_line_by(self):
        held = self.lock(winpid=OTHER)
        polls = []

        def sleep(_):
            self.assertFalse((self.root / "verify.lock").exists(), "a turn waiting for the slot holds the test lock")
            polls.append(self.other_takes_the_test_lock())
            if len(polls) == 2:
                shutil.rmtree(held)

        rc, seen = self.whole(self.build(sleep=sleep), sleep)
        self.assertEqual((rc, polls, seen), (0, [True, True], [(True, True)]))
        self.assertRegex(self.said[0], r"^turn: waiting for the build slot and the test lock together \(")

    def test_a_turn_queued_on_the_memory_floor_holds_no_test_lock_and_lets_the_test_line_by(self):
        frees, polls = [1.0, 1.0, 9.0], []

        def sleep(_):
            self.assertEqual(((self.root / "verify.lock").exists(), (self.root / "build.lock").is_dir()), (False, True))
            polls.append(self.other_takes_the_test_lock())

        slot = self.build(sleep=sleep, floor=6.0, free_gb=lambda: frees.pop(0), biggest=lambda: "x")
        rc, seen = self.whole(slot, sleep)
        self.assertEqual((rc, polls, seen), (0, [True, True], [(True, True)]))

    def test_a_turn_queued_on_the_test_lock_holds_no_build_slot_and_lets_the_build_line_by(self):
        held = self.holder("verify.lock", winpid=OTHER)
        polls = []

        def sleep(_):
            self.assertFalse((self.root / "build.lock").exists(), "a turn waiting for the test lock holds the slot")
            other = self.build(tree="/w/b")
            other.take(False, "b", self.said.append)
            polls.append((self.root / "build.lock" / "tree").read_text(encoding="utf-8"))
            other.drop()
            if len(polls) == 2:
                shutil.rmtree(held)

        rc, seen = self.whole(self.build(sleep=sleep), sleep)
        self.assertEqual((rc, polls, seen), (0, ["/w/b\n", "/w/b\n"], [(True, True)]))

    def test_a_test_lock_taken_during_the_memory_wait_gives_the_build_place_back(self):
        frees, polls = [1.0], []
        other = self.other_tests()

        def sleep(_):
            polls.append(((self.root / "verify.lock").exists(), (self.root / "build.lock").exists()))
            if len(polls) == 1:
                other.take_lock(False, "", self.said.append)
            else:
                other.drop_lock()

        slot = self.build(sleep=sleep, floor=6.0, free_gb=lambda: frees.pop(0) if frees else 9.0, biggest=lambda: "x")
        rc, seen = self.whole(slot, sleep)
        self.assertEqual((rc, polls, seen), (0, [(False, True), (True, False)], [(True, True)]))
        self.assertEqual(list((self.root / "build.queue").iterdir()), [])

    def test_a_slot_the_caller_holds_is_given_back_while_the_test_lock_is_busy(self):
        held = self.holder("verify.lock", winpid=OTHER)
        polls = []

        def sleep(_):
            polls.append((self.root / "build.lock").exists())
            shutil.rmtree(held, ignore_errors=True)

        slot = self.build(sleep=sleep)
        slot.take(False, "b", self.said.append)
        rc, seen = self.whole(slot, sleep)
        self.assertEqual((rc, polls, seen), (0, [False], [(True, True)]))


class NoDeadlockTests(TogetherCase):
    def test_two_turns_needing_both_never_deadlock_and_never_run_side_by_side(self):
        runs, active, most = {}, [0], [0]
        guard = threading.Lock()

        def run(name: str, pid: int) -> None:
            me = test_lock.Who(pid, pid, f"/w/{name}", 3600.0)
            tests = test_lock.Queue(self.root, "verify", me, is_alive=alive, sleep=lambda _: time.sleep(0.002),
                                    table=lambda: None, start_of=lambda p: None)
            slot = build_lock.BuildLock.of(tests, 0.0, {})

            def popen(argv, cwd, env):
                with guard:
                    active[0] += 1
                    most[0] = max(most[0], active[0])
                time.sleep(0.005)
                with guard:
                    active[0] -= 1
                return Child(0, [], self.root / "verify.lock")

            for _ in range(5):
                done = turn.turn(tests, turn.Plan("verify", {"test": ["t"]}), "whole", [], ".", "f", {}, popen,
                                 lambda _: None, build=slot)
                runs.setdefault(name, []).append(done.rc)

        threads = [threading.Thread(target=run, args=(n, p), daemon=True) for n, p in (("a", LIVE), ("b", OTHER))]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join(timeout=60)
        self.assertFalse(any(t.is_alive() for t in threads), "two turns needing both locks deadlocked")
        self.assertEqual((runs, most[0]), ({"a": [0] * 5, "b": [0] * 5}, 1))

    def test_crossed_lines_cannot_deadlock(self):
        """First in the build line and second in the test line, behind a run first in the test line and second in the
        build line: whichever is ready first takes both, and the other then follows."""
        first = self.build(tree="/w/a")
        second_me = test_lock.Who(OTHER, OTHER, "/w/b", 3600.0)
        second_tests = test_lock.Queue(self.root, "verify", second_me, is_alive=alive, table=lambda: None,
                                       start_of=lambda p: None)
        second = build_lock.BuildLock.of(second_tests, 0.0, {})
        first.q.enter(False)
        second_tests.enter(False)
        second.q.enter(False)
        a_tests = self.queue()
        a_tests.enter(False)
        self.assertEqual((first.q.ready(False), a_tests.ready(False)), (True, False))
        self.assertEqual((second.q.ready(False), second_tests.ready(False)), (False, True))
        first.q.let_pass(True)
        second_tests.let_pass(True)
        self.assertEqual((first.q.ready(False), a_tests.ready(False)), (True, True))
        self.assertEqual((second.q.ready(False), second_tests.ready(False)), (True, True))
        for q in (first.q, a_tests, second.q, second_tests):
            q.release()


class LineTests(TogetherCase):
    def test_a_ticket_that_lets_the_line_pass_keeps_its_place_and_a_dead_ones_mark_goes(self):
        mine, theirs = self.queue(), self.other_tests()
        mine.enter(False)
        theirs.enter(False)
        self.assertEqual((mine.first_ticket(), theirs.first_ticket()), (mine.ticket, mine.ticket))
        mine.let_pass(True)
        self.assertEqual((mine.first_ticket(), theirs.first_ticket()), (mine.ticket, theirs.ticket))
        mine.let_pass(False)
        self.assertEqual(theirs.first_ticket(), mine.ticket)
        dead = mine.queue / f"1-w{DEAD}-{DEAD}"
        dead.write_text("/w/x\n", encoding="utf-8")
        (mine.yields / dead.name).write_text("", encoding="utf-8")
        self.assertEqual(theirs.first_ticket(), mine.ticket)
        self.assertFalse((mine.yields / dead.name).exists())
        mine.let_pass(True)
        mine.release()
        self.assertEqual(list(mine.yields.iterdir()), [])

    def test_a_place_given_back_puts_the_ticket_back_where_it_stood(self):
        mine, theirs = self.queue(), self.other_tests()
        mine.enter(False)
        name = mine.ticket.name
        theirs.enter(False)
        self.assertTrue(mine.attempt(False))
        mine.give_back()
        self.assertEqual((mine.held, mine.ticket.name, theirs.first_ticket()), (None, name, mine.ticket))
        self.assertFalse((self.root / "verify.lock").exists())
        mine.release()
        theirs.release()


if __name__ == "__main__":
    unittest.main()
