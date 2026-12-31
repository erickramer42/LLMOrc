"""One review list per head and the one fix round started from it (dispatch.one_list)."""

import clean_env  # noqa: F401  # isort: skip
import sys
import tempfile
import unittest
from datetime import datetime, timedelta
from pathlib import Path
from unittest import mock

REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from tasks import (  # noqa: E402
    dispatch,
    dispatch_cause,
    dispatch_config,
    dispatch_hand_read,
    dispatch_one_list,
    dispatch_safety_read,
    dispatch_state,
)
from tasks.dispatch_config import DispatchError, HandRead, PreRead, SafetyRead  # noqa: E402
from tests.dispatch_fakes import make_config  # noqa: E402

HEAD, OLD = "b" * 40, "a" * 40
SOON = datetime.now().astimezone() + timedelta(hours=3)


def pre(findings, head=HEAD, state="findings", at=None) -> dict:
    return {"model": "alpha", "pr": 7, "head": head, "state": state, "findings": findings, "at": at or dispatch_state.stamp()}


def pf(file="src/a.py", line=3, problem="x is never read.", fix="Read x."):
    return {"file": file, "line": line, "problem": problem, "fix": fix}


def hf(file="src/a.py", line=3, claim="x is dead.", fix="Drop x.", severity="serious"):
    return {"file": file, "line": line, "claim": claim, "fix": fix, "severity": severity}


class Base(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name)
        self.cfg = self.config()
        self.sent, self.told = [], []

    def tearDown(self):
        self._tmp.cleanup()

    def config(self, **kw):
        kw.setdefault("one_list", True)
        return make_config(self.root, trunk="dev", pre_read=PreRead(model="alpha"), hand_read=HandRead(), safety_read=SafetyRead(), **kw)

    def job(self, state="draft", **kw) -> dict:
        rec = dispatch_state.new_record("x", "task", "add the thing", "beta", "high", False, None)
        rec.update({"state": state, "pr": 7, "head": HEAD, "ended": dispatch_state.stamp(), **kw})
        dispatch_state.write(self.cfg.state_dir, rec)
        return rec

    def hand(self, **kw):
        dispatch_hand_read._write(dispatch_hand_read.read_path(self.cfg, 7, HEAD),
                                  {"pr": 7, "head": HEAD, "model": "beta", "at": dispatch_state.stamp(), **kw})

    def coordinator(self, findings):
        dispatch_hand_read._write(dispatch_hand_read.coordinator_path(self.cfg, 7, HEAD), {"pr": 7, "head": HEAD, "findings": findings})

    def fix(self, text):
        self.sent.append(text)
        return "fix round started"

    def tell(self, key, text):
        self.told.append((key, text))
        return "told"

    def post(self, rec, head_now=lambda: HEAD, now=None, cfg=None):
        return dispatch_one_list.post(cfg or self.cfg, rec, self.fix, self.tell, head_now, now)


