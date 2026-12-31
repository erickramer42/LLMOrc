"""dispatch.fix_model_arm: the draw, the signs that move an armed item's fix rounds up, the key off as today, and the report's split by arm."""

import clean_env  # noqa: F401  # isort: skip
import sys
import unittest
from pathlib import Path
from unittest import mock

REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from agent_tools import outcome_calc, outcome_report  # noqa: E402
from tasks import dispatch_config, dispatch_fix_arm, dispatch_light, dispatch_run  # noqa: E402
from tasks.dispatch_config import DispatchError, FixModelArm  # noqa: E402
from tests.dispatch_fakes import FakeHub, completed, make_config, raw_pull  # noqa: E402
from tests.test_dispatch_owns import Base, job  # noqa: E402

HEAD, START = "a" * 40, "c" * 40
ARM = FixModelArm(model="haiku", one_in=1)
MODELS = ("haiku", "sonnet", "opus")
ARMED = {dispatch_fix_arm.FIELD: "haiku"}


class Draw(unittest.TestCase):
    def test_round_zero_draws_once_and_a_safety_or_report_item_or_a_later_round_never_does(self):
        cfg = make_config(Path("."), fix_model_arm=FixModelArm("haiku", 3))
        drawn = next(i for i in (f"item-{n}" for n in range(50)) if dispatch_fix_arm.drawn(i, 3))
        left = next(i for i in (f"item-{n}" for n in range(50)) if not dispatch_fix_arm.drawn(i, 3))
        cases = [("drawn", cfg, {"item": drawn}, "haiku", "haiku"),
                 ("left out", cfg, {"item": left}, None, False),
                 ("key off", make_config(Path(".")), {"item": drawn}, None, "absent"),
                 ("safety", cfg, {"item": drawn, "safety": True}, None, "absent"),
                 ("report", cfg, {"item": drawn, "report": True}, None, "absent"),
                 ("a later round", cfg, {"item": drawn, "round": 1}, None, "absent"),
                 ("already drawn", cfg, {"item": left, dispatch_fix_arm.FIELD: "sonnet"}, "sonnet", "sonnet")]
        for name, conf, fields, model, kept in cases:
            with self.subTest(name):
                rec = {"round": 0, "safety": False, **fields}
                self.assertEqual(dispatch_fix_arm.arm(conf, rec), model)
                self.assertEqual(rec.get(dispatch_fix_arm.FIELD, "absent"), kept)
                again = dict(rec)
                dispatch_fix_arm.arm(conf, again)
                self.assertEqual(again, rec)
        items = [f"item-{n}" for n in range(20)]
        self.assertNotEqual([dispatch_fix_arm.drawn(i, 2) for i in items], [dispatch_light.drawn(i, 2) for i in items])

    def test_the_key_parses_with_its_default_and_refuses_bad_values(self):
        self.assertIsNone(dispatch_config._fix_model_arm(None, "demo"))
        self.assertEqual(dispatch_config._fix_model_arm({"model": " haiku "}, "demo"), FixModelArm("haiku", 2))
        self.assertEqual(dispatch_config._fix_model_arm({"model": "haiku", "one_in": 4}, "demo"), FixModelArm("haiku", 4))
        for bad in ("haiku", {}, {"model": ""}, {"model": "haiku", "one_in": 0}, {"model": "haiku", "one_in": True},
                    {"model": "haiku", "one_in": 1.5}, {"model": "haiku", "every": 2}):
            with self.subTest(bad=bad), self.assertRaisesRegex(DispatchError, "fix_model_arm takes"):
                dispatch_config._fix_model_arm(bad, "demo")

    def test_own_lines_are_the_new_side_of_the_rounds_diff_and_serious_reads_both_sources(self):
        diff = ("diff --git a/a.py b/a.py\n--- a/a.py\n+++ b/a.py\n@@ -2,0 +3,2 @@\n+x\n+y\n@@ -9 +11 @@\n-z\n+w\n"
                "diff --git a/gone.py b/gone.py\n--- a/gone.py\n+++ /dev/null\n@@ -1 +0,0 @@\n-q\n")
        self.assertEqual(dispatch_fix_arm.own_lines(Path("."), START, HEAD, lambda *a, **k: completed(diff)), {"a.py": {3, 4, 11}})
        self.assertEqual(dispatch_fix_arm.own_lines(Path("."), START, HEAD, lambda *a, **k: completed("", 128)), {})
        rec = {"head": HEAD, "pre_read": {"head": HEAD, "findings": [{"file": "a.py", "line": 3, "severity": "blocker"},
                                                                   {"file": "a.py", "line": 4, "severity": "concern"}]}}
        stale = {"head": HEAD, "pre_read": {"head": START, "findings": [{"file": "a.py", "line": 3}]}}
        self.assertEqual(dispatch_fix_arm.serious(rec, ["blocker src\\b.py:7: a claim", "concern c.py:1: other"]),
                         [("a.py", 3), ("src/b.py", 7)])
        self.assertEqual(dispatch_fix_arm.serious(stale, []), [])

    def test_a_fold_member_counts_only_its_own_lineages_rounds(self):
        cfg = make_config(Path("."), fix_models=MODELS, fix_model_arm=ARM)
        fold = {"pr": 7, "head": HEAD, "fold": {"files": ["b.py"]}}
        red = {"start_failed": [{"job": "tests"}]}
        cases = [("the pull request's round stalled", {}, {"stop": "stall"}, None, None),
                 ("the pull request's round red at its start", {}, red, [{"job": "tests"}], None),
                 ("the pull request's round unverified", {}, {"fault": "unverified"}, None, None),
                 ("the member's round stalled", {"stop": "stall"}, {}, None, dispatch_fix_arm.STALL),
                 ("the member's round red at its start", red, {}, [{"job": "tests"}], dispatch_fix_arm.RED_TWICE),
                 ("the member's round unpushed", {"round_push_failed": HEAD}, {}, None, dispatch_fix_arm.UNPUSHED)]
        for name, mine, theirs, failed, want in cases:
            with self.subTest(name):
                who = {"item": "member", "kind": "fix", "round": 1, "model": "haiku", "safety": False, **ARMED, **fold, **mine}
                pr = {"item": "lead", "kind": "fix", "round": 2, "model": "haiku", "safety": False, **ARMED, **fold, **theirs}
                known = [{**pr, "round": 1}, pr, who]
                got = dispatch_fix_arm.pick(cfg, who, pr, known, failed, lambda: [], "sonnet", 2)
                self.assertEqual(got, ("opus", {dispatch_fix_arm.SIGN: want}) if want else ("haiku", {}))


