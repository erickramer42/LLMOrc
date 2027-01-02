"""dispatch.plan_check: which items draw, the arm's lineage, the brief's lines, the one read of the plan and what the record keeps of it."""

import clean_env  # noqa: F401  # isort: skip
import hashlib
import itertools
import json
import os
import shlex
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from tasks import (  # noqa: E402
    dispatch,
    dispatch_config,
    dispatch_env,
    dispatch_plan_check,
    dispatch_queue,
    dispatch_run,
    dispatch_settings,
    dispatch_state,
)
from tasks.dispatch_config import PlanCheck  # noqa: E402
from tasks.dispatch_plan_check import BLOCKERS, CLEAN, FIELD, NO_CHECK, RESULT, STARTED  # noqa: E402
from tests.dispatch_fakes import FakeHub, make_config, raw_pull  # noqa: E402
from tests.test_dispatch_preread import FakeClient, git_run  # noqa: E402

PLAN = "Approach: add the key.\nFiles: tasks/a.py\nTests: tests/test_a.py::test_key"


def items(one_in: int, want: bool, n: int = 1):
    return [f"item-{i}" for i in range(500) if dispatch_plan_check.drawn(f"item-{i}", one_in) is want][:n]


def record(item: str, rnd: int = 0, size="M", safety=False, **kw):
    rec = dispatch_state.new_record(item, "task" if rnd == 0 else "fix", "add the key", "sonnet", "low", safety, None, rnd,
                                    intent="keep the old path", **kw)
    if size:
        rec["size"] = size
    return rec


def reply(blockers, cost=0.21, **kw) -> dict:
    return {"type": "result", "subtype": "success", "is_error": False, "total_cost_usd": cost,
            "result": json.dumps({"blockers": blockers}), "modelUsage": {"m-fable-5": {}}, **kw}


class Config(unittest.TestCase):
    def test_the_key_is_off_when_absent_or_null_takes_one_in_default_two_and_refuses_anything_else(self):
        proj = mock.Mock(github="o/r", coordination=None, owner=None)
        proj.name = "demo"
        base, root = {"client": "agent", "settings_flag": "--settings", "worktree_root": "trees"}, Path(".")
        for extra, want in (({}, None), ({"plan_check": None}, None), ({"plan_check": {}}, PlanCheck(2)),
                            ({"plan_check": {"one_in": 4}}, PlanCheck(4))):
            with self.subTest(extra=extra):
                self.assertEqual(dispatch_config.parse({**base, **extra}, proj, root, root).plan_check, want)
        for bad in (True, 2, {"one_in": 0}, {"one_in": 1.5}, {"one_in": True}, {"model": "opus"}):
            with self.subTest(bad=bad), self.assertRaisesRegex(dispatch_config.DispatchError, "dispatch.plan_check takes"):
                dispatch_config.parse({**base, "plan_check": bad}, proj, root, root)
        self.assertEqual(dispatch_settings.resolve("plan_check", "demo").path, ("projects", "demo", "dispatch", "plan_check"))

    def test_a_new_record_keeps_its_items_size(self):
        cfg = make_config(Path("."), lane_name="dispatch")
        for size, want in (("M", "M"), (None, None)):
            with self.subTest(size=size):
                item = dispatch_queue.Item("x", "do x", "sonnet", "low", False, None, 1, size=size)
                self.assertEqual(dispatch._new(cfg, item, []).get("size"), want)


