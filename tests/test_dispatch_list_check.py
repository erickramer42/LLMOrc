"""The second read after a list's fix round (dispatch.one_list, ADR-0215): only the fix commits, each blocker fixed or not."""

import clean_env  # noqa: F401  # isort: skip
import json
import sys
import tempfile
import unittest
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from tasks import dispatch_hand_read, dispatch_list_check, dispatch_one_list, dispatch_state  # noqa: E402
from tasks.dispatch_config import PreRead  # noqa: E402
from tests.dispatch_fakes import make_config  # noqa: E402
from tests.test_dispatch_preread import FakeClient, git_run  # noqa: E402

OLD, NEW = "a" * 40, "c" * 40
B1 = {"file": "src/a.py", "line": 3, "readers": ["pre-read (alpha)"], "problem": "x is never read.", "fix": "Read x.", "severity": "blocker"}
B2 = {**B1, "line": 7, "problem": "y leaks.", "fix": "Close y."}


def said(blockers=None, findings=None, cost=0.2) -> dict:
    body = {"findings": findings or []}
    if blockers is not None:
        body["blockers"] = blockers
    return {"type": "result", "subtype": "success", "is_error": False, "total_cost_usd": cost, "result": json.dumps(body)}


def found(line=5, severity="blocker", problem="z is wrong now."):
    return {"file": "src/a.py", "line": line, "problem": problem, "fix": "Fix z.", "severity": severity}


class Base(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name)
        self.tree = self.root / "trees" / "x"
        (self.tree / "src").mkdir(parents=True)
        (self.tree / "src" / "a.py").write_text("".join(f"line {i}\n" for i in range(1, 21)), encoding="utf-8")
        self.cfg = self.config()

    def tearDown(self):
        self._tmp.cleanup()

    def config(self, **kw):
        kw.setdefault("one_list", True)
        return make_config(self.root, trunk="dev", pre_read=PreRead(model="alpha"), **kw)

    def listed(self, round_=True, blockers=(B1, B2)):
        dispatch_hand_read._write(dispatch_one_list.sent_path(self.cfg, 7, OLD),
                                  {"pr": 7, "head": OLD, "by": dispatch_one_list.BY, "round": round_, "blockers": list(blockers)})

    def round(self, **kw) -> dict:
        rec = dispatch_state.new_record("x", "fix", "add the thing", "beta", "high", False, None, 2)
        rec.update({"pr": 7, "head": NEW, "list_head": OLD, "started_by": dispatch_one_list.BY, **kw})
        return rec


class Taken(Base):
    def test_only_a_round_that_took_a_lists_blockers_is_read_again(self):
        self.listed()
        cases = [
            ("a round started from the list", {}, self.cfg, [B1, B2]),
            ("a round with no list head", {"list_head": None}, self.cfg, []),
            ("a task round", {"kind": "task"}, self.cfg, []),
            ("the key off", {}, self.config(one_list=False), []),
        ]
        for name, kw, cfg, want in cases:
            with self.subTest(name):
                self.assertEqual(want, dispatch_list_check.taken(cfg, self.round(**kw)))
        self.listed(round_=False)
        self.assertEqual([], dispatch_list_check.taken(self.cfg, self.round()), "a told list started no round")

    def test_no_blocker_no_round_and_no_second_read(self):
        self.listed(blockers=())
        client = FakeClient(said([]))
        self.assertEqual({}, dispatch_list_check.fields(self.cfg, self.round(), {"state": "draft", "head": NEW}, self.tree, git_run(NEW), client))
        self.assertEqual([], client.calls)