class OneRound(Base):
    def test_two_readers_make_one_round_with_one_list(self):
        rec = self.job(pre_read=pre([pf(), pf("src/b.py", 9, "y leaks.", "Close y.")]))
        self.coordinator([hf(), hf("src/c.py", 2, "z is wrong.", "Fix z.", "minor")])
        said = self.post(rec)
        self.assertEqual("fix round started; 1 concern(s) filed as follow-ups", said)
        self.assertEqual(1, len(self.sent))
        note = self.sent[0]
        self.assertIn("2 blocker(s), from coordinator, pre-read (alpha)", note)
        self.assertEqual(1, note.count("src/a.py:3"))
        self.assertIn("src/a.py:3 (coordinator, pre-read (alpha)): x is dead. / x is never read. Fix: Drop x. / Read x.", note)
        self.assertIn("src/b.py:9 (pre-read (alpha))", note)
        self.assertNotIn("src/c.py", note, "a concern is no part of the round")
        self.assertLess(note.index("src/a.py:3"), note.index("src/b.py:9"))
        self.assertEqual([("dispatch:x:0:read-concerns:bbbbbbb", "#7 at bbbbbbb: 1 concern(s), filed as follow-ups (no fix round, "
                                                                 "no hold): src/c.py:2 z is wrong.")], self.told)
        kept = dispatch_one_list.sent(self.cfg, 7, HEAD)
        self.assertEqual(([2, 1], True), ([len(kept["blockers"]), len(kept["concerns"])], kept["round"]))
        self.assertIsNone(self.post(rec), "the list at a head is sent once")
        self.assertEqual((1, 1), (len(self.sent), len(self.told)))

    def test_a_sealed_headless_read_goes_into_the_round_but_not_into_a_persons_view(self):
        rec = self.job(pre_read=pre([pf()]))
        self.hand(state="done", findings=[hf("src/h.py", 5, "h is wrong.", "Fix h.")])
        listing = dispatch_one_list.gather(self.cfg, rec, 7, HEAD)
        self.assertEqual({"pre-read (alpha)", "headless read (beta)"}, set(listing.readers))
        view = dispatch_one_list.gather(self.cfg, rec, 7, HEAD, sealed=False)
        self.assertEqual((["pre-read (alpha)"], [dispatch_one_list.SEALED]), (view.readers, view.notes))
        self.assertEqual("fix round started", self.post(rec))
        self.assertIn("src/h.py:5 (headless read (beta)): h is wrong.", self.sent[0])
        self.coordinator([])
        view = dispatch_one_list.gather(self.cfg, rec, 7, HEAD, sealed=False)
        self.assertEqual(({"pre-read (alpha)", "headless read (beta)"}, []), (set(view.readers), view.notes))

    def test_each_readers_severity_is_a_blocker_or_a_concern(self):
        cases = [
            ("a hand read's serious finding", "hand", hf(severity="serious"), "blocker"),
            ("a hand read's minor finding", "hand", hf(severity="minor"), "concern"),
            ("a pre-read's blocker", "pre", {**pf(), "severity": "blocker"}, "blocker"),
            ("a pre-read's concern", "pre", {**pf(), "severity": "concern"}, "concern"),
            ("a pre-read from before the severity", "pre", pf(), "blocker"),
            ("a pre-read's word the list does not know", "pre", {**pf(), "severity": "minor"}, "blocker"),
            ("a cold read's finding", "cold", pf(), "blocker"),
            ("a cold read's finding marked a concern", "cold", {**pf(), "severity": "concern"}, "blocker"),
        ]
        for name, kind, found, want in cases:
            with self.subTest(name), tempfile.TemporaryDirectory() as tmp:
                self.root = Path(tmp)
                self.cfg = self.config()
                rec = self.job(pre_read=pre([found]) if kind == "pre" else None)
                if kind == "hand":
                    self.coordinator([found])
                elif kind == "cold":
                    dispatch_hand_read._write(dispatch_safety_read.findings_path(self.cfg, 7, HEAD),
                                              {"pr": 7, "head": HEAD, "state": "done", "model": "gamma", "findings": [found]})
                got = dispatch_one_list.gather(self.cfg, rec, 7, HEAD).entries
                self.assertEqual([want], [g["severity"] for g in got])
        both = dispatch_one_list.merged(dispatch_one_list._items("c", [hf(severity="minor")], "claim", True)
                                        + dispatch_one_list._items("p", [pf()], "problem"))
        self.assertEqual([("blocker", ["c", "p"])], [(e["severity"], e["readers"]) for e in both], "a place one reader blocks is a blocker")

    def test_a_list_of_concerns_alone_starts_no_round_and_no_second_read(self):
        rec = self.job(pre_read=pre([{**pf(), "severity": "concern"}]))
        self.coordinator([hf("src/c.py", 2, "z is odd.", "Name z.", "minor")])
        said = self.post(rec)
        self.assertEqual("no blocker at bbbbbbb, so no fix round and no second read; 2 concern(s) filed as follow-ups", said)
        self.assertEqual([], self.sent)
        self.assertIn("src/c.py:2 z is odd. | src/a.py:3 x is never read.", self.told[0][1])
        kept = dispatch_one_list.sent(self.cfg, 7, HEAD)
        self.assertEqual((dispatch_one_list.CONCERNS_BY, False, []), (kept["by"], kept["round"], kept["blockers"]))
        self.assertIsNone(dispatch_one_list.earlier_round(self.cfg, 7, OLD), "a list of concerns is no round")
        self.assertEqual({}, dispatch_one_list.carried(self.cfg, rec), "a red round carries no concern")
        self.assertIsNone(self.post(rec))

    def test_nothing_is_sent_with_the_key_off_or_no_finding(self):
        rec = self.job(pre_read=pre([pf()]))
        self.assertIsNone(self.post(rec, cfg=self.config(one_list=False)))
        clean = self.job(pre_read=pre([], state="clean"))
        self.assertIsNone(self.post(clean))
        self.assertEqual([], self.sent)

    def test_a_send_that_fails_gives_the_claim_back(self):
        rec = self.job(pre_read=pre([pf()]))
        calls = []

        def broken(text):
            calls.append(text)
            if len(calls) == 1:
                raise DispatchError("the cap is full")
            return "started"
        said = dispatch_one_list.post(self.cfg, rec, broken, self.tell, lambda: HEAD)
        self.assertEqual("not posted: the cap is full", said)
        self.assertEqual("started", dispatch_one_list.post(self.cfg, rec, broken, self.tell, lambda: HEAD))

    @staticmethod
    def breaks_once(boom):
        calls = []

        def broken(text, *more):
            calls.append(text)
            if len(calls) == 1:
                raise boom
            return "started"
        return broken

    def test_an_exception_of_any_kind_from_the_send_gives_the_claim_back(self):
        for boom in (KeyError("round"), KeyboardInterrupt(), RuntimeError("odd")):
            for safety in (False, True):
                with self.subTest(boom=type(boom).__name__, safety=safety):
                    rec = self.job(pre_read=pre([pf()]), safety=safety)
                    dispatch_one_list.sent_path(self.cfg, rec["pr"], HEAD).unlink(missing_ok=True)
                    broken = self.breaks_once(boom)
                    with self.assertRaises(type(boom)):
                        dispatch_one_list.post(self.cfg, rec, broken, broken, lambda: HEAD)
                    self.assertFalse(dispatch_one_list.sent(self.cfg, rec["pr"], HEAD))
                    self.assertEqual("started", dispatch_one_list.post(self.cfg, rec, broken, broken, lambda: HEAD))


