"""agent_tools turn_locks: a turn that needs the build slot, its memory floor and the test lock takes them together and never holds one while it waits on another."""

import clean_env  # noqa: F401  # isort: skip
import os
import shutil
import sys
import threading
import time
import unittest
from pathlib import Path
from unittest import mock

REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from agent_tools import build_lock, build_slots, test_lock, turn, turn_locks  # noqa: E402
from tests.test_agent_build_lock import BuildCase  # noqa: E402
from tests.test_agent_turn import DEAD, LIVE, Child  # noqa: E402

OTHER = LIVE + 1
BOUND = getattr(turn_locks, "BOUND_POLLS", 12)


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

    def whole(self, slot, sleep, env=None):
        seen = []

        def popen(argv, cwd, env):
            seen.append(((self.root / "verify.lock").is_dir(), (self.root / "build.lock").is_dir()))
            return Child(0, [], self.root / "verify.lock")

        done = turn.turn(self.queue(sleep=sleep), turn.Plan("verify", {"test": ["t"]}), "whole", [], ".", "f",
                         env or {}, popen, self.said.append, build=slot)
        return done.rc, seen

    @staticmethod
    def urgent():
        """A priority run, and a plain one past its bound (a bound of no polls): (name, env, BOUND_POLLS)."""
        return (("priority", {"AGENT_TOOLS_TURN_PRIORITY": "1"}, BOUND), ("past the bound", {}, 0))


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


class UrgentWaitTests(TogetherCase):
    def test_an_urgent_run_holding_a_place_keeps_its_test_ticket_through_its_memory_wait(self):
        """A tests-only run that comes meanwhile waits behind it, at most for the memory wait, so the run is never
        passed for ever."""
        for name, env, bound in self.urgent():
            with self.subTest(name), mock.patch.object(turn_locks, "BOUND_POLLS", bound):
                self.assertEqual(self.memory_wait(env), (0, [False, False], [(True, True)]))

    def memory_wait(self, env):
        frees, polls = [1.0, 1.0, 9.0], []

        def sleep(_):
            self.assertTrue((self.root / "build.lock").is_dir())
            other = self.other_tests()
            other.enter(False)
            polls.append(other.attempt(False))
            other.release()

        slot = self.build(sleep=sleep, floor=6.0, free_gb=lambda: frees.pop(0), biggest=lambda: "x")
        rc, seen = self.whole(slot, sleep, env)
        return rc, polls, seen

    def test_a_second_urgent_run_lets_by_the_tests_only_run_the_first_held_back_through_its_memory_wait(self):
        """Two priority runs on a floor: the first keeps its test ticket at the head through a memory wait it is
        refused at, holding a tests-only run back; the second, in its own memory wait, lets that run by and then keeps
        the head, so a tests-only run waits behind one memory wait at most."""
        now, polls, tester = [1000.0], [], self.other_tests()

        def sleep(seconds):
            now[0] += seconds
            if tester.ticket is None:
                tester.enter(False)
            polls.append(tester.attempt(False))
            tester.drop_lock()

        def run(pid: int, frees: list) -> tuple:
            me = test_lock.Who(pid, pid, f"/w/{pid}", 3600.0)
            tests = test_lock.Queue(self.root, "verify", me, is_alive=alive, sleep=sleep, clock=lambda: now[0],
                                    table=lambda: None, start_of=lambda p: None)
            slot = build_lock.BuildLock.of(tests, 6.0, {}, free_gb=lambda: frees.pop(0) if len(frees) > 1 else frees[0],
                                           biggest=lambda: "x")
            slot.max_wait_s = 2 * test_lock.POLL_S
            tests.enter(True)
            slot.q.enter(True)
            return slot, tests

        first, second = run(LIVE, [1.0]), run(OTHER + 2, [1.0, 1.0, 9.0])
        with self.assertRaises(build_lock.LowMemory):
            turn_locks.take_both(*first, True, "", "c", self.said.append)
        turn_locks.take_both(*second, True, "", "c", self.said.append)
        self.assertEqual((polls, second[1].held is not None, second[0].q.held is not None),
                         ([False, False, True, False], True, True))
        second[1].release()
        second[0].drop()
        tester.release()

    def test_an_urgent_run_waiting_out_a_test_holder_keeps_both_tickets_at_the_head(self):
        """Two places free, two builds and a tests-only run behind it: none takes a place or the test lock before the
        run, which takes both once the holder ends."""
        for name, env, bound in self.urgent():
            with self.subTest(name), mock.patch.object(turn_locks, "BOUND_POLLS", bound):
                self.assertEqual(self.waits_out_a_test_holder(env), (0, [(False, False, False)] * 2, [(True, True)]))

    def waits_out_a_test_holder(self, env):
        two = build_slots.Rule(build_slots.DEFAULT, 2)
        held = self.holder("verify.lock", winpid=OTHER)
        self.addCleanup(shutil.rmtree, held, True)
        behind = [self.build(tree=f"/w/b{i}", rule=two).q for i in (1, 2)] + [self.other_tests()]
        polls = []

        def sleep(_):
            got = []
            for q in behind:
                if q.ticket is None:
                    q.enter(False)
                got.append(q.attempt(False))
                q.drop_lock()
            polls.append(tuple(got))
            if len(polls) == 2:
                shutil.rmtree(held)

        rc, seen = self.whole(self.build(sleep=sleep, rule=two), sleep, env)
        for q in behind:
            q.release()
        return rc, polls, seen

    def test_an_urgent_run_lets_by_a_build_the_test_holder_waits_on(self):
        """The test holder's command waits on a build of its own tree that does not lend the lock (under a shell
        script's lock, or an older version's): a run waiting out that holder with the one place free lets it by."""
        for name, env, bound in self.urgent():
            with self.subTest(name), mock.patch.object(turn_locks, "BOUND_POLLS", bound):
                self.assertEqual(self.holder_builds(env), (0, [False, True], [(True, True)]))

    def holder_builds(self, env):
        held = self.holder("verify.lock", winpid=OTHER)
        self.addCleanup(shutil.rmtree, held, True)
        nested = self.build(tree="/w/other").q
        polls = []

        def sleep(_):
            if len(polls) > 5:
                raise AssertionError("the run and the test holder's build waited on each other")
            if nested.ticket is None:
                nested.enter(False)
            polls.append(nested.attempt(False))
            if polls[-1]:
                nested.drop_lock()
                shutil.rmtree(held)

        rc, seen = self.whole(self.build(sleep=sleep), sleep, env)
        nested.release()
        return rc, polls, seen