class Rounds(Base):
    """Fix rounds through start_fix: round 0 on sonnet, fix_models haiku, sonnet, opus, fix_step_from 2 (today's rounds:
    sonnet, then opus)."""

    def start(self, cfg, earlier, problem="red", failed=None, lines=None, round_zero=None):
        self.cfg = cfg
        self.popen.reset_mock()
        task = job(state="held", pr=7, head=HEAD, **(ARMED if round_zero is None else round_zero))
        records = self.keep(task, *earlier)
        with mock.patch.object(dispatch_fix_arm, "own_lines", return_value=lines or {}):
            said = dispatch_run.start_fix(cfg, FakeHub(raw_pull()), records[-1], records, problem, self.notify, self.popen, failed=failed)
        self.assertIn("started", said)
        return self.disk()[-1]

    def config(self, name, **kw):
        return make_config(self.root, state_dir=self.root / name, fix_models=MODELS, fix_rounds=3, **kw)

    def ended(self, rnd=1, **kw):
        return job(kind="fix", round=rnd, state="held", pr=7, head=HEAD, **{"model": "haiku", **ARMED, **kw})

    def test_each_sign_moves_the_next_round_up_and_no_sign_keeps_the_arm(self):
        serious = {"start_head": START, "pre_read": {"head": HEAD, "findings": [{"file": "a.py", "line": 3, "severity": "blocker"}]}}
        red = {"start_failed": [{"job": "tests", "step": None}]}
        cases = [("stall", {"stop": "stall"}, None, None, dispatch_fix_arm.STALL),
                 ("tool stop", {"stop": "tool"}, None, None, dispatch_fix_arm.TOOL),
                 ("same check red twice", red, [{"job": "tests"}], None, dispatch_fix_arm.RED_TWICE),
                 ("another check red", red, [{"job": "lint"}], None, None),
                 ("unverified", {"fault": "unverified"}, None, None, dispatch_fix_arm.UNVERIFIED),
                 ("push refused", {"round_push_failed": HEAD}, None, None, dispatch_fix_arm.UNPUSHED),
                 ("head where it started", {"start_head": HEAD}, None, None, dispatch_fix_arm.UNPUSHED),
                 ("serious finding on its lines", serious, None, {"a.py": {3}}, dispatch_fix_arm.SERIOUS),
                 ("serious finding on other lines", serious, None, {"a.py": {4}}, None),
                 ("no sign", {}, None, None, None)]
        for name, fields, failed, lines, want in cases:
            with self.subTest(name):
                new = self.start(self.config(name.replace(" ", "-"), fix_model_arm=ARM), [self.ended(**fields)],
                                 failed=failed, lines=lines)
                self.assertEqual((new["model"], new.get(dispatch_fix_arm.SIGN)), ("opus" if want else "haiku", want))
                self.assertEqual(new[dispatch_fix_arm.FIELD], "haiku")

    def test_the_first_fix_round_takes_the_arm_and_a_task_round_is_no_sign(self):
        new = self.start(self.config("first", fix_model_arm=ARM), [], round_zero={**ARMED, "stop": "stall", "start_head": HEAD})
        self.assertEqual((new["model"], new.get(dispatch_fix_arm.SIGN), new["round"]), ("haiku", None, 1))

    def test_a_later_round_keeps_its_arm_and_its_sign_with_the_key_changed_or_off(self):
        moved = self.ended(2, model="opus", **{dispatch_fix_arm.SIGN: dispatch_fix_arm.STALL})
        for name, kw in (("key on", {"fix_model_arm": ARM}), ("key off", {})):
            with self.subTest(name):
                kept = self.start(self.config("kept-" + name.replace(" ", "-"), **kw), [self.ended(1), self.ended(2)])
                self.assertEqual((kept["model"], kept.get(dispatch_fix_arm.SIGN), kept[dispatch_fix_arm.FIELD]), ("haiku", None, "haiku"))
                after = self.start(self.config("moved-" + name.replace(" ", "-"), **kw), [self.ended(1, stop="stall"), moved])
                self.assertEqual((after["model"], after[dispatch_fix_arm.SIGN], after[dispatch_fix_arm.FIELD]),
                                 ("opus", dispatch_fix_arm.STALL, "haiku"))

    def test_the_key_off_a_left_out_item_and_a_safety_item_take_todays_rounds_and_records(self):
        cases = [("key off", {}, {}), ("left out", {"fix_model_arm": ARM}, {dispatch_fix_arm.FIELD: False}),
                 ("safety", {"fix_model_arm": ARM}, {"safety": True})]
        for name, kw, zero in cases:
            with self.subTest(name):
                cfg = self.config(name.replace(" ", "-"), **kw)
                first = self.start(cfg, [], round_zero=zero)
                second = self.start(cfg, [job(kind="fix", round=1, state="held", pr=7, head=HEAD, stop="stall", **zero)], round_zero=zero)
                self.assertEqual((first["model"], second["model"]), ("sonnet", "opus"))
                self.assertNotIn(dispatch_fix_arm.SIGN, second)
                self.assertEqual(second.get(dispatch_fix_arm.FIELD, "absent"), zero.get(dispatch_fix_arm.FIELD, "absent"))