class ReadsDue(Base):
    def test_a_read_holds_the_round_only_until_it_ends_fails_or_times_out(self):
        rec = self.job(pre_read=pre([pf()]))
        cases = [
            ("a live headless read holds it", dict(state="running", pid=4242), True, None, "the headless hand read"),
            ("a running read whose process is gone does not", dict(state="running", pid=4242), False, None, ""),
            ("a failed read does not", dict(state="failed"), True, None, ""),
            ("a skipped read does not", dict(state="skipped"), True, None, ""),
            ("a read past its time limit does not", dict(state="running", pid=4242), True, SOON, ""),
        ]
        for name, read, alive, now, holds in cases:
            with self.subTest(name), tempfile.TemporaryDirectory() as tmp:
                self.root = Path(tmp)
                self.cfg = self.config()
                rec = self.job(pre_read=pre([pf()]))
                self.hand(**read)
                self.sent.clear()
                with mock.patch.object(dispatch_state, "alive_pid", return_value=alive):
                    said = self.post(rec, now=now)
                if holds:
                    self.assertIn(holds, said)
                    self.assertEqual([], self.sent)
                else:
                    self.assertEqual("fix round started", said)
                    self.assertEqual(1, len(self.sent))

    def test_the_pre_read_the_outage_held_and_a_running_cold_read_hold_it_until_their_limits(self):
        for name, where in (("pre-read", "pre"), ("cold read", "cold")):
            with self.subTest(name), tempfile.TemporaryDirectory() as tmp:
                self.root = Path(tmp)
                self.cfg = self.config()
                if where == "pre":
                    rec = self.job(pre_read=pre([], state="unavailable"))
                    self.coordinator([hf()])
                else:
                    rec = self.job(pre_read=pre([pf()]))
                    dispatch_hand_read._write(dispatch_safety_read.findings_path(self.cfg, 7, HEAD),
                                              {"pr": 7, "head": HEAD, "state": "running", "at": dispatch_state.stamp(), "pid": 1})
                self.sent.clear()
                self.assertIn("waits for", self.post(rec))
                self.assertEqual([], self.sent)
                self.assertEqual("fix round started", self.post(rec, now=SOON))

    def test_a_read_of_an_older_head_is_not_in_the_list(self):
        rec = self.job(pre_read=pre([pf()], head=OLD))
        self.assertEqual([], dispatch_one_list.gather(self.cfg, rec, 7, HEAD).entries)