class SettleTests(TogetherCase):
    """A whole run beside steady tests-only traffic, in a slot of two places with a memory floor, where a build in the
    other place starts just before each time the run takes a place, so each claim waits out the settle wait."""

    def passes(self, env) -> list:
        """The polls at which a tests-only run took the test lock while the run held a build place."""
        now = [time.time()]
        two = build_slots.Rule(build_slots.DEFAULT, 2)

        def line(pid: int, tree: str, sleep=None) -> test_lock.Queue:
            return test_lock.Queue(self.root, "verify", test_lock.Who(pid, pid, tree, 3600.0), is_alive=alive,
                                   sleep=sleep, clock=lambda: now[0], table=lambda: None, start_of=lambda p: None)

        builder = build_lock.BuildLock.of(line(OTHER + 1, "/w/u"), 0.0, {}, two).q
        builder.enter(False)
        self.assertTrue(builder.attempt(False))
        started = builder.held / build_lock.STARTED
        started.write_text("\n", encoding="utf-8")
        tester, polls, passed = line(OTHER, "/w/t"), [], []

        def sleep(seconds):
            polls.append(1)
            if len(polls) > 40:
                raise AssertionError("tests-only runs passed the whole run in its settle wait for ever")
            now[0] += seconds
            if slot.q.held is None:
                os.utime(started, (now[0], now[0]))
                tester.drop_lock()
            if tester.held is None:
                if tester.ticket is None:
                    tester.enter(False)
                if tester.attempt(False):
                    passed.append(len(polls))

        tests = line(LIVE, "/w/a", sleep)
        slot = build_lock.BuildLock.of(tests, 6.0, {}, two, free_gb=lambda: 9.0, biggest=lambda: "x")
        slot.settle_s = 2 * test_lock.POLL_S
        os.utime(started, (now[0], now[0]))
        seen = []

        def popen(argv, cwd, env):
            seen.append(((self.root / "verify.lock").is_dir(), (self.root / "build.2.lock").is_dir()))
            return Child(0, [], self.root / "verify.lock")

        done = turn.turn(tests, turn.Plan("verify", {"test": ["t"]}), "whole", [], ".", "f", env, popen,
                         self.said.append, build=slot)
        self.assertEqual((done.rc, seen), (0, [(True, True)]))
        for q in (builder, tester):
            q.release()
        return passed

    def test_a_plain_run_inside_the_bound_lets_tests_by_its_settle_wait_only_until_it_gave_places_back_twice(self):
        with mock.patch.object(turn_locks, "BOUND_POLLS", 1000):
            self.assertEqual(len(self.passes({})), getattr(turn_locks, "GIVE_BACKS", 2))

    def test_an_urgent_run_holding_a_place_keeps_its_test_ticket_through_the_settle_wait(self):
        for name, env, bound in self.urgent():
            with self.subTest(name), mock.patch.object(turn_locks, "BOUND_POLLS", bound):
                self.assertEqual(self.passes(env), [])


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


