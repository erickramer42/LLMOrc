"""The pre-read before a job's first push: off, blockers given once, a failed read, and the skip only on the same diff."""

import clean_env  # noqa: F401  # isort: skip
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from tasks import (  # noqa: E402
    dispatch_config,
    dispatch_env,
    dispatch_preread,
    dispatch_push_guard,
    dispatch_push_read,
    dispatch_state,
    job_guard,
)
from tasks.dispatch_config import DispatchError, PreRead  # noqa: E402
from tests.dispatch_fakes import completed, make_config  # noqa: E402
from tests.test_dispatch_preread import HEAD, FakeClient, answer, finding, git_run  # noqa: E402

JOB = {job_guard.SCRATCH_ENV: "scratch"}
DIFF = "diff --git a/src/a.py b/src/a.py\n+x = 1\n"
ZERO = "0" * 40


def blocker(**kw) -> dict:
    return {**finding(**kw), "severity": "blocker"}


def concern(**kw) -> dict:
    return {**finding(**kw), "severity": "concern"}


class Base(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name)
        self.tree = self.root / "trees" / "x"
        (self.tree / "src").mkdir(parents=True)
        (self.tree / "src" / "a.py").write_text("".join(f"line {i}\n" for i in range(1, 21)), encoding="utf-8")
        self.cfg = make_config(self.root, trunk="dev", one_list=True,
                               pre_read=PreRead(model="fable", max_cost_usd=1.5, timeout_min=4, before_push=True))
        self.rec = dispatch_state.new_record("x", "task", "add the thing", "sonnet", "high", False, None)
        self.rec.update(worktree=str(self.tree))
        dispatch_state.write(self.cfg.state_dir, self.rec)

    def tearDown(self):
        self._tmp.cleanup()

    def gate(self, client, env=JOB, diff=DIFF):
        return dispatch_push_read.gate(self.cfg, "x", 0, HEAD, self.tree, git_run(diff=diff), client, env)


class Off(Base):
    def test_the_setting_is_off_by_default_and_a_bool(self):
        self.assertFalse(dispatch_config._pre_read({}, "demo").before_push)
        self.assertTrue(dispatch_config._pre_read({"before_push": True}, "demo").before_push)
        with self.assertRaises(DispatchError):
            dispatch_config._pre_read({"before_push": "yes"}, "demo")

    def test_only_a_non_safety_tasks_own_round_gets_the_gate_and_off_leaves_the_guard_as_it_was(self):
        def git(*a, **k):
            return completed(str(self.root / "hooks") if "--git-path" in a[0] else "")
        off = self.cfg._replace(pre_read=PreRead())
        for name, cfg, rec, want in (("on", self.cfg, self.rec, True), ("off", off, self.rec, False),
                                     ("pre_read off", self.cfg._replace(pre_read=PreRead(on=False, before_push=True)), self.rec, False),
                                     ("safety", self.cfg, {**self.rec, "safety": True}, False),
                                     ("fix round", self.cfg, {**self.rec, "kind": "fix"}, False),
                                     ("report", self.cfg, {**self.rec, "report": True}, False)):
            with self.subTest(name):
                files = dispatch_env.build(cfg, rec, git)
                guard = (files.hooks / "pre-push").read_text(encoding="utf-8")
                self.assertEqual((files.hooks / dispatch_push_guard.PRE_READ_GATE).is_file(), want)
                self.assertEqual(dispatch_push_guard.PRE_READ_GATE in guard, want)
                if not want:
                    self.assertEqual(guard, dispatch_push_guard.guard_text(
                        rec["branch"] if not rec.get("report") else "", self.root / "hooks", files.hooks / dispatch_push_guard.GATE,
                        files.hooks / dispatch_push_guard.TABLE_GATE, (dispatch_env.records_dir().resolve(), cfg.project),
                        files.hooks / dispatch_push_guard.BASE))
        dispatch_push_read._keep(self.cfg, "x", {"round": 0, "cost": 0.5})
        self.assertEqual(dispatch_push_read.fields(off, self.rec), {})