class Read(Base):
    def read(self, client, head=NEW, run=None):
        return dispatch_list_check.read(self.cfg, self.round(), [B1, B2], head, self.tree, run or git_run(NEW), client)

    def test_each_blocker_fixed_or_open_and_what_the_fix_broke(self):
        fixed = [{"id": "B1", "fixed": True, "why": "read now"}, {"id": "b2", "fixed": True, "why": "closed"}]
        cases = [
            ("both fixed", said(fixed), "passed", [], 0, 0),
            ("one not fixed", said([fixed[0], {"id": "B2", "fixed": False, "why": "y still leaks"}]), "open", ["B2"], 0, 0),
            ("one not answered", said([fixed[0]]), "open", ["B2"], 0, 0),
            ("fixed as a string is no answer", said([fixed[0], {"id": "B2", "fixed": "yes"}]), "open", ["B2"], 0, 0),
            ("the fix brings in a blocker", said(fixed, [found()]), "open", [], 1, 0),
            ("the fix brings in a concern", said(fixed, [found(severity="concern")]), "passed", [], 0, 1),
        ]
        for name, answer, state, still, broke, concerns in cases:
            with self.subTest(name):
                got = self.read(FakeClient(answer))
                self.assertEqual((state, still, broke, concerns),
                                 (got["state"], [b["id"] for b in got["open"]], len(got["broke"]), len(got["concerns"])))
        got = self.read(FakeClient(said([fixed[0]])))
        self.assertEqual("the read did not answer it", got["open"][0]["why"])

    def test_the_read_has_the_fix_commits_and_the_blockers_only(self):
        client, run = FakeClient(said([])), git_run(NEW, "diff --git a/src/a.py b/src/a.py\n+fixed = 1\n")
        self.read(client, run=run)
        self.assertIn(["git", "-C", str(self.tree), "diff", "--no-color", f"{OLD}..HEAD"], run.calls)
        prompt = client.calls[0][1]
        self.assertIn("B1. src/a.py:3: x is never read. Fix: Read x.\nB2. src/a.py:7: y leaks.", prompt)
        self.assertIn("+fixed = 1", prompt)

    def test_a_read_that_cannot_run_fails_and_a_round_with_no_fix_commit_leaves_all_open(self):
        cases = [
            ("the client fails", FakeClient(OSError("gone")), NEW, git_run(NEW), "failed"),
            ("no blockers list", FakeClient(said(None)), NEW, git_run(NEW), "failed"),
            ("the tree is elsewhere", FakeClient(said([])), NEW, git_run(OLD), "skipped"),
            ("no fix commit", FakeClient(said([])), OLD, git_run(OLD), "open"),
        ]
        for name, client, head, run, state in cases:
            with self.subTest(name):
                got = self.read(client, head, run)
                self.assertEqual(state, got["state"])
        self.assertEqual(["B1", "B2"], [b["id"] for b in self.read(FakeClient(said([])), OLD, git_run(OLD))["open"]])

    def test_fields_reads_at_the_rounds_end_once(self):
        self.listed()
        client = FakeClient(said([{"id": "B1", "fixed": True}, {"id": "B2", "fixed": True}]))
        changes = {"state": "draft", "head": NEW}
        got = dispatch_list_check.fields(self.cfg, self.round(), changes, self.tree, git_run(NEW), client)
        self.assertEqual("passed", got[dispatch_list_check.KEY]["state"])
        for name, rec, ch in (("a closed pull request", self.round(), {"state": "merged", "head": NEW}),
                              ("a round read already", self.round(list_check={"state": "passed"}), changes)):
            with self.subTest(name):
                self.assertEqual({}, dispatch_list_check.fields(self.cfg, rec, ch, self.tree, git_run(NEW), client))
        self.assertEqual(1, len(client.calls))


class HoldAndTell(Base):
    def test_an_open_blocker_holds_the_arm_and_is_told_and_a_concern_holds_nothing(self):
        open_ = {"head": NEW, "state": "open", "note": "open: 1 of 2", "open": [{"file": "src/a.py", "line": 7, "why": "leaks"}],
                 "broke": [], "concerns": []}
        cases = [
            ("an open blocker at the head", open_, NEW, True, True),
            ("an open blocker at an older head", open_, OLD, False, True),
            ("passed", {**open_, "state": "passed", "open": []}, NEW, False, False),
            ("passed with a concern", {**open_, "state": "passed", "open": [], "concerns": [found(severity="concern")]}, NEW, False, True),
            ("failed", {**open_, "state": "failed", "open": []}, NEW, False, True),
        ]
        for name, got, head, holds, tells in cases:
            with self.subTest(name):
                rec = self.round(list_check=got)
                told: list = []
                self.assertEqual(holds, bool(dispatch_list_check.held(rec, head)))
                self.assertEqual(tells, bool(dispatch_list_check.tell(rec, lambda key, text, told=told: told.append((key, text)))))
                self.assertEqual(int(tells), len(told))
        line = dispatch_list_check.tell(self.round(list_check=open_), lambda key, text: None)
        self.assertIn("src/a.py:7 not fixed: leaks", line)
        self.assertIsNone(dispatch_list_check.held(self.round(), NEW))


if __name__ == "__main__":
    unittest.main()
