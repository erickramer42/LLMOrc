"""dispatch.headless_check (M-89, ADR-0210): a clean headless read at a non-safety pull request's head counts as its hand check under the default arm hold; what keeps the hold, the sample, a recorded miss, the reads it needs and what the settle and status say."""

import clean_env  # noqa: F401  # isort: skip
import hashlib
import json
import os
import sys
import tempfile
import unittest
from datetime import datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from tasks import dispatch, dispatch_config, dispatch_end, dispatch_hold, dispatch_settings, dispatch_state, job_guard  # noqa: E402
from tasks import dispatch_hand_read as hr  # noqa: E402
from tasks.dispatch_config import DispatchError, HandRead, HeadlessCheck  # noqa: E402
from tasks.projects import ProjectError  # noqa: E402
from tests.dispatch_fakes import FakeHub, make_config, raw_pull  # noqa: E402
from tests.test_dispatch_hand_read import FakeClient, answer, found, git_run, packet  # noqa: E402

HEAD = "a" * 40
OTHER = "c" * 40
KEY = HeadlessCheck("opus", one_in=5, first=20)
SAMPLED = [n for n in range(1, 200) if int(hashlib.sha256(f"headless-check:{n}".encode()).hexdigest(), 16) % 5 == 0]
PLAIN = [n for n in range(1, 200) if n not in SAMPLED]
READ = {"model": "opus", "effort": "high", "state": "done", "findings": [], "dropped": 0, "cost": 1.0, "secs": 9.0, "note": "no finding"}