class BaseQueue(test_lock.Queue):
    """A line as the version before ADR-0170 reads it: the first live ticket file in line, whatever else is there."""

    def first_ticket(self):
        now = self.clock()
        for name in sorted(p.name for p in self.queue.iterdir() if p.is_file()):
            path = self.queue / name
            if path == self.ticket or test_lock.ticket_alive(path, self.me, now, self.is_alive, self.windows,
                                                             self.table):
                return path
            path.unlink(missing_ok=True)
        return None


class BoundTests(TogetherCase):
    def setUp(self):
        super().setUp()
        self.now = [1000.0]

    def line(self, pid: int, name: str = "verify", cls=test_lock.Queue) -> test_lock.Queue:
        me = test_lock.Who(pid, pid, f"/w/{pid}", 3600.0)
        return cls(self.root, name, me, is_alive=alive, table=lambda: None, start_of=lambda p: None)

    def run_whole(self, sleep, env=None):
        """A whole run on a clock that moves one poll each sleep; the polls it took before its command ran."""
        me = test_lock.Who(LIVE, LIVE, "/w/a", 3600.0)
        tests = test_lock.Queue(self.root, "verify", me, is_alive=alive, sleep=sleep, clock=lambda: self.now[0],
                                table=lambda: None, start_of=lambda p: None)
        slot = build_lock.BuildLock.of(tests, 0.0, {})
        seen = []

        def popen(argv, cwd, env):
            seen.append(((self.root / "verify.lock").is_dir(), (self.root / "build.lock").is_dir()))
            return Child(0, [], self.root / "verify.lock")

        done = turn.turn(tests, turn.Plan("verify", {"test": ["t"]}), "whole", [], ".", "f", env or {}, popen,
                         self.said.append, build=slot)
        return done.rc, seen

    @staticmethod
    def again(q: test_lock.Queue) -> None:
        """A looping run's next try: back in line when it holds nothing and has no ticket, then one attempt."""
        if q.held is None:
            if q.ticket is None:
                q.enter(False)
            q.attempt(False)

    def test_a_whole_run_under_steady_traffic_in_both_lines_gets_both_within_the_bound(self):
        tester, builder = self.line(OTHER), self.line(OTHER + 1, "build")
        for q in (tester, builder):
            q.enter(False)
            self.assertTrue(q.attempt(False))
        polls = []

        def sleep(_):
            polls.append(1)
            if len(polls) > 3 * BOUND:
                raise AssertionError("a whole run under steady traffic never got both locks")
            self.now[0] += test_lock.POLL_S
            handing = builder if len(polls) % 2 else tester
            handing.drop_lock()
            self.again(handing)
            self.again(tester)
            self.again(builder)

        rc, seen = self.run_whole(sleep)
        self.assertEqual((rc, seen), (0, [(True, True)]))
        self.assertLessEqual(len(polls), BOUND + 4)
        self.assertEqual((tester.held, builder.held), (None, None))
        tester.release()
        builder.release()

    def test_a_priority_whole_run_goes_before_the_plain_runs_waiting_in_both_lines(self):
        build_holder, test_holder = self.line(OTHER, "build"), self.line(OTHER + 1)
        build_waiter, test_waiter = self.line(OTHER + 2, "build"), self.line(OTHER + 3)
        for q in (build_holder, test_holder, build_waiter, test_waiter):
            q.enter(False)
        for q in (build_holder, test_holder):
            self.assertTrue(q.attempt(False))
        polls = []

        def sleep(_):
            polls.append(1)
            self.assertLess(len(polls), 10, "the priority run never got both locks")
            (build_holder if len(polls) == 1 else test_holder).drop_lock()
            self.again(build_waiter)
            self.again(test_waiter)

        rc, seen = self.run_whole(sleep, {"AGENT_TOOLS_TURN_PRIORITY": "1"})
        self.assertEqual((rc, seen, build_waiter.held, test_waiter.held), (0, [(True, True)], None, None))
        for q in (build_waiter, test_waiter):
            q.release()

    def test_a_run_of_the_old_order_holding_the_slot_gets_the_test_lock_past_the_bound_too(self):
        """An older version's whole run holds the slot and waits for the test lock behind this run's ticket, reading
        every ticket file in line: this run's test ticket is out of the line while it waits for that slot."""
        slot_holder = self.line(OTHER, "build")
        slot_holder.enter(False)
        self.assertTrue(slot_holder.attempt(False))
        old_tests, test_holder = self.line(OTHER, cls=BaseQueue), self.line(OTHER + 1)
        test_holder.enter(False)
        self.assertTrue(test_holder.attempt(False))
        polls, order = [], []

        def sleep(_):
            polls.append(1)
            if len(polls) > 3 * BOUND:
                raise AssertionError("the old run holding the slot and this run waited on each other")
            self.now[0] += test_lock.POLL_S
            if len(polls) == 1:
                old_tests.enter(False)
            if len(polls) == BOUND + 2:
                test_holder.drop_lock()
            if old_tests.ticket is not None and old_tests.attempt(False):
                order.append("old")
                old_tests.drop_lock()
                slot_holder.drop_lock()

        rc, seen = self.run_whole(sleep)
        self.assertEqual((rc, seen, order), (0, [(True, True)], ["old"]))