def rec(item, rnd, kind="fix", cost=1.0, **kw):
    return {"item": item, "round": rnd, "kind": kind, "cost": cost, "tokens": 10, "client_pid": 1, "state": "merged", **kw}


class Report(unittest.TestCase):
    def test_cost_rounds_escapes_and_moves_per_arm_and_no_part_without_an_arm(self):
        rows = [{"number": 1, "items": {"a": [rec("a", 0, "task", **ARMED), rec("a", 1), rec("a", 2, fix_model_sign="stall")]}},
                {"number": 2, "items": {"b": [rec("b", 0, "task", cost=2.0, **ARMED)]}},
                {"number": 3, "items": {"c": [rec("c", 0, "task", fix_model_arm=False), rec("c", 1, cost=4.0)]}},
                {"number": 4, "items": {"d": [rec("d", 0, "task")]}}]
        escape = {"ok": True, "by_pr": {1: 2, 3: 1, 4: 5}}
        part = outcome_calc.arm_part(rows, escape)
        self.assertEqual(set(part["arms"]), {"haiku", "control"})
        for name, want in (("haiku", (2, 2.5, 1.0, 1.0, {"stall": 1})), ("control", (1, 5.0, 1.0, 1.0, {}))):
            arm = part["arms"][name]
            self.assertEqual((arm["items"], arm["cost"]["median"], arm["rounds"]["mean"], arm["escapes_per_pr"], arm["moved"]), want, name)
        self.assertIsNone(outcome_calc.arm_part(rows[3:], escape))
        unread = outcome_calc.arm_part(rows, {"ok": False, "why": "git log failed"})
        self.assertEqual((unread["arms"]["haiku"]["escapes_per_pr"], unread["escape_why"]), (None, "git log failed"))
        lines = outcome_report._arm_lines(part)
        self.assertIn("control: 1 items on 1 pull requests", lines[1])
        self.assertIn("haiku: 2 items on 2 pull requests", lines[2])
        self.assertIn("moved up by: stall 1", lines[2])
        self.assertEqual(outcome_report._arm_lines(None), [])
        figures = outcome_calc.metrics({**{k: {"ok": False} for k in ("time", "cost", "fix", "scope", "escape", "refused", "usage")},
                                        "fix_arm": part})
        self.assertEqual((figures["fix_arm.haiku.cost.median_usd"], figures["fix_arm.control.rounds_per_item.mean"]), (2.5, 1.0))


if __name__ == "__main__":
    unittest.main()
