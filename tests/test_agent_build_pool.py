"""agent_tools build slots: a slot that counts in another slot's pool takes a place there too, so its builds and the pool's never run more at once than the pool has places (ADR-0168)."""

import clean_env  # noqa: F401  # isort: skip
import sys
import unittest
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from agent_tools import build_slots, test_lock, turn  # noqa: E402
from tests.test_agent_build_lock import Waited, _Proj  # noqa: E402
from tests.test_agent_build_slots import QUEUES, WSL, SlotCase, waited  # noqa: E402
from tests.test_agent_lanes import LANES, ProjectCase  # noqa: E402
from tests.test_agent_turn import DEAD, LIVE, Child  # noqa: E402

POOLED = build_slots.Rule("wsl", counts_in="build")
POOL = build_slots.Rule()


def locks(root: Path) -> list:
    return sorted(p.name for p in root.glob("*.lock"))


class PoolPlaces(SlotCase):
    def test_a_wsl_holder_counts_in_the_build_pool_only_with_the_option_on(self):
        for rule, second_waits in ((POOLED, True), (WSL, False)):
            with self.subTest(counts_in=rule.counts_in):
                wsl = self.slot(rule, "/w/linux", pool_rule=POOL)
                wsl.take(False, "ctest", self.said.append)
                self.assertEqual(locks(self.root), ["build-wsl.lock", "build.lock"] if second_waits else ["build-wsl.lock"])
                build = self.slot(None, "/w/b", sleep=waited)
                if second_waits:
                    with self.assertRaises(Waited):
                        build.take(False, "b", self.said.append)
                    self.assertRegex(self.said[-1], r"^turn: waiting for the build lock \(1 in line, held by /w/linux ")
                else:
                    build.take(False, "b", self.said.append)
                build.drop()
                wsl.drop()
                self.assertEqual(locks(self.root), [])

    def test_a_wsl_run_waits_for_a_pool_place_before_it_takes_its_own(self):
        self.place(winpid=LIVE)
        wsl = self.slot(POOLED, "/w/linux", sleep=waited, pool_rule=POOL)
        with self.assertRaises(Waited):
            wsl.take(False, "ctest", self.said.append)
        wsl.drop()
        self.assertEqual(locks(self.root), ["build.lock"])

    def test_a_wsl_run_nested_in_a_build_holder_passes_through_the_pool_and_a_build_nested_in_it_passes_through_both(self):
        outer = self.slot(None, "/w/a")
        outer.take(False, "b", self.said.append)
        inner = self.slot(POOLED, "/w/a", pool_rule=POOL)
        inner.environ = outer.child_env({})
        inner.take(False, "ctest", self.said.append)
        self.assertEqual((inner.pool.nested, inner.nested, locks(self.root)), (True, False, ["build-wsl.lock", "build.lock"]))
        inner.drop()
        outer.drop()
        wsl = self.slot(POOLED, "/w/linux", pool_rule=POOL)
        wsl.take(False, "ctest", self.said.append)
        nested = self.slot(None, "/w/linux")
        nested.environ = wsl.child_env({})
        nested.take(False, "b", self.said.append)
        self.assertTrue(nested.nested)
        wsl.drop()


class PoolConfig(ProjectCase):
    def lanes(self, slots):
        queues = QUEUES | {"linux": {"build": ["lb"], "test": ["lt"], "slot": "wsl"}}
        self.write_lanes(LANES | {"turn": {"queues": queues, "slots": slots},
                                  "status": {"verify_dir": str(self.dir / "state-dir")}})
        return _Proj(self.dir)

    def test_a_turn_on_a_pooled_slot_holds_a_pool_place_beside_its_own_while_it_runs(self):
        root, plan = turn.load(self.lanes({"wsl": {"counts_in": "build"}}), "linux")
        self.assertEqual(plan.rule.counts_in, "build")
        seen = []

        def popen(argv, cwd, env):
            seen.append((argv, locks(root)))
            return Child(0, [], root / "build-wsl.lock")

        q = test_lock.Queue(root, plan.queue, test_lock.Who(LIVE, LIVE, "/w/a", 3600.0), is_alive=lambda pid: pid != DEAD,
                            table=lambda: None)
        for mode, extra, held in (("build", [], ["build-wsl.lock", "build.lock"]),
                                  ("run", ["wsl", "-lc", "x"], ["build-wsl.lock", "build.lock", "linux.lock"])):
            with self.subTest(mode):
                seen.clear()
                run = turn.turn(q, plan, mode, extra, "/w/a", "x", {}, popen=popen, say=lambda text: None, with_build=True)
                self.assertEqual((run.rc, seen[-1][1], locks(root)), (0, held, []))

    def test_a_counts_in_that_cannot_be_used_is_refused_with_the_fix(self):
        cases = [({"wsl": {"counts_in": "mac"}}, "slots.wsl.counts_in names another slot whose places"),
                 ({"wsl": {"counts_in": "wsl"}}, "slots.wsl.counts_in names another slot whose places"),
                 ({"wsl": {"counts_in": 2}}, "slots.wsl.counts_in is a slot name"),
                 ({"wsl": {"counts_in": "build"}, "build": {"counts_in": "wsl"}}, "counts_in names .+, which counts in")]
        for slots, message in cases:
            with self.subTest(message):
                with self.assertRaisesRegex(turn.TurnError, message):
                    turn.load(self.lanes(slots), None)


if __name__ == "__main__":
    unittest.main()