class HeadMoves(Base):
    def test_a_head_that_moved_gets_no_round_and_the_new_head_its_own(self):
        rec = self.job(pre_read=pre([pf()]))
        said = self.post(rec, head_now=lambda: OLD)
        self.assertIn("moved on to aaaaaaa", said)
        self.assertEqual([], self.sent)
        self.assertEqual({}, dispatch_one_list.sent(self.cfg, 7, HEAD), "a list not sent is not claimed")
        new = self.job(head=OLD, round=2, pre_read=pre([pf("src/n.py", 1, "n is wrong.", "Fix n.")], head=OLD))
        self.assertEqual("fix round started", self.post(new, head_now=lambda: OLD))
        self.assertIn("src/n.py:1", self.sent[0])
        self.assertNotIn("src/a.py", self.sent[0])

    def test_one_round_per_pull_request_from_its_reads(self):
        cases = [
            ("a round started from it", dict(by=dispatch_one_list.BY, round=True, findings=1), False),
            ("a red round carried it", dict(by="red CI", round=True, findings=1), False),
            ("a list record from before the mark", dict(by=dispatch_one_list.BY, findings=2), False),
            ("concerns alone", dict(by=dispatch_one_list.CONCERNS_BY, round=False, findings=1), True),
            ("a safety list told", dict(by=dispatch_one_list.BY, round=False, findings=1), True),
        ]
        for name, earlier, rounds in cases:
            with self.subTest(name), tempfile.TemporaryDirectory() as tmp:
                self.root = Path(tmp)
                self.cfg = self.config()
                self.sent.clear()
                self.told.clear()
                dispatch_hand_read._write(dispatch_one_list.sent_path(self.cfg, 7, OLD), {"pr": 7, "head": OLD, **earlier})
                rec = self.job(pre_read=pre([pf()]))
                said = self.post(rec)
                if rounds:
                    self.assertEqual(("fix round started", 1, []), (said, len(self.sent), self.told))
                else:
                    self.assertEqual(("told", []), (said, self.sent))
                    self.assertIn("had its one fix round from its reads at aaaaaaa, so no second one starts", self.told[0][1])
                    self.assertFalse(dispatch_one_list.sent(self.cfg, 7, HEAD)["round"])
                    self.assertEqual({}, dispatch_one_list.carried(self.cfg, rec))

    def test_a_head_that_cannot_be_read_is_not_posted(self):
        rec = self.job(pre_read=pre([pf()]))

        def broken():
            raise OSError("offline")
        self.assertIn("could not be read", self.post(rec, head_now=broken))
        self.assertEqual([], self.sent)


class SafetyPull(Base):
    def test_a_safety_pull_request_gets_one_line_and_no_round(self):
        rec = self.job(safety=True, pre_read=pre([pf()]))
        self.coordinator([hf("src/s.py", 4, "s is wrong.", "Fix s.")])
        said = self.post(rec)
        self.assertEqual("told", said)
        self.assertEqual([], self.sent)
        self.assertEqual(1, len(self.told))
        self.assertIn("a safety pull request, so no fix round starts", self.told[0][1])
        self.assertIn("src/s.py:4", self.told[0][1])
        self.assertIsNone(self.post(rec))
        self.assertEqual(1, len(self.told))

    def test_a_safety_pull_requests_list_told_before_the_mark_is_no_round(self):
        cases = [
            ("its list told before the mark", dispatch_one_list.BY, True),
            ("a red round that carried its list before the mark", "red CI", False),
        ]
        for name, by, carries in cases:
            with self.subTest(name), tempfile.TemporaryDirectory() as tmp:
                self.root = Path(tmp)
                self.cfg = self.config()
                dispatch_hand_read._write(dispatch_one_list.sent_path(self.cfg, 7, OLD), {"pr": 7, "head": OLD, "by": by, "findings": 1})
                self.assertEqual(carries, "read_list" in dispatch_one_list.carried(self.cfg, self.job(safety=True, pre_read=pre([pf()]))))
                self.assertEqual({}, dispatch_one_list.carried(self.cfg, self.job(pre_read=pre([pf()]))), "on another pull request it is a round")


class CarriedList(Base):
    def test_a_red_round_carries_the_list_as_it_stands_and_no_second_round_follows(self):
        rec = self.job(pre_read=pre([pf()]))
        self.hand(state="running", pid=4242)
        with mock.patch.object(dispatch_state, "alive_pid", return_value=True):
            carried = dispatch_one_list.carried(self.cfg, rec)
            self.assertIn("Not read yet: the headless hand read", carried["read_list"])
        self.assertIn("src/a.py:3", carried["read_list"])
        self.assertEqual({}, dispatch_one_list.carried(self.config(one_list=False), rec))
        self.assertEqual({}, dispatch_one_list.carried(self.cfg, self.job(pre_read=pre([], state="clean"))))
        dispatch_one_list.keep_carried(self.cfg, rec, "red CI")
        self.assertEqual("red CI", dispatch_one_list.sent(self.cfg, 7, HEAD)["by"])
        self.assertIsNone(self.post(rec), "the head's list went with the red round")
        self.assertEqual([], self.sent)

    def test_a_round_that_takes_the_list_keeps_the_head_it_was_read_at(self):
        rec = self.job()
        cases = [
            ("a carried list", self.cfg, {"read_list": "n"}, {}, {"read_list": "n", "list_head": HEAD}),
            ("a round started by read-list", self.cfg, {}, {"started_by": dispatch_one_list.BY}, {"list_head": HEAD}),
            ("a round on another note", self.cfg, {}, {"started_by": "pre-read"}, {}),
            ("the key off", self.config(one_list=False), {}, {"started_by": dispatch_one_list.BY}, {}),
        ]
        for name, cfg, listed, scope, want in cases:
            with self.subTest(name):
                self.assertEqual(want, dispatch_one_list.taking(cfg, rec, listed, scope))

    def test_the_cause_of_a_list_round(self):
        self.assertEqual(dispatch_cause.LIST, dispatch_cause.BY_STARTER[dispatch_cause.LIST_BY])
        self.assertIn(dispatch_cause.LIST, dispatch_cause.CAUSES)