class NestedTests(TogetherCase):
    def parent_and_child(self, sleep, **readers):
        parent = self.queue()
        parent.take_lock(False, " (run)", self.said.append)
        env = parent.child_env({})
        me = test_lock.Who(OTHER + 1, OTHER + 1, "/w/a", 3600.0)
        tests = test_lock.Queue(self.root, "verify", me, is_alive=alive, sleep=sleep, table=lambda: None,
                                start_of=lambda p: None)
        return parent, build_lock.BuildLock.of(tests, environ=env, **readers)

    def check_given_back(self, parent, child, polls):
        self.assertEqual(polls, [True, True])
        self.assertEqual(test_lock.file_text(self.root / "verify.lock" / "nonce"), parent.nonce)
        self.assertEqual(test_lock.file_text(self.root / "build.lock" / "nonce"), child.q.nonce)
        self.assertEqual([test_lock.Queue.listed(self.root / f) for f in ("verify.queue", "verify.yield")], [[], []])
        child.drop()
        parent.mark(4242)
        self.assertEqual(test_lock.file_text(self.root / "verify.lock" / "winpid"), "4242")
        parent.mark(None)
        parent.drop_lock()
        self.assertFalse((self.root / "verify.lock").exists())

    def test_a_build_nested_in_a_test_lock_holder_frees_the_test_line_while_it_waits_for_the_slot(self):
        held = self.lock(winpid=OTHER)
        polls = []

        def sleep(_):
            self.assertFalse((self.root / "build.lock" / "nonce").exists(), "the nested build took the slot early")
            polls.append(self.other_takes_the_test_lock())
            if len(polls) == 2:
                shutil.rmtree(held)

        parent, child = self.parent_and_child(sleep)
        child.take(False, "cmake --build", self.said.append)
        self.check_given_back(parent, child, polls)

    def test_a_build_nested_in_a_test_lock_holder_frees_the_test_line_while_it_waits_for_memory(self):
        frees, polls = [1.0, 1.0, 1.0, 9.0], []

        def sleep(_):
            polls.append(self.other_takes_the_test_lock())

        parent, child = self.parent_and_child(sleep, min_free_gb=6.0, free_gb=lambda: frees.pop(0),
                                              biggest=lambda: "x")
        child.take(False, "cmake --build", self.said.append)
        self.check_given_back(parent, child, polls)

    def test_a_nested_build_with_a_place_free_lends_the_lock_before_the_settle_wait_or_a_floor_that_dropped(self):
        """A place is free and memory reads at the floor when the build asks, but the claim would still wait: for a
        build in another slot that just started, or for memory that dropped in between."""
        for settle in (True, False):
            with self.subTest("settle" if settle else "memory dropped"):
                self.lends_before_the_claim_waits(settle)

    def lends_before_the_claim_waits(self, settle: bool) -> None:
        other = self.holder("build-wsl.lock", winpid=OTHER) if settle else None
        if other is not None:
            (other / build_lock.STARTED).write_text("\n", encoding="utf-8")
        frees = [9.0] * 3 if settle else [9.0, 1.0, 1.0, 1.0, 9.0]
        polls = []

        def sleep(_):
            polls.append(self.other_takes_the_test_lock())
            if other is not None and len(polls) == 2:
                shutil.rmtree(other)

        parent, child = self.parent_and_child(sleep, min_free_gb=6.0, free_gb=lambda: frees.pop(0),
                                              biggest=lambda: "x")
        child.take(False, "cmake --build", self.said.append)
        self.check_given_back(parent, child, polls)

    def test_a_build_nested_in_a_test_lock_holder_that_waits_for_nothing_keeps_the_lock_where_it_is(self):
        parent, child = self.parent_and_child(self.fail_sleep)
        folder = parent.held
        child.take(False, "cmake --build", self.said.append)
        self.assertEqual((parent.held, test_lock.file_text(folder / "nonce")), (folder, parent.nonce))
        child.drop()
        parent.drop_lock()


