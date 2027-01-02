"""M-96's arm comparison on a small state folder: the sample's exclusions, each measure per arm and split, the cap line and each outcome of the ship rule."""

import clean_env  # noqa: F401  # isort: skip
import json
import sys
import tempfile
import unittest
from datetime import datetime
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from tasks import dispatch_m96  # noqa: E402
from tasks.dispatch_m96 import Row  # noqa: E402

ON = "2027-01-03T00:00:00-06:00"
NOW = datetime.fromisoformat("2027-01-05T00:00:00-06:00")
HEAD = "a" * 40


def rec(item, rnd=0, **kw):
    base = {"item": item, "round": rnd, "kind": "task" if rnd == 0 else "fix", "state": "merged", "report": False,
            "started": f"2027-01-03T0{rnd + 1}:00:00-06:00", "cost": 0.0, "wall_min": 0.0}
    return {**base, **kw}


def round0(item, arm, **kw):
    return rec(item, **{"plan_check": arm, "size": "M", **kw})


FIXTURE = [
    round0("p1", True, state="merged", cost=1.0, wall_min=10.0, pr=11,
           pre_read={"cost": 0.5, "findings": [{}, {}]},
           plan_read={"cost": 0.3, "min": 2.0, "verdict": "blockers", "blockers": [{}, {}]}),
    rec("p1", 1, plan_check=True, cost=1.0, wall_min=5.0, start_cause="note", pr=11, pre_read={"cost": 0.2, "findings": [{}]}),
    rec("p1", 2, plan_check=True, cost=0.5, wall_min=1.0, start_cause="red CI", pr=11),
    rec("p1", 3, plan_check=True, cost=0.5, wall_min=1.0, start_cause="held", pr=11),
    round0("p2", True, size="S", safety=True, state="dropped", cost=1.0, wall_min=4.0,
           plan_read={"cost": 0.2, "min": 1.0, "verdict": "no check"}),
    round0("p3", True, size=None, safety=True, cost=2.0, wall_min=6.0,
           plan_read={"cost": 0.1, "min": 0.5, "verdict": "clean", "blockers": []}),
    round0("c1", False, cost=2.0, wall_min=8.0, pr=12),
    rec("c1", 1, plan_check=False, cost=1.0, wall_min=2.0, start_cause="person", pr=12),
    round0("c2", False, state="running", cost=9.0),
    round0("x1", False, size="S", cost=9.0),
    round0("x2", False, report=True, cost=9.0),
    rec("x3", size="M", cost=9.0),
    round0("x4", False, started="2027-01-02T23:00:00-06:00", cost=9.0),
    rec("x5", 1, plan_check=False, cost=9.0, start_cause="note"),
]


def folder(records, hand=()):
    root = Path(tempfile.mkdtemp())
    (root / "jobs").mkdir()
    for r in records:
        (root / "jobs" / f"{r['item']}-{r['round']}.json").write_text(json.dumps(r), encoding="utf-8")
    for pr, name, findings in hand:
        where = root / "hand_reads" / f"pr-{pr}"
        where.mkdir(parents=True, exist_ok=True)
        (where / name).write_text(json.dumps({"pr": pr, "head": HEAD, "at": ON, "findings": [{}] * findings}), encoding="utf-8")
    return root


def lines(records, hand=(), now=NOW, since=ON):
    out = []
    dispatch_m96.report(folder(records, hand), out.append, datetime.fromisoformat(since) if since else None, now)
    return out


def row(**kw):
    return Row(**{"merged": 80, "closed": 0, "cost": 4.0, "rounds": 0.4, "pre": 0, "headless": 0, "coordinator": 0,
                  "minutes": 0, "plan_min": 0, **kw})