class Sweep(Base):
    def test_only_a_round_that_ended_a_while_ago_is_swept(self):
        self.job(pre_read=pre([pf()]))
        asked = []
        said = []
        dispatch_one_list.sweep(self.cfg, said.append, lambda n: asked.append(n) or "sent")
        self.assertEqual([], asked, "a round that ended now is its own runner's")
        dispatch_one_list.sweep(self.cfg, said.append, lambda n: asked.append(n) or "sent", now=datetime.now().astimezone() + timedelta(minutes=10))
        self.assertEqual([7], asked)
        self.assertEqual(["x #7: sent"], said)
        dispatch_one_list.sweep(self.config(one_list=False), said.append, lambda n: asked.append(n), now=SOON)
        self.assertEqual([7], asked)


class Command(Base):
    def test_the_list_is_shown_with_readers_waits_and_what_was_sent(self):
        self.job(pre_read=pre([pf()]))
        self.coordinator([hf()])
        self.hand(state="running", pid=4242)
        out = []
        with mock.patch.object(dispatch_state, "alive_pid", return_value=True):
            self.assertEqual(0, dispatch_one_list.command(self.cfg, 7, None, out.append))
        text = "\n".join(out)
        self.assertIn("#7 at bbbbbbb: 1 blocker(s), 0 concern(s) from coordinator, pre-read (alpha)", text)
        self.assertIn("  blockers:\n    1. src/a.py:3 (coordinator, pre-read (alpha)): x is dead.", text)
        self.assertNotIn("concerns (", text)
        self.assertIn("waiting for: the headless hand read", text)
        self.assertNotIn("sent ", text)
        self.hand(state="failed")
        rec = dispatch_state.for_pr(dispatch_state.read_all(self.cfg.state_dir), 7)
        self.post(rec)
        out.clear()
        self.assertEqual(0, dispatch_one_list.command(self.cfg, 7, "bbbb", out.append))
        self.assertIn("sent ", "\n".join(out))
        self.assertIn("fix round started", "\n".join(out))

    def test_a_pull_request_without_a_record_or_a_head_that_fits_none_is_refused(self):
        out = []
        self.assertEqual(1, dispatch_one_list.command(self.cfg, 7, None, out.append))
        self.job()
        self.assertEqual(1, dispatch_one_list.command(self.cfg, 7, "ccc", out.append))
        with self.assertRaises(DispatchError):
            dispatch_one_list.command(self.cfg, 0, None, out.append)

    def test_the_action_is_one_the_cli_takes(self):
        self.assertIn("read-list", dispatch.ACTIONS)


class Wiring(Base):
    def test_list_post_sends_through_the_fix_note_with_the_live_head(self):
        self.job(pre_read=pre([pf()]))

        class Hub:
            def __init__(self, head):
                self.head = head

            def view(self, number):
                return {"head": self.head}
        sent = []
        self.assertIn("moved on", dispatch.list_post(self.cfg, 7, print, Hub(OLD), self.tell, tell_fix=sent.append))
        self.assertEqual([], sent)
        self.assertEqual("ok", dispatch.list_post(self.cfg, 7, print, Hub(HEAD), self.tell, tell_fix=lambda t: sent.append(t) or "ok"))
        self.assertEqual(1, len(sent))
        self.assertIsNone(dispatch.list_post(self.config(one_list=False), 7, print, Hub(HEAD), self.tell, tell_fix=sent.append))


class ConfigKey(unittest.TestCase):
    def test_absent_is_off_and_only_a_bool_is_taken(self):
        with tempfile.TemporaryDirectory() as tmp:
            self.assertFalse(make_config(Path(tmp)).one_list)
        for bad in ("yes", 1, None, []):
            with self.subTest(bad), self.assertRaises(DispatchError):
                dispatch_config._one_list({"one_list": bad}, "demo")
        self.assertTrue(dispatch_config._one_list({"one_list": True}, "demo"))
        self.assertFalse(dispatch_config._one_list({}, "demo"))


if __name__ == "__main__":
    unittest.main()