class Base(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.root = Path(self._tmp.name)
        self.cfg = make_config(self.root, trunk="dev", arm="hold", hand_read=HandRead(on=True, max_cost_usd=2.0, total_cap_usd=5.0, max_pulls=3),
                               headless_check=KEY)
        self.said = []

    def put(self, pr=PLAIN[0], head=HEAD, **kw) -> dict:
        """A headless read as the reader keeps it."""
        got = {**READ, "pr": pr, "head": head, "item": "x", "at": dispatch_state.stamp(), **kw}
        hr._write(hr.read_path(self.cfg, pr, head), got)
        return got

    def settings_row(self, new, minutes: int) -> None:
        at = (datetime.now().astimezone() + timedelta(minutes=minutes)).isoformat(timespec="seconds")
        dispatch_settings.log_path(self.cfg).parent.mkdir(parents=True, exist_ok=True)
        with open(dispatch_settings.log_path(self.cfg), "a", encoding="utf-8") as out:
            out.write(json.dumps({"at": at, "key": hr.KEY, "new": new}) + "\n")

    def miss(self, pr=PLAIN[1], head=OTHER) -> int:
        """The coordinator's serious finding at a head the headless read finished without it, recorded as a miss."""
        self.put(pr=pr, head=head)
        hr._write(hr.coordinator_path(self.cfg, pr, head), {"pr": pr, "head": head, "findings": [found(severity="minor"), found(line=8)]})
        return hr.miss(self.cfg, pr, head, 2, "it shipped a wrong result", self.said.append)


class Verdict(Base):
    def test_no_key_changes_nothing(self):
        self.cfg = self.cfg._replace(headless_check=None)
        self.put()
        self.assertEqual(hr.hand_check(self.cfg, PLAIN[0], HEAD), hr.Check(hr.OFF))
        self.assertEqual(hr.lines(self.cfg), [])
        self.assertIsNone(dispatch_config.Config._field_defaults["headless_check"])
        self.assertFalse(hr.passes_dir(self.cfg).exists())

    def test_only_a_clean_read_of_the_named_model_at_this_head_passes(self):
        minor = found(severity="minor", claim="A comment is stale.")
        cases = [
            ("clean", {}, HEAD, False, hr.PASS, "clean headless read by opus"),
            ("a minor finding", {"findings": [minor]}, HEAD, False, hr.PASS, "clean headless read"),
            ("a serious finding", {"findings": [minor, found()]}, HEAD, False, hr.HOLD, "1 serious finding(s)"),
            ("a failed read", {"state": "failed", "note": "failed: timeout"}, HEAD, False, hr.HOLD, "is failed, not done"),
            ("a skipped read", {"state": "skipped"}, HEAD, False, hr.HOLD, "is skipped, not done"),
            ("a read still running", {"state": "running"}, HEAD, False, hr.HOLD, "is running, not done"),
            ("a finding dropped", {"dropped": 2}, HEAD, False, hr.HOLD, "dropped 2 finding(s)"),
            ("another model's read", {"model": "fable"}, HEAD, False, hr.HOLD, "is by fable, the key names opus"),
            ("a head that moved", {}, OTHER, False, hr.HOLD, f"no headless read at {OTHER[:7]} yet"),
            ("a safety pull request", {}, HEAD, True, hr.HOLD, "a safety pull request keeps a person's hand check"),
        ]
        for n, (name, kw, head, safety, kind, why) in enumerate(cases):
            with self.subTest(name):
                pr = PLAIN[n]
                self.put(pr=pr, **kw)
                got = hr.hand_check(self.cfg, pr, head, safety)
                self.assertEqual(got.kind, kind)
                self.assertIn(why, got.why)
                self.assertEqual([f["claim"] for f in got.follow_ups], ["A comment is stale."] if name == "a minor finding" else [])

    def test_a_serious_finding_a_person_recorded_at_the_head_holds_a_clean_read_but_a_minor_one_or_another_head_does_not(self):
        self.put()
        for head, findings, kind in [(HEAD, [found(severity="minor")], hr.PASS), (OTHER, [found()], hr.PASS), (HEAD, [found()], hr.HOLD)]:
            hr._write(hr.coordinator_path(self.cfg, PLAIN[0], head), {"pr": PLAIN[0], "head": head, "findings": findings})
            self.assertEqual(hr.hand_check(self.cfg, PLAIN[0], HEAD).kind, kind)

    def test_a_pull_request_with_no_read_holds(self):
        got = hr.hand_check(self.cfg, PLAIN[0], HEAD)
        self.assertEqual((got.kind, got.why), (hr.HOLD, f"no headless read at {HEAD[:7]} yet"))

    def test_a_serious_finding_is_counted_not_named_so_the_seal_holds(self):
        self.put(findings=[found(claim="x is set and never read.")])
        self.assertNotIn("never read", hr.hand_check(self.cfg, PLAIN[0], HEAD).why)


class Sample(Base):
    def test_the_hash_of_the_number_picks_one_in_five_of_the_first_twenty_passes(self):
        self.assertEqual([n for n in range(1, 200) if hr.sampled(n, 5)], SAMPLED)
        for pr in SAMPLED[:3]:
            self.put(pr=pr)
            got = hr.hand_check(self.cfg, pr, HEAD)
            self.assertEqual((got.kind, got.sampled), (hr.HOLD, True))
            self.assertIn("also waits for a person's hand check", got.why)
        for pr in PLAIN[:3]:
            self.put(pr=pr)
            self.assertEqual(hr.hand_check(self.cfg, pr, HEAD).kind, hr.PASS)

    def test_only_the_first_passes_are_counted_and_a_sampled_pull_request_stays_sampled_at_a_later_head(self):
        self.cfg = self.cfg._replace(headless_check=HeadlessCheck("opus", one_in=1, first=2))
        for n, pr in enumerate(PLAIN[:4], 1):
            self.put(pr=pr)
            got = hr.hand_check(self.cfg, pr, HEAD)
            self.assertEqual((n, got.sampled, got.kind), (n, n <= 2, hr.HOLD if n <= 2 else hr.PASS))
        self.put(pr=PLAIN[0], head=OTHER)
        self.assertTrue(hr.hand_check(self.cfg, PLAIN[0], OTHER).sampled)
        self.assertEqual(json.loads((hr.passes_dir(self.cfg) / f"pr-{PLAIN[0]}.json").read_text(encoding="utf-8"))["n"], 1)

    def test_a_pass_keeps_its_follow_ups_and_status_lists_those_of_an_unsampled_pass_only(self):
        minor = found(severity="minor", claim="The docs claim is stale.")
        self.put(pr=PLAIN[0], findings=[minor])
        self.put(pr=SAMPLED[0], findings=[minor])
        for pr in (PLAIN[0], SAMPLED[0]):
            hr.hand_check(self.cfg, pr, HEAD)
        said = "\n".join(hr.lines(self.cfg))
        self.assertIn(f"follow-ups of #{PLAIN[0]}", said)
        self.assertIn("The docs claim is stale.", said)
        self.assertNotIn(f"#{SAMPLED[0]}", said)
        self.assertIn("2 pass(es) counted", said)


class Miss(Base):
    def test_a_recorded_miss_turns_the_effect_off_until_the_key_is_set_again(self):
        self.put(pr=PLAIN[0])
        self.assertEqual(hr.hand_check(self.cfg, PLAIN[0], HEAD).kind, hr.PASS)
        self.assertEqual(self.miss(), 0)
        got = hr.hand_check(self.cfg, PLAIN[0], HEAD)
        self.assertEqual(got.kind, hr.HOLD)
        self.assertIn(f"off since the miss recorded at #{PLAIN[1]}", got.why)
        self.assertIn("headless hand check is OFF", "\n".join(hr.lines(self.cfg)))
        self.settings_row(None, 60)
        self.assertEqual(hr.hand_check(self.cfg, PLAIN[0], HEAD).kind, hr.HOLD)
        self.settings_row({"model": "opus"}, 120)
        self.assertEqual(hr.hand_check(self.cfg, PLAIN[0], HEAD).kind, hr.PASS)
        self.assertNotIn("OFF", "\n".join(hr.lines(self.cfg)))

    def test_a_set_of_another_key_before_the_miss_or_a_hand_edit_does_not_turn_it_on(self):
        self.settings_row({"model": "opus"}, -60)
        self.assertEqual(self.miss(), 0)
        self.put(pr=PLAIN[0])
        self.assertEqual(hr.hand_check(self.cfg, PLAIN[0], HEAD).kind, hr.HOLD)

    def test_the_miss_names_a_serious_finding_of_the_coordinator_a_finished_read_lacks_and_is_kept_once(self):
        self.assertEqual(self.miss(), 0)
        again = hr.miss(self.cfg, PLAIN[1], OTHER, 2, "again", self.said.append)
        self.assertEqual((again, "once only" in self.said[-1]), (1, True))
        self.assertEqual(len(hr.misses(self.cfg)), 1)
        pr = PLAIN[2]
        self.put(pr=pr, head=OTHER, state="failed")
        hr._write(hr.coordinator_path(self.cfg, pr, OTHER), {"pr": pr, "head": OTHER, "findings": [found(), found(severity="minor")]})
        cases = [("no coordinator record", PLAIN[5], OTHER, 1, "no coordinator's findings"),
                 ("a read that did not finish", pr, OTHER, 1, "no finished headless read"),
                 ("a minor finding", PLAIN[1], OTHER, 1, "is not a serious one"),
                 ("a finding it lacks", PLAIN[1], OTHER, 9, "is not a serious one"),
                 ("a short head", PLAIN[1], "abc", 2, "takes --head"),
                 ("no number", PLAIN[1], OTHER, None, "takes --head")]
        for name, p, head, n, why in cases:
            with self.subTest(name), self.assertRaisesRegex(DispatchError, why):
                hr.miss(self.cfg, p, head, n, "a reason", self.said.append)
        with self.assertRaisesRegex(DispatchError, "takes --head"):
            hr.miss(self.cfg, PLAIN[1], OTHER, 2, " ", self.said.append)
        self.assertEqual(len(hr.misses(self.cfg)), 1)

    def test_a_dispatcher_job_cannot_record_a_miss(self):
        self.put(pr=PLAIN[1], head=OTHER)
        hr._write(hr.coordinator_path(self.cfg, PLAIN[1], OTHER), {"pr": PLAIN[1], "head": OTHER, "findings": [found()]})
        with mock.patch.dict(os.environ, {job_guard.ENV: "dispatch1"}), self.assertRaisesRegex(DispatchError, "never a dispatcher job's"):
            hr.command(self.cfg, "hand-read-miss", PLAIN[1], OTHER, self.said.append, finding=1, why="a reason")
        self.assertEqual(hr.misses(self.cfg), [])
        self.assertEqual(hr.command(self.cfg, "hand-read-miss", PLAIN[1], OTHER, self.said.append, finding=1, why="a reason"), 0)

    def test_a_miss_is_not_taken_for_a_read_by_the_records_listing(self):
        self.miss()
        self.assertEqual(sorted(r["pr"] for r, _ in hr.records(self.cfg) if r), [PLAIN[1]])


class Reads(Base):
    """With the key set a head is read whatever an earlier head's read or the sample's stop says, outside the sample."""

    def job(self, pr, head) -> dict:
        rec = dispatch_state.new_record("x", "task", "add the thing", "sonnet", "high", False, None)
        rec.update(state="ready", pr=pr, head=head, worktree=str(self.root), ended=dispatch_state.stamp())
        dispatch_state.write(self.cfg.state_dir, rec)
        return rec

    def keep(self, pr, head):
        return hr.keep(self.cfg, self.job(pr, head), pr, head, git_run(head), FakeClient(answer([])), packet)

    def test_a_later_head_and_a_pull_request_past_the_stop_are_read_and_marked_outside_the_sample(self):
        got, why = self.keep(7, HEAD)
        self.assertEqual((why, got["state"], hr.outside(got)), ("", "done", False))
        self.assertEqual(hr.not_ready(self.cfg, self.job(7, HEAD)), "this head is read already")
        self.assertEqual(hr.not_ready(self.cfg, self.job(7, OTHER)), "")
        got, why = self.keep(7, OTHER)
        self.assertEqual((why, got["state"], hr.outside(got)), ("", "done", True))
        for pr in (8, 9):
            self.keep(pr, str(pr) * 40)
        got, why = self.keep(10, "d" * 40)
        self.assertEqual((why, got["state"], hr.outside(got)), ("", "done", True))
        self.assertEqual(hr.spent(self.cfg), 3.75)

    def test_without_the_key_a_later_head_and_a_pull_request_past_the_stop_are_not_read(self):
        self.cfg = self.cfg._replace(headless_check=None)
        self.keep(7, HEAD)
        self.assertEqual(hr.not_ready(self.cfg, self.job(7, OTHER)), "this pull request is read already")
        for pr in (8, 9):
            self.keep(pr, str(pr) * 40)
        got, why = self.keep(10, "d" * 40)
        self.assertEqual((got, why), (None, "no read: 3 pull requests are read already"))


class Config(Base):
    def test_the_key_is_checked_against_the_models_the_reads_and_the_arm_hold(self):
        hand = HandRead(on=True)
        self.assertIsNone(dispatch_config._headless_check(None, hand, "hold", "demo"))
        self.assertEqual(dispatch_config._headless_check({"model": "opus"}, hand, "hold", "demo"), HeadlessCheck("opus", 5, 20))
        self.assertEqual(dispatch_config._headless_check({"model": "opus", "one_in": 2, "first": 7}, hand, "hold", "demo"),
                         HeadlessCheck("opus", 2, 7))
        cases = [("fable is not approved", {"model": "fable"}, HandRead(model="fable"), "hold"), ("no model", {}, hand, "hold"),
                 ("a string", "opus", hand, "hold"), ("another field", {"model": "opus", "on": True}, hand, "hold"),
                 ("one_in 0", {"model": "opus", "one_in": 0}, hand, "hold"), ("first a bool", {"model": "opus", "first": True}, hand, "hold"),
                 ("one_in 2.5", {"model": "opus", "one_in": 2.5}, hand, "hold"),
                 ("no hand_read block", {"model": "opus"}, None, "hold"), ("reads by another model", {"model": "opus"}, HandRead(model="sonnet"), "hold"),
                 ("no arm hold to lift", {"model": "opus"}, hand, "auto")]
        for name, value, block, arm in cases:
            with self.subTest(name), self.assertRaises(DispatchError):
                dispatch_config._headless_check(value, block, arm, "demo")


class Settle(Base):
    def setUp(self):
        super().setUp()
        unloaded = mock.patch.object(dispatch_end, "load_project", side_effect=ProjectError("no project in this test"))
        unloaded.start()
        self.addCleanup(unloaded.stop)

    def settle(self, pr=PLAIN[0], head=HEAD, pull_head=HEAD, armed=False, **kw) -> tuple:
        rec = dispatch_state.new_record("x", "task", "do x", "sonnet", "high", kw.pop("safety", False), None)
        rec.update({"pr": pr, "head": head, "lane": "dispatch1", "state": "ready", "intent": "keep it small.", **kw})
        hub = FakeHub(raw_pull(number=pr, head=pull_head, armed=armed))
        return dispatch_end.settle(self.cfg, hub, rec, hub.view(pr), []), hub

    def test_without_the_key_the_arm_hold_is_what_it_was(self):
        self.cfg = self.cfg._replace(headless_check=None)
        self.put()
        out, hub = self.settle()
        self.assertEqual(out, {"state": "ready", "note": dispatch_end.HELD})
        self.assertNotIn(f"arm {PLAIN[0]}", hub.calls)

    def test_a_clean_read_arms_and_every_other_state_keeps_the_hold(self):
        minor = found(severity="minor")
        cases = [
            ("a clean read", {}, {}, "armed", "hand check: clean headless read by opus"),
            ("a clean read with a follow-up", {"findings": [minor]}, {}, "armed", "1 follow-up(s) recorded"),
            ("a serious finding", {"findings": [found()]}, {}, "ready", "serious finding(s)"),
            ("a failed read", {"state": "failed"}, {}, "ready", "is failed, not done"),
            ("no read", None, {}, "ready", "no headless read"),
            ("a moved head", {}, {"pull_head": OTHER}, "blocked", "moved"),
            ("a safety job", {}, {"safety": True}, "held", "safety"),
        ]
        for name, read, kw, state, note in cases:
            with self.subTest(name):
                self.setUp()
                if read is not None:
                    self.put(**read)
                out, hub = self.settle(**kw)
                self.assertEqual(out["state"], state)
                self.assertIn(note, out["note"])
                self.assertEqual(f"arm {PLAIN[0]}" in hub.calls, state == "armed")
                if state == "ready":
                    self.assertTrue(out["note"].startswith(dispatch_end.HELD))
                    self.assertEqual(out["headless"]["verdict"], "held")

    def test_a_sampled_pull_request_and_a_hold_the_project_set_wait_for_a_person_and_a_recorded_miss_holds_all(self):
        pr = SAMPLED[0]
        self.put(pr=pr)
        out, hub = self.settle(pr=pr)
        self.assertEqual((out["state"], out["headless"]["verdict"], f"arm {pr}" in hub.calls), ("ready", "sampled", False))
        self.put()
        dispatch_hold._write(self.cfg, {"arm": {"why": "the release is cut", "since": None, "by": None}})
        out, hub = self.settle()
        self.assertEqual((out["state"], "headless" in out, f"arm {PLAIN[0]}" in hub.calls), ("ready", False, False))
        self.assertIn("the release is cut", out["note"])
        dispatch_hold._write(self.cfg, {})
        self.assertEqual(self.settle()[0]["state"], "armed")
        self.miss()
        out, hub = self.settle()
        self.assertEqual((out["state"], f"arm {PLAIN[0]}" in hub.calls), ("ready", False))
        self.assertIn("off since the miss", out["note"])


    def test_a_pull_request_the_read_armed_is_held_again_where_the_read_no_longer_covers_it(self):
        passed = {"verdict": "passed", "why": "clean", "head": HEAD, "follow_ups": []}
        pr = PLAIN[0]

        def person_found(head):
            hr._write(hr.coordinator_path(self.cfg, pr, head), {"pr": pr, "head": head, "findings": [found()]})

        cases = [
            ("the head the read covers", lambda: None, {}, {}, "merge-ready", "auto-merge armed"),
            ("a head pushed on top, adopted", lambda: None, {"head": OTHER, "pull_head": OTHER}, {}, "ready", f"no headless read at {OTHER[:7]}"),
            ("a head pushed on top, read", lambda: self.put(head=OTHER), {"head": OTHER, "pull_head": OTHER}, {}, "merge-ready", "auto-merge armed"),
            ("a miss after the arm", self.miss, {}, {}, "ready", "off since the miss"),
            ("a person's serious finding", lambda: person_found(HEAD), {}, {}, "ready", "records 1 serious finding(s)"),
            ("armed after a person's hand check", lambda: None, {"head": OTHER, "pull_head": OTHER}, {"hand_armed": True}, "merge-ready", "auto-merge armed"),
            ("armed by the owner", lambda: None, {"head": OTHER, "pull_head": OTHER}, {"owner_armed": True}, "merge-ready", "auto-merge armed"),
        ]
        for name, change, where, extra, state, note in cases:
            with self.subTest(name):
                self.setUp()
                self.put()
                change()
                out, hub = self.settle(armed=True, state="armed", headless=passed, **where, **extra)
                self.assertEqual(out["state"], state)
                self.assertIn(note, out["note"])
                self.assertEqual(f"disarm {pr}" in hub.calls, state == "ready")
                if state == "ready":
                    self.assertEqual(out["headless"]["verdict"], "held")
                    self.assertTrue(out["note"].startswith(dispatch_end.HELD))


class Told(Base):
    def test_the_sampled_pull_request_tells_report_to_once_and_a_passed_one_tells_nothing(self):
        sent = []
        popen = mock.Mock(return_value=SimpleNamespace(pid=77))
        with mock.patch.object(dispatch_end, "load_project", side_effect=ProjectError("none")):
            for pr in (SAMPLED[0], PLAIN[0]):
                self.put(pr=pr)
                rec = dispatch_state.new_record(f"x{pr}", "task", "do x", "sonnet", "high", False, None)
                rec.update({"pr": pr, "head": HEAD, "lane": "dispatch1", "state": "draft", "intent": "keep it small."})
                dispatch_state.write(self.cfg.state_dir, rec)
                dispatch.handle_pull(self.cfg, pr, self.said.append, FakeHub(raw_pull(number=pr, head=HEAD)),
                                     lambda key, text: sent.append((key, text)) or text, popen)
        told = [t for _, t in sent if "sampled" in t]
        self.assertEqual(len(told), 1)
        self.assertIn(f"#{SAMPLED[0]}", told[0])
        self.assertIn("a person's hand check", told[0])
        states = {r["pr"]: r["state"] for r in dispatch_state.read_all(self.cfg.state_dir)}
        self.assertEqual(states, {SAMPLED[0]: "ready", PLAIN[0]: "armed"})


if __name__ == "__main__":
    unittest.main()