class MeasuresTest(unittest.TestCase):
    def test_each_measure_per_arm_and_split(self):
        hand = [(11, "aaaaaaaaaaaa.json", 1), (11, "aaaaaaaaaaaa.coordinator.json", 2), (12, "aaaaaaaaaaaa.coordinator.json", 1)]
        out = lines(FIXTURE, hand)
        self.assertEqual(out[0], "M-96: 14 records, key on since 2027-01-03T00:00-06:00, 5 items drawn")
        self.assertEqual(out[1:7], [
            "plan all: 2 merged, 1 closed; per merged item: cost $3.65, note-driven fix rounds 1.00, findings 3.00 "
            "(pre-read 1.50, headless 0.50, coordinator 1.00), minutes 13.5 (plan read 1.8 beside, not added)",
            "plan size M: 1 merged, 0 closed; per merged item: cost $4.00, note-driven fix rounds 2.00, findings 6.00 "
            "(pre-read 3.00, headless 1.00, coordinator 2.00), minutes 17.0 (plan read 2.0 beside, not added)",
            "plan safety: 1 merged, 1 closed; per merged item: cost $3.30, note-driven fix rounds 0.00, findings 0.00 "
            "(pre-read 0.00, headless 0.00, coordinator 0.00), minutes 10.0 (plan read 1.5 beside, not added)",
            "control all: 1 merged, 0 closed; per merged item: cost $3.00, note-driven fix rounds 1.00, findings 1.00 "
            "(pre-read 0.00, headless 0.00, coordinator 1.00), minutes 10.0 (plan read 0.0 beside, not added)",
            "control size M: 1 merged, 0 closed; per merged item: cost $3.00, note-driven fix rounds 1.00, findings 1.00 "
            "(pre-read 0.00, headless 0.00, coordinator 1.00), minutes 10.0 (plan read 0.0 beside, not added)",
            "control safety: 0 merged, 0 closed; per merged item: cost $0.00, note-driven fix rounds 0.00, findings 0.00 "
            "(pre-read 0.00, headless 0.00, coordinator 0.00), minutes 0.0 (plan read 0.0 beside, not added)",
        ])
        self.assertEqual(out[7], "plan arm verdicts: 1 clean, 1 blockers, 1 no check; 2 blocker(s); 1 of 3 armed round(s) ran no check")
        self.assertEqual(out[8], "plan reads: $0.60 of the $60 cap")
        self.assertEqual(out[9:], ["ship rule: undecided (plan 2, control 1 of 80 merged each); the counts are not met yet"])

    def test_since_defaults_to_the_first_draw_and_no_draw_says_so(self):
        self.assertEqual(lines(FIXTURE, since=None)[0], "M-96: 14 records, key on since 2027-01-02T23:00-06:00, 6 items drawn")
        [said] = lines([rec("x3", size="M")], since=None)
        self.assertRegex(said, r"^M-96: no drawn item in .+jobs: the key has not been on$")


class CapTest(unittest.TestCase):
    def test_the_stop_word_at_59_usd_and_at_21_days(self):
        def many(total):
            return [round0("p1", True, plan_read={"cost": total - 10.0, "verdict": "clean"}),
                    rec("other", 0, plan_read={"cost": 10.0, "verdict": "clean"})]
        cases = [
            (58.99, NOW, "plan reads: $58.99 of the $60 cap", []),
            (59.0, NOW, "plan reads: $59.00 of the $60 cap",
             ["stop: the plan reads reached $59: set dispatch.plan_check to null at once"]),
            (1.0, datetime.fromisoformat("2027-01-24T00:00:00-06:00"), "plan reads: $1.00 of the $60 cap",
             ["stop: 21 days since the key went on"]),
        ]
        for total, now, cap, stops in cases:
            with self.subTest(total=total, now=now):
                out = lines(many(total), now=now)
                at = out.index(cap)
                self.assertEqual(out[at + 1:-1], stops)
                tail = "the run stopped first: set the key to null, the run is not extended" if stops else "the counts are not met yet"
                self.assertTrue(out[-1].endswith(tail), out[-1])

    def test_an_item_started_past_the_21_days_is_out(self):
        late = round0("late", True, started="2027-01-24T00:00:00-06:00")
        self.assertIn("M-96: 2 records, key on since 2027-01-03T00:00-06:00, 1 items drawn",
                      lines([round0("p1", True), late]))


class ShipRuleTest(unittest.TestCase):
    def test_each_outcome(self):
        cases = [
            ("undecided before the counts", row(merged=79), row(), False, "ship rule: undecided (plan 79, control 80"),
            ("undecided at a stop", row(), row(merged=10), True, "ship rule: undecided (plan 80, control 10 of 80 merged each); "
             "the run stopped first"),
            ("met at the lines", row(rounds=0.30, cost=4.4), row(), True, "ship rule: met, note-driven rounds 0.30 against 0.40 "
             "(at least 0.10 lower), cost $4.40 against $4.00 (at most 10% higher): the key goes to {\"one_in\": 1}"),
            ("missed on rounds", row(rounds=0.31), row(), True, "ship rule: missed, note-driven rounds 0.31 against 0.40 (less than"),
            ("missed on cost", row(rounds=0.2, cost=4.41), row(), True, "ship rule: missed, note-driven rounds 0.20 against 0.40 "
             "(at least 0.10 lower), cost $4.41 against $4.00 (over 10% higher): the key goes to null"),
        ]
        for name, plan, control, stopped, said in cases:
            with self.subTest(name):
                self.assertTrue(dispatch_m96.verdict(plan, control, stopped).startswith(said),
                                dispatch_m96.verdict(plan, control, stopped))

    def test_the_sample_stop_comes_with_the_verdict(self):
        items = [round0(f"p{n}", True) for n in range(80)] + [round0(f"c{n}", False) for n in range(80)]
        out = lines(items)
        self.assertEqual(out[-2], "stop: 80 merged items in each arm")
        self.assertTrue(out[-1].startswith("ship rule: missed, note-driven rounds 0.00 against 0.00"), out[-1])


if __name__ == "__main__":
    unittest.main()