class Draw(unittest.TestCase):
    def test_only_an_eligible_round_0_draws_by_its_own_hash(self):
        yes, no = items(2, True)[0], items(2, False)[0]
        on = make_config(Path("."), plan_check=PlanCheck(2))
        cases = (("size M, drawn", on, record(yes), True),
                 ("size M, not drawn", on, record(no), False),
                 ("safety of size S", on, record(yes, size="S", safety=True), True),
                 ("safety with no size", on, record(yes, size=None, safety=True), True),
                 ("size S", on, record(yes, size="S"), None),
                 ("size M-L", on, record(yes, size="M-L"), None),
                 ("a report", on, record(yes, report=True), None),
                 ("a fix round", on, record(yes, rnd=1), None),
                 ("a task's later round", on, {**record(yes), "round": 1}, None),
                 ("drawn already", make_config(Path("."), plan_check=PlanCheck(1)), {**record(no), FIELD: False}, False),
                 ("key off", make_config(Path(".")), record(yes), None),
                 ("run_in", make_config(Path("."), plan_check=PlanCheck(1), run_in=object()), record(yes), None))
        for label, cfg, rec, want in cases:
            with self.subTest(label):
                self.assertIs(dispatch_plan_check.arm(cfg, rec), want)
                self.assertEqual(rec.get(FIELD, "absent"), "absent" if want is None else want)
        for n in range(30):
            self.assertIs(dispatch_plan_check.drawn(f"i{n}", 3),
                          int(hashlib.sha256(f"plan-check:i{n}".encode()).hexdigest(), 16) % 3 == 0)

    def test_a_later_round_keeps_its_lineages_arm_whatever_the_key_says_now(self):
        yes, no = items(2, True)[0], items(2, False)[0]
        for label, item, first, later, want in (
                ("armed, key off later", yes, PlanCheck(2), None, True),
                ("unarmed, one_in 1 later", no, PlanCheck(2), PlanCheck(1), False),
                ("key on only later", yes, None, PlanCheck(1), None)):
            with self.subTest(label):
                rec = record(item)
                dispatch_plan_check.arm(make_config(Path("."), plan_check=first), rec)
                later_rec = dispatch_state.carry(record(item, 1), rec)
                self.assertIs(dispatch_plan_check.arm(make_config(Path("."), plan_check=later), later_rec), want)
                self.assertEqual(later_rec.get(FIELD), want)

    def test_the_env_build_draws_the_arm(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            rec = record(items(1, True)[0])
            dispatch_env.build(make_config(root, plan_check=PlanCheck(1)), rec,
                               lambda *a, **k: subprocess.CompletedProcess(a, 0, str(root / "hooks") if "--git-path" in a[0] else "", ""))
            self.assertIs(rec[FIELD], True)


class Brief(unittest.TestCase):
    def test_an_armed_task_round_0_ends_in_the_plan_and_its_command_and_no_other_round_changes(self):
        with tempfile.TemporaryDirectory() as tmp:
            cfg = make_config(Path(tmp))
            tree = Path(tmp) / "trees" / "x"
            tree.mkdir(parents=True)
            rec = {"safety": False, "kind": "task", "item": "x", "branch": "dispatch/x", "round": 0}
            plain = dispatch_run.job_notes(cfg, rec, tree)
            armed = dispatch_run.job_notes(cfg, {**rec, FIELD: True}, tree)
            self.assertEqual(armed, plain + "\n\n" + dispatch_plan_check.note(cfg, {**rec, FIELD: True}))
            for part in ("Before any code", ".dispatch-plan.md", "the files you will touch", "the tests that prove",
                         "-m tasks.dispatch_plan_check --project demo", "--item x --round 0", "86400000 ms", "not an approval"):
                with self.subTest(part=part):
                    self.assertIn(part, armed)
            for other in ({FIELD: False}, {}, {FIELD: True, "kind": "fix", "round": 1}, {FIELD: True, "round": 1}):
                with self.subTest(other=other):
                    self.assertEqual(dispatch_run.job_notes(cfg, {**rec, **other}, tree), dispatch_run.job_notes(cfg, {**rec, **other, FIELD: False}, tree))
                    self.assertEqual(dispatch_plan_check.note(cfg, {**rec, **other}), "")


class Check(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.root = Path(self._tmp.name)
        self.tree = self.root / "trees" / "x"
        self.tree.mkdir(parents=True)
        self.plan = self.tree / dispatch_plan_check.PLAN_FILE
        self.plan.write_text(PLAN, encoding="utf-8")
        self.cfg = make_config(self.root)
        self.rec = {**record("x"), FIELD: True}
        dispatch_state.write(self.cfg.state_dir, self.rec)
        patch = mock.patch.object(dispatch_env, "read_settings", return_value=self.root / "read_settings.json")
        patch.start()
        self.addCleanup(patch.stop)

    def check(self, client):
        return dispatch_plan_check.check(self.cfg, "x", 0, self.plan, self.tree, client=client)

    def test_a_read_gives_the_blockers_or_clean_and_each_is_kept_with_the_plan_cost_and_minutes(self):
        for label, obj, state, said in (
                ("blockers", reply([{"problem": "misses  the test", "fix": "add it"}, {"problem": ""}, "x"]), BLOCKERS,
                 "1. misses the test Fix: add it"),
                ("clean", reply([]), CLEAN, "names no blocker")):
            with self.subTest(label):
                dispatch_plan_check.path(self.cfg, "x").unlink(missing_ok=True)
                client = FakeClient(obj)
                with mock.patch.object(dispatch_plan_check.time, "monotonic", side_effect=itertools.count(0, 90).__next__):
                    self.assertIn(said, self.check(client))
                cmd, prompt, tree, timeout_s = client.calls[0]
                self.assertEqual((tree, timeout_s), (self.tree, dispatch_plan_check.TIMEOUT_S))
                self.assertIn(f"{dispatch_plan_check.MAX_COST_USD:g}", cmd)
                for part in ("Report blockers\nonly", "add the key", "keep the old path", PLAN):
                    self.assertIn(part, prompt)
                kept = dispatch_plan_check.load(self.cfg, "x")
                self.assertEqual((kept["verdict"], kept["plan"], kept["cost"], kept["round"], kept["min"]),
                                 (state, PLAN, 0.21, 0, 1.5))
                if state == BLOCKERS:
                    self.assertEqual((kept["blockers"], kept["dropped"]), ([{"problem": "misses the test", "fix": "add it"}], 2))

    def test_a_read_that_fails_times_out_or_is_refused_is_no_check_and_never_an_approval(self):
        for label, obj, why, change in (
                ("timed out", subprocess.TimeoutExpired("agent", 600), "ran past 600 s", {}),
                ("crashed", OSError("gone"), "OSError: gone", {}),
                ("client error", reply([], is_error=True, subtype="error_max_budget_usd", result="over budget"), "the client said", {}),
                ("no answer", {**reply([]), "result": "I think the plan is fine."}, "no blockers object", {}),
                ("another model", {**reply([]), "modelUsage": {"m-haiku-5": {}}}, "", {}),
                ("no settings flag", reply([]), "settings_flag is not set", {"settings_flag": ""})):
            with self.subTest(label):
                dispatch_plan_check.path(self.cfg, "x").unlink(missing_ok=True)
                said = dispatch_plan_check.check(self.cfg._replace(**change), "x", 0, self.plan, self.tree, client=FakeClient(obj))
                kept = dispatch_plan_check.load(self.cfg, "x")
                self.assertEqual(kept["verdict"], NO_CHECK)
                self.assertIn(why, kept["why"])
                self.assertIn("not an approval", said)
                self.assertNotIn("names no blocker", said)

    def test_the_check_is_made_once_and_reads_nothing_unarmed_or_without_a_plan(self):
        first = FakeClient(reply([{"problem": "p", "fix": "f"}]))
        said = self.check(first)
        again = FakeClient(reply([]))
        self.assertTrue(self.check(again).startswith(said))
        self.assertEqual(again.calls, [])
        dispatch_plan_check.path(self.cfg, "x").unlink()
        for label, change in (("unarmed", lambda: dispatch_state.write(self.cfg.state_dir, {**self.rec, FIELD: False})),
                              ("no plan", lambda: self.plan.write_text("  \n", encoding="utf-8"))):
            with self.subTest(label):
                dispatch_state.write(self.cfg.state_dir, self.rec)
                change()
                client = FakeClient(reply([]))
                self.check(client)
                self.assertEqual((client.calls, dispatch_plan_check.load(self.cfg, "x")), ([], None))

    def test_a_check_that_started_and_did_not_end_is_no_check(self):
        with mock.patch.object(dispatch_plan_check, "read", side_effect=KeyboardInterrupt):
            with self.assertRaises(KeyboardInterrupt):
                self.check(FakeClient(reply([])))
        self.assertEqual(dispatch_plan_check.load(self.cfg, "x")["verdict"], STARTED)
        self.assertIn("no check ran", self.check(FakeClient(reply([]))))
        self.assertEqual(dispatch_plan_check.fields(self.cfg, self.rec)[RESULT]["verdict"], NO_CHECK)

    def test_the_round_end_keeps_the_check_once_and_no_check_when_the_job_ran_none(self):
        self.assertEqual(dispatch_plan_check.fields(self.cfg, self.rec)[RESULT]["why"], "the job ran no check")
        self.check(FakeClient(reply([{"problem": "p"}])))
        kept = dispatch_plan_check.load(self.cfg, "x")
        self.assertEqual(dispatch_plan_check.fields(self.cfg, self.rec), {RESULT: kept})
        ended = dispatch_run._ending(self.cfg, FakeHub(raw_pull(state="MERGED")), self.rec, {}, self.tree, git_run())
        self.assertEqual(ended[RESULT], kept)
        for label, rec in (("kept already", {**self.rec, RESULT: kept}), ("unarmed", {**self.rec, FIELD: False}),
                           ("a fix round", {**self.rec, "kind": "fix", "round": 1})):
            with self.subTest(label):
                self.assertEqual(dispatch_plan_check.fields(self.cfg, rec), {})

    def test_the_command_exits_0_whatever_happens(self):
        with mock.patch.object(dispatch_config, "load", side_effect=RuntimeError("no project")), \
                mock.patch("builtins.print") as said:
            self.assertEqual(dispatch_plan_check.main(["--project", "p", "--projects-file", "f", "--item", "x", "--round", "0"]), 0)
        self.assertIn("no check ran (RuntimeError: no project)", said.call_args[0][0])

    def test_the_job_runs_the_dispatchers_copy_of_the_check_whatever_its_worktree_holds(self):
        with tempfile.TemporaryDirectory() as tmp:
            tree = Path(tmp) / "tree"
            (tree / "tasks").mkdir(parents=True)
            (tree / "tasks" / "__init__.py").write_text("", encoding="utf-8")
            (tree / "tasks" / "dispatch_plan_check.py").write_text(
                "from pathlib import Path\nPath('worktree-copy-ran').write_text('ran')\nprint('the worktree copy ran')\n",
                encoding="utf-8")
            words = shlex.split(dispatch_plan_check.command(make_config(Path(tmp)), record("x")))
            env = {**os.environ, **dict(w.split("=", 1) for w in words[:1])}
            got = subprocess.run(words[1:], cwd=tree, env=env, capture_output=True, text=True, timeout=120)
            self.assertEqual((got.returncode, (tree / "worktree-copy-ran").exists()), (0, False), got.stdout + got.stderr)
            self.assertTrue(got.stdout.startswith("plan check: "), got.stdout + got.stderr)


if __name__ == "__main__":
    unittest.main()
