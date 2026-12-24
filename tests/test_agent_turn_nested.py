"""agent_tools turn: a turn nested in a command that holds the test lock, a pre-push precheck under `turn --run -- git push`, runs under that hold or lends it, and never waits on the run it sits inside; a stale or forged marker takes nothing."""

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
from tests.test_agent_turn import DEAD, LIVE, LockCase, alive  # noqa: E402

NESTED, OTHER = LIVE + 1, LIVE + 2
DEADLINE_S = 2.0


class Waited(Exception):
    pass


class Done:
    def __init__(self, pid: int, rc: int = 0, before=None):
        self.pid, self.rc, self.before = pid, rc, before

    def wait(self):
        if self.before:
            self.before()
        return self.rc


class NestedCase(LockCase):
    def line(self, name: str, pid: int, sleep) -> test_lock.Queue:
        me = test_lock.Who(pid, pid, "/w/a", 3600.0)
        return test_lock.Queue(self.root, name, me, is_alive=alive, sleep=sleep, windows=False, table=lambda: None,
                               start_of=lambda pid: None)

    def bounded(self, polls: list):
        """A poll that waits a moment, and gives up past DEADLINE_S, so a nested run that waits on its parent fails
        instead of hanging."""
        end = time.time() + DEADLINE_S

        def sleep(_):
            polls.append(1)
            if time.time() > end:
                raise Waited()
            time.sleep(0.01)
        return sleep

    def nested(self, name: str, env: dict, with_build: bool, sleep, seen: list) -> int:
        q = self.line(name, NESTED, sleep)
        slot = build_lock.BuildLock.of(q, 0.0, env)

        def popen(argv, cwd, env):
            seen.append(test_lock.file_text(self.root / "verify.lock" / "winpid"))
            return Done(4343)

        try:
            return turn.turn(q, turn.Plan(name, {"test": ["t"]}), "run", ["precheck"], ".", "f", env, popen,
                             self.said.append, build=slot, with_build=with_build).rc
        finally:
            q.release()
            slot.drop()

    def parent(self, child) -> tuple:
        """`turn --run -- git push` holding the verify lock, its command running `child(env)` in a thread as the
        pre-push hook does, joined within DEADLINE_S plus a second: (the turn's exit, the child's result or error)."""
        q = self.line("verify", LIVE, self.fail_sleep)
        got = {}

        def popen(argv, cwd, env):
            def hook():
                try:
                    got["rc"] = child(env)
                except Exception as exc:
                    got["rc"] = exc
                got["own"] = q.owns(q.held)

            def wait():
                worker = threading.Thread(target=hook, daemon=True)
                worker.start()
                worker.join(DEADLINE_S + 1)
                got.setdefault("rc", "hung")
            return Done(4242, before=wait)

        rc = turn.turn(q, turn.Plan("verify", {"test": ["t"]}), "run", ["git", "push"], ".", "f", {}, popen,
                       self.said.append).rc
        q.release()
        return rc, got


class PrePushTests(NestedCase):
    def test_a_turn_nested_in_a_holder_of_its_own_test_lock_runs_under_that_hold_at_once(self):
        """The pre-push precheck shape: the parent holds the test lock and waits on its command; the nested turn on
        the same queue, a build with it or not, runs inside that hold with no wait and leaves the lock the parent's."""
        for with_build in (False, True):
            with self.subTest(with_build=with_build):
                polls, seen = [], []
                rc, got = self.parent(lambda env, b=with_build, p=polls, s=seen: self.nested(
                    "verify", env, b, self.bounded(p), s))
                self.assertEqual((rc, got, polls, seen), (0, {"rc": 0, "own": True}, [], ["4242"]))
                self.assertFalse((self.root / "build.lock").exists())

    def test_a_turn_nested_in_a_holder_of_another_queues_test_lock_lends_it_while_it_waits_and_runs(self):
        """mutate-changed's linux run in a pre-push precheck under a verify holder, the linux lock busy: the verify
        line runs meanwhile, and the lock is the parent's again once the nested run ends."""
        busy = self.holder("linux.lock", winpid=OTHER)
        other, taken, polls = self.line("verify", OTHER, self.fail_sleep), [], []
        wait = self.bounded(polls)

        def sleep(_):
            other.take_lock(False, "", self.said.append)
            taken.append(other.held is not None)
            other.release()
            if len(taken) == 2:
                shutil.rmtree(busy)
            wait(_)

        rc, got = self.parent(lambda env: self.nested("linux", env, True, sleep, []))
        self.assertEqual((rc, got, taken), (0, {"rc": 0, "own": True}, [True, True]))
        self.assertEqual([test_lock.Queue.listed(self.root / f) for f in ("verify.queue", "verify.yield", "verify.lent")],
                         [[], [], []])


class StaleMarkerTests(NestedCase):
    def test_a_stale_or_forged_marker_takes_the_lock_normally_and_waits_for_a_live_holder(self):
        """A marker whose nonce is not the lock folder's (a holder that left, the lock now another run's), or that
        names a folder whose holder is gone, runs nothing inside a hold: the first waits for the live holder, the
        second takes the lock as its own."""
        folder = self.root / "verify.lock"
        for case, nonce, holder in (("stale", "b" * 32, OTHER), ("forged", "", OTHER), ("gone", "a" * 32, DEAD)):
            with self.subTest(case=case):
                folder.mkdir()
                for key, text in (("nonce", "a" * 32), ("pid", holder), ("winpid", holder), ("turnpid", holder),
                                  ("place", f"1-w{holder}-{holder}"), ("tree", "/w/other")):
                    (folder / key).write_text(f"{text}\n", encoding="utf-8")
                env = {test_lock.MARKER: f"{nonce}@{folder}"}
                seen, polls = [], []
                if holder == DEAD:
                    self.assertEqual((self.nested("verify", env, False, self.bounded(polls), seen), polls), (0, []))
                    self.assertEqual((seen, folder.exists()), ([str(NESTED)], False))
                else:
                    with self.assertRaises(Waited):
                        self.nested("verify", env, False, self.bounded(polls), seen)
                    self.assertEqual((seen, test_lock.file_text(folder / "winpid")), ([], str(OTHER)))
                    shutil.rmtree(folder)
                    for path in (self.root / "verify.queue").iterdir():
                        path.unlink()


if __name__ == "__main__":
    unittest.main()