class LostLendTests(TogetherCase):
    def test_a_turn_whose_nested_build_never_took_the_lent_lock_back_fails_naming_it(self):
        """The nested build gives the lock to the line and is stopped before it takes it back: whether a third run
        took the lock meanwhile or nobody did, the command went on without it, so the turn fails with the cause."""
        for third in (True, False):
            with self.subTest(third=third):
                self.lend_never_taken_back(third)

    def lend_never_taken_back(self, third: bool) -> None:
        q, other = self.queue(), self.other_tests()

        def popen(argv, cwd, env):
            test_lock.lent(env, q).give()
            if third:
                other.take_lock(False, "", self.said.append)
            return Child(0, [], self.root / "verify.lock")

        with self.assertRaisesRegex(turn.TurnError, r"lent to a build nested in `t` that never took it back"):
            turn.turn(q, turn.Plan("verify", {"test": ["t"]}), "tests", [], ".", "f", {}, popen, self.said.append)
        self.assertEqual(test_lock.file_text(self.root / "verify.lock" / "winpid"), str(OTHER) if third else "")
        other.release()
        self.assertEqual([test_lock.Queue.listed(self.root / f) for f in ("verify.queue", "verify.yield")], [[], []])

    def test_a_command_whose_nested_build_was_stopped_while_lent_is_stopped_before_its_tests_go_on(self):
        """The nested build lends the lock and is killed before it takes it back, and a third run takes the lock: the
        turn stops the command before the rest of it (its own tests) runs beside the third run."""
        q, other, killed, ran = self.queue(), self.other_tests(), [], []
        gone = test_lock.Queue(self.root, "verify", test_lock.Who(DEAD, DEAD, "/w/a", 3600.0), is_alive=alive,
                               table=lambda: None, start_of=lambda pid: None)

        class Command:
            pid = 4242

            def __init__(self, env):
                self.env = env

            def wait(self):
                test_lock.lent(self.env, gone).give()
                other.take_lock(False, "", lambda _: None)
                end = time.time() + 5
                while time.time() < end and not killed:
                    time.sleep(0.01)
                if not killed:
                    ran.append("tests")
                return 1 if killed else 0

            def kill(self):
                killed.append(1)

        with mock.patch.object(turn, "WATCH_S", 0.01, create=True), \
                mock.patch.object(turn.proc_tree.Tree, "stop", lambda tree: tree.child.kill()), \
                self.assertRaisesRegex(turn.TurnError, r"the turn stopped the command"):
            turn.turn(q, turn.Plan("verify", {"test": ["t"]}), "tests", [], ".", "f", {},
                      lambda argv, cwd, env: Command(env), self.said.append)
        self.assertEqual((killed, ran), ([1], []))
        other.release()
        self.assertEqual([test_lock.Queue.listed(self.root / f) for f in ("verify.queue", "verify.yield", "verify.lent")],
                         [[], [], []])

    def test_a_loan_taken_back_while_the_holder_looks_is_no_lost_lock(self):
        """The nested build takes the lock back between the holder reading its folder (lent out) and reading the loan
        record (removed by that take-back): the holder's lock is its own again, so its command runs on."""
        q = self.queue()
        q.enter(False)
        self.assertTrue(q.attempt(False))
        loan = test_lock.lent(q.child_env({}), q)
        loan.give()
        real = q.owns

        def owns(folder):
            seen = real(folder)
            loan.reclaim(self.said.append)
            loan.settle()
            return seen

        with mock.patch.object(q, "owns", owns):
            self.assertFalse(q.lend_lost())
        self.assertTrue(q.owns(q.held))
        q.release()

    def test_a_command_whose_nested_build_still_waits_on_the_loan_runs_on(self):
        q, killed = self.queue(), []

        class Command:
            pid = 4242

            def __init__(self, env):
                self.env = env

            def wait(self):
                test_lock.lent(self.env, q).give()
                time.sleep(0.1)
                return 0

            def kill(self):
                killed.append(1)

        with mock.patch.object(turn, "WATCH_S", 0.01), mock.patch.object(turn.proc_tree.Tree, "stop", lambda tree: tree.child.kill()), \
                self.assertRaisesRegex(turn.TurnError, r"lent to a build nested in `t` that never took it back"):
            turn.turn(q, turn.Plan("verify", {"test": ["t"]}), "tests", [], ".", "f", {},
                      lambda argv, cwd, env: Command(env), self.said.append)
        self.assertEqual(killed, [])