class Blockers(Base):
    def test_the_blockers_are_given_once_and_the_round_keeps_the_read(self):
        client = FakeClient(answer([blocker(), concern(line=5)]))
        code, said = self.gate(client)
        self.assertEqual(code, dispatch_push_read.GAVE)
        self.assertIn("names 1 blocker(s). This push is refused once", said)
        self.assertIn("1. src/a.py:3:", said)
        self.assertNotIn("src/a.py:5", said)
        self.assertTrue(client.calls[0][1].startswith(f"You read the committed diff of branch dispatch/x at {HEAD} before"))
        kept = dispatch_push_read.load(self.cfg, "x")
        self.assertEqual((kept["given"], kept["round"], kept["diff_sha"], kept["state"]),
                         (True, 0, dispatch_push_read.diff_sha(DIFF), dispatch_preread.FINDINGS))
        again = FakeClient(answer([blocker()]))
        self.assertEqual(self.gate(again, diff=DIFF + "+y = 2\n")[0], 0)
        self.assertEqual(again.calls, [])
        self.assertEqual(dispatch_push_read.fields(self.cfg, self.rec), {"push_read": kept})
        self.assertEqual(dispatch_push_read.fields(self.cfg, {**self.rec, "push_read": kept}), {})
        self.assertEqual(dispatch_push_read.fields(self.cfg, {**self.rec, "round": 1}), {})
        self.assertEqual(dispatch_preread.line({"push_read": kept}), ", read before push findings 2 $0.37")


class PushGoes(Base):
    def test_a_failed_late_or_empty_read_lets_the_push_go_and_is_kept(self):
        for name, obj, env, state in (("failed", ValueError("no answer"), JOB, dispatch_preread.FAILED),
                                      ("late", subprocess.TimeoutExpired("agent", 240), JOB, dispatch_preread.FAILED),
                                      ("empty", answer([]), JOB, dispatch_preread.CLEAN),
                                      ("concerns only", answer([concern()]), JOB, dispatch_preread.FINDINGS),
                                      ("the runner's push", answer([blocker()]), {}, None)):
            with self.subTest(name):
                dispatch_push_read.path(self.cfg, "x").unlink(missing_ok=True)
                client = FakeClient(obj)
                code, said = self.gate(client, env)
                kept = dispatch_push_read.load(self.cfg, "x")
                self.assertEqual(code, 0)
                self.assertEqual(None if kept is None else (kept["state"], kept["given"]), state and (state, False))
                self.assertEqual(len(client.calls), 1 if state else 0)
                if state:
                    self.assertTrue(said.endswith("the push goes on"), said)
                if name == "late":
                    self.assertIn("timed out", kept["note"])

    def test_the_gate_refuses_only_on_given_blockers_and_never_a_push_origin_holds(self):
        stub = self.root / "stub"
        marker = self.root / "called"
        stub.write_text(f'#!/bin/sh\necho x >> {marker.as_posix()}\nexit "$STUB"\n', encoding="utf-8", newline="\n")
        stub.chmod(0o755)
        gate = self.root / "gate.sh"
        gate.write_text(dispatch_push_read.script(self.cfg, self.rec, python=str(stub)), encoding="utf-8", newline="\n")
        for name, code, remote, want, called in (("blockers", dispatch_push_read.GAVE, ZERO, 1, True),
                                                 ("no blocker", 0, ZERO, 0, True), ("a crash", 1, ZERO, 0, True),
                                                 ("origin holds the branch", dispatch_push_read.GAVE, "c" * 40, 0, False)):
            with self.subTest(name):
                marker.unlink(missing_ok=True)
                out = subprocess.run(["sh", gate.as_posix(), HEAD, remote], capture_output=True, text=True, timeout=60,
                                     env={**os.environ, "STUB": str(code)})
                self.assertEqual((out.returncode, marker.is_file()), (want, called), out.stderr)


class PushedHead(Base):
    def test_the_read_at_the_pushed_head_is_skipped_only_on_a_byte_identical_diff_of_a_read_that_ran(self):
        same = dispatch_push_read.diff_sha(DIFF)
        for name, before, diff, skipped in (
                ("clean, same diff", {"state": "clean", "diff_sha": same, "head": HEAD}, DIFF, True),
                ("findings, same diff", {"state": "findings", "diff_sha": same, "head": HEAD}, DIFF, True),
                ("one byte more", {"state": "clean", "diff_sha": same, "head": HEAD}, DIFF + " ", False),
                ("blockers fixed", {"state": "findings", "diff_sha": same, "head": HEAD}, DIFF + "+y = 2\n", False),
                ("failed read", {"state": "failed", "diff_sha": same, "head": HEAD}, DIFF, False),
                ("none", None, DIFF, False)):
            with self.subTest(name):
                client = FakeClient(answer([]))
                got = dispatch_preread.read(self.cfg, self.rec, 7, HEAD, self.tree, git_run(diff=diff), client, before=before)
                self.assertEqual((got["state"] == dispatch_preread.SKIPPED, len(client.calls)), (skipped, 0 if skipped else 1))
                self.assertEqual(got["cost"], 0.0 if skipped else 0.37)
                self.assertNotIn("diff_sha", got)


if __name__ == "__main__":
    unittest.main()