class HolderTests(TogetherCase):
    def taken(self) -> test_lock.Queue:
        q = self.queue()
        q.enter(False)
        self.assertTrue(q.attempt(False))
        return q

    def test_a_ticket_another_run_has_open_never_stops_the_run_that_takes_or_leaves_the_line(self):
        """On Windows a ticket another run is reading cannot be deleted: taking a place and releasing try again, and a
        ticket still open after the tries stays where it is while the run goes on."""
        for step, busy, left in (("take", 3, False), ("release", 3, False), ("take", 10 ** 6, True)):
            with self.subTest(step=step, busy=busy):
                self.assertEqual(self.busy_ticket(step, busy), left)

    def busy_ticket(self, step: str, busy: int) -> bool:
        """Whether the ticket is still there after the step, its first `busy` removals refused as open."""
        real, tries = Path.unlink, [0]

        def unlink(path, missing_ok=False):
            if path.parent.name == "verify.queue" and tries[0] < busy:
                tries[0] += 1
                raise PermissionError(13, "in use", str(path))
            return real(path, missing_ok=missing_ok)

        q = self.queue()
        q.enter(False)
        ticket = q.ticket
        with mock.patch.object(test_lock, "REMOVE_PAUSE_S", 0.0), mock.patch.object(Path, "unlink", unlink):
            self.assertTrue(q.attempt(False)) if step == "take" else q.release()
        left = ticket.exists()
        q.release()
        ticket.unlink(missing_ok=True)
        return left

    def test_a_waiter_reads_a_holder_live_while_its_files_are_written_or_rewritten(self):
        """The turn was not started by Git Bash, so its pid is its Windows pid and in no MSYS table: a waiter that
        read no `winpid` while the holder wrote it, or an empty one while it rewrote it, called the holder dead."""
        me = test_lock.Who(OTHER, OTHER, "/w/b", 3600.0)
        folder, real, seen = self.root / "verify.lock", Path.write_text, []
        q = test_lock.Queue(self.root, "verify", test_lock.Who(LIVE, LIVE, "/w/a", 3600.0), is_alive=alive,
                            table=lambda: None, start_of=lambda pid: None)

        def write_text(path, text, *rest, **more):
            if path.parent == folder:
                path.open("w").close()
                seen.append((path.name, test_lock.holder_alive(folder, me, time.time(), alive, True, lambda: {},
                                                               lambda pid: None)))
            return real(path, text, *rest, **more)

        q.enter(False)
        with mock.patch.object(Path, "write_text", write_text):
            self.assertTrue(q.attempt(False))
            q.mark(4242)
            q.mark(None)
        self.assertTrue(seen)
        self.assertEqual([name for name, live in seen if not live], [])
        self.assertEqual(sorted(p.name for p in folder.iterdir() if p.name.startswith(".")), [])
        q.release()

    def test_a_release_ends_quietly_when_another_run_cleared_the_folder_meanwhile(self):
        q = self.taken()
        folder = q.held

        def owns(_, path):
            shutil.rmtree(path)
            return True

        with mock.patch.object(test_lock.Queue, "owns", owns):
            test_lock.remove(folder, q)
        self.assertFalse(folder.exists())
        q.held = None

    def test_what_a_release_that_gave_up_leaves_holds_nothing_once_its_run_ends_or_soon_after(self):
        q = test_lock.Queue(self.root, "verify", test_lock.Who(LIVE, LIVE, "/w/a", 3600.0), is_alive=alive,
                            table=lambda: None, start_of=lambda pid: None)
        q.enter(False)
        self.assertTrue(q.attempt(False))
        folder, real = q.held, Path.unlink

        def unlink(path, *rest, **more):
            if path.name == "nonce":
                raise PermissionError("a reader has it open")
            return real(path, *rest, **more)

        with mock.patch.object(Path, "unlink", unlink), mock.patch.object(test_lock.time, "sleep", lambda _: None):
            q.drop_lock(self.said.append)
        me, now = test_lock.Who(OTHER, OTHER, "/w/b", 3600.0), time.time()
        later = now + getattr(test_lock, "WRITE_S", 2.0) + 1

        def live(when, runs):
            return test_lock.holder_alive(folder, me, when, lambda pid: runs or pid != LIVE, True, lambda: {},
                                          lambda pid: None)

        self.assertEqual((live(now, False), live(now, True), live(later, True)), (False, True, False))
        shutil.rmtree(folder)
        folder.mkdir()
        (folder / "nonce").write_text("0123\n", encoding="utf-8")
        self.assertEqual((live(now, True), live(later, True)), (True, False))
        shutil.rmtree(folder)

    def test_a_folder_with_no_pid_reads_dead_once_its_write_window_is_past(self):
        """A taker stopped between its first dot file and the move leaves that file alone; a clear that met a reader
        holding `tree` open leaves `tree`: neither holds the place past the write window, with stale_hours at 6."""
        me, now = test_lock.Who(OTHER, OTHER, "/w/b", 6 * 3600.0), time.time()
        later = now + getattr(test_lock, "WRITE_S", 2.0) + 1
        folder = self.root / "verify.lock"
        for name in (".nonce.1a2b3c4d", "tree"):
            with self.subTest(name):
                folder.mkdir()
                (folder / name).write_text("x\n", encoding="utf-8")
                self.assertEqual([test_lock.holder_alive(folder, me, when, alive, True, lambda: {}, lambda pid: None)
                                  for when in (now, later)], [True, False])
                shutil.rmtree(folder)

    def test_a_lock_whose_command_just_exited_stays_held_while_its_turn_runs(self):
        q, other = self.taken(), self.other_tests()
        q.mark(DEAD)
        other.enter(False)
        self.assertFalse(other.attempt(False), "a waiter took the lock between the command's exit and mark(None)")
        other.release()
        q.mark(None)
        q.drop_lock()

    def test_a_release_never_removes_a_folder_that_is_no_longer_its_own(self):
        q, other = self.taken(), self.other_tests()
        shutil.rmtree(q.held)
        other.enter(False)
        self.assertTrue(other.attempt(False))
        q.mark(4242)
        q.drop_lock()
        self.assertEqual(test_lock.file_text(self.root / "verify.lock" / "winpid"), str(OTHER))
        other.release()

    def test_a_release_retry_stops_when_the_next_holder_took_the_place(self):
        q, other = self.taken(), self.other_tests()
        folder, real = q.held, os.rmdir
        failed = []

        def rmdir(path, *rest, **more):
            if Path(path) == folder and not failed:
                failed.append(1)
                raise PermissionError("in use")
            return real(path, *rest, **more)

        def pause(_):
            shutil.rmtree(folder)
            other.enter(False)
            self.assertTrue(other.attempt(False))

        with mock.patch.object(test_lock.os, "rmdir", rmdir), mock.patch.object(test_lock.time, "sleep", pause):
            q.drop_lock()
        self.assertEqual(test_lock.file_text(folder / "winpid"), str(OTHER))
        other.release()

    def test_a_release_that_gives_up_says_so(self):
        q = self.taken()
        folder = q.held

        def rmdir(path, *rest, **more):
            raise PermissionError("in use")

        with mock.patch.object(test_lock.os, "rmdir", rmdir), mock.patch.object(test_lock.time, "sleep", lambda _: None):
            q.drop_lock(self.said.append)
        self.assertRegex(self.said[-1], r"^turn: could not remove .*verify\.lock after \d+ tries")
        shutil.rmtree(folder)


if __name__ == "__main__":
    unittest.main()
