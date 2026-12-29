"""`dispatch hold-arm` and `dispatch hold-fill`: the project's own hold, a file in its state folder, keeps a clear job pull request unarmed and the automatic fills off with no projects.json edit; lifting it arms what it left ready; a file that cannot be read holds; status and the nightly report name it."""

import clean_env  # noqa: F401  # isort: skip
import os
import sys
import tempfile
import unittest
from datetime import datetime
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from tasks import dispatch, dispatch_end, dispatch_event, dispatch_hold, dispatch_nightly, dispatch_state  # noqa: E402
from tests.dispatch_fakes import FakeHub, completed, make_config, raw_pull  # noqa: E402

HEAD = "a" * 40


def job(item="x", pr=7, **kw):
    rec = dispatch_state.new_record(item, "task", f"do {item}", "sonnet", "high", kw.pop("safety", False), None)
    rec.update({"pr": pr, "head": HEAD, "lane": "dispatch1", "state": "draft", **kw})
    return rec


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.cfg = make_config(self.root)
        self.said, self.sent = [], []
        for name, value in (("tasks.stop_writes.reason", None), ("tasks.dispatch_end.held_items", [])):
            patcher = mock.patch(name, return_value=value)
            patcher.start()
            self.addCleanup(patcher.stop)

    def notify(self, key, text):
        self.sent.append(text)
        return text

    def disk(self):
        return {r["item"]: r for r in dispatch_state.read_all(self.cfg.state_dir)}

    def hold(self, kind, verb, why="", hub=None):
        dispatch_hold.command(self.cfg, kind, verb, why, self.said.append,
                              lambda number: dispatch.handle_pull(self.cfg, number, self.said.append, hub, self.notify),
                              lambda: dispatch_end.disarm_held(self.cfg, hub or FakeHub(), self.said.append))

    def run_command(self, *words, **kw):
        args = SimpleNamespace(action=words[0], target=words[1] if len(words) > 1 else None, project="demo", why=kw.get("why"))
        with mock.patch.object(dispatch.dispatch_config, "load", return_value=self.cfg), mock.patch("sys.stderr") as err:
            return dispatch.command(args, self.said.append), "".join(c.args[0] for c in err.write.call_args_list)

    def handle(self, hub, number=7):
        return dispatch.handle_pull(self.cfg, number, self.said.append, hub, self.notify)


class ArmHold(Base):
    def test_the_projects_hold_keeps_a_clear_pull_request_unarmed_and_lifting_it_arms_what_it_left_ready(self):
        hub = FakeHub(raw_pull(), raw_pull(number=8, branch="dispatch/y", files=("src/b.py",)),
                      raw_pull(number=9, branch="dispatch/z", files=("src/safe/c.py",), labels=("safety",)))
        for rec in (job(), job("y", 8), job("z", 9, safety=True, state="ready", note="safety: waiting on checks or review")):
            dispatch_state.write(self.cfg.state_dir, rec)
        with mock.patch.dict(os.environ, {"DEMO_ROLE": "lane1"}):
            self.assertEqual(self.run_command("hold-arm", "on", why="release  0.9.3 is being cut")[0], 0)
        self.assertRegex(self.said[-1], r"^arming: held by the project since \S+ \(lane1\): release 0\.9\.3 is being cut$")
        self.handle(hub)
        self.handle(hub, 8)
        got = self.disk()
        self.assertEqual((got["x"]["state"], got["y"]["state"], [c for c in hub.calls if c.startswith("arm")]), ("ready", "ready", []))
        self.assertRegex(got["x"]["note"], r"^arming held by the project since .*: release 0\.9\.3 is being cut; it is armed when the hold is lifted$")
        self.assertRegex(self.sent[0], r"^x #7 ready, not armed: arming held by the project since .*release 0\.9\.3")
        self.hold("arm", "off", hub=hub)
        got = self.disk()
        self.assertEqual((got["x"]["state"], got["y"]["state"], got["z"]["state"]), ("armed", "armed", "ready"))
        self.assertEqual(sorted(c for c in hub.calls if c.startswith("arm")), ["arm 7", "arm 8"])
        self.assertFalse(dispatch_hold.path(self.cfg).exists())
        self.assertIn("arming: on, no hold", self.said)

    def armed(self, **kw):
        hub = FakeHub(raw_pull(armed=True), raw_pull(number=8, armed=True, branch="dispatch/y", files=("src/b.py",)),
                      raw_pull(number=9, armed="owner1", branch="dispatch/z", files=("src/safe/c.py",), labels=("safety",)),
                      raw_pull(number=10, armed=True, state="MERGED", branch="dispatch/w", files=("src/d.py",)),
                      raw_pull(number=11, draft=True, branch="dispatch/v", files=("src/e.py",)), **kw)
        for rec in (job(state="armed"), job("y", 8, state="merge-ready"), job("z", 9, safety=True, state="armed", owner_armed=True),
                    job("w", 10, state="armed"), job("v", 11, state="draft")):
            dispatch_state.write(self.cfg.state_dir, rec)
        return hub

    def test_setting_the_hold_disarms_each_armed_pull_request_but_the_owners_and_lifting_it_arms_them_again(self):
        hub = self.armed()
        with mock.patch.object(dispatch, "Hub", return_value=hub):
            self.assertEqual(self.run_command("hold-arm", "on", why="release")[0], 0)
        got = self.disk()
        self.assertEqual([got[i]["state"] for i in "xyzwv"], ["ready", "ready", "armed", "armed", "draft"])
        self.assertEqual(([c for c in hub.calls if c.startswith("disarm")], [bool(hub.pulls[n]["autoMergeRequest"]) for n in (7, 8, 9)]),
                         (["disarm 7", "disarm 8"], [False, False, True]))
        self.assertRegex(got["x"]["note"], r"^arming held by the project since .*: release; it is armed when the hold is lifted$")
        self.assertEqual(self.said[1:], ["#7 x: auto-merge off, ready until the hold is lifted", "#8 y: auto-merge off, ready until the hold is lifted",
                                         "#9 z: armed by the owner, left armed: the owner disarms it"])
        self.hold("arm", "off", hub=hub)
        self.assertEqual(([self.disk()[i]["state"] for i in "xy"], sorted(c for c in hub.calls if c.startswith("arm"))),
                         (["armed", "armed"], ["arm 7", "arm 8"]))

    def test_a_disarm_github_refuses_is_said_and_the_hold_still_sets(self):
        hub = self.armed(disarm_works=False)
        self.hold("arm", "on", "release", hub)
        self.assertEqual((self.disk()["x"]["state"], bool(dispatch_hold.arm_held(self.cfg))), ("armed", True))
        self.assertIn("#7 x: still armed: #7 is still armed after gh pr merge --disable-auto", self.said)
        hub.down = True
        self.hold("arm", "on", "release again", hub)
        self.assertIn("#7 x: still armed: network down", self.said)
        hub.down = False
        self.hold("fill", "on", "a hand fill", hub)
        self.assertEqual(sum(c.startswith("disarm") for c in hub.calls), 2)

    def test_the_key_stays_the_default_and_a_lifted_hold_never_arms_past_it(self):
        self.cfg = make_config(self.root, arm="hold")
        hub = FakeHub(raw_pull())
        dispatch_state.write(self.cfg.state_dir, job())
        self.handle(hub)
        self.assertEqual((self.disk()["x"]["note"], self.sent[-1]), ("arm held: check it, then arm it", "x #7 ready, check it"))
        self.hold("arm", "on", "release")
        self.hold("arm", "off", hub=hub)
        self.assertEqual((self.said[-1], self.disk()["x"]["state"], "arm 7" in hub.calls),
                         ("arming: dispatch.arm is hold in projects.json", "ready", False))

    def test_a_hand_arm_under_the_projects_hold_is_counted(self):
        hub = FakeHub(raw_pull(armed=True))
        dispatch_state.write(self.cfg.state_dir, job(state="ready"))
        self.hold("arm", "on", "release")
        self.handle(hub)
        self.assertEqual((self.disk()["x"]["state"], self.disk()["x"]["hand_armed"]), ("merge-ready", True))

    def test_a_hold_file_that_cannot_be_read_holds_and_says_so(self):
        dispatch_hold.path(self.cfg).parent.mkdir(parents=True)
        for text in ("{not json", '["arm"]', '{"arm": {"why": ""}}', '{"other": {"why": "x"}}'):
            with self.subTest(text):
                dispatch_hold.path(self.cfg).write_text(text, encoding="utf-8")
                self.assertIn("could not be read", dispatch_hold.arm_held(self.cfg))
                self.assertIn("could not be read", dispatch_hold.fill_paused(self.cfg))
                code, err = self.run_command("hold-arm", "off")
                self.assertEqual((code, "fix or delete it" in err, dispatch_hold.path(self.cfg).read_text(encoding="utf-8")), (1, True, text))
        hub = FakeHub(raw_pull())
        dispatch_state.write(self.cfg.state_dir, job())
        self.handle(hub)
        self.assertEqual((self.disk()["x"]["state"], "arm 7" in hub.calls), ("ready", False))

    def test_a_write_that_a_reader_blocks_once_is_tried_again(self):
        real, tries = os.replace, []

        def replace(src, dst):
            tries.append(src)
            if len(tries) == 1:
                raise PermissionError("in use")
            real(src, dst)
        with mock.patch("tasks.dispatch_hold.os.replace", side_effect=replace), mock.patch("tasks.dispatch_hold.time.sleep"):
            self.hold("arm", "on", "release")
        self.assertEqual((len(tries), bool(dispatch_hold.arm_held(self.cfg))), (2, True))

    def test_the_command_refuses_what_it_cannot_take(self):
        for words, why, said in ((("hold-arm", "on"), None, 'hold-arm on needs --why "<text>"'), (("hold-fill", "pause"), "x", "hold-fill takes on, off or status"),
                                 (("hold-arm",), "x", "hold-arm takes on, off or status")):
            with self.subTest(words):
                code, err = self.run_command(*words, why=why)
                self.assertEqual((code, said in err), (1, True))
        self.assertFalse(dispatch_hold.path(self.cfg).exists())


class FillHold(Base):
    def setUp(self):
        super().setUp()
        patcher = mock.patch("tasks.dispatch.lines_of", return_value=["- one [ready: sonnet high]"])
        patcher.start()
        self.addCleanup(patcher.stop)
        self.popen = mock.Mock(return_value=SimpleNamespace(pid=101))

    def fill(self, **kw):
        return dispatch.fill(self.cfg, self.said.append, popen=self.popen, run=lambda *a, **k: completed(), free=lambda: 64.0, **kw)

    def exits(self):
        with mock.patch("tasks.dispatch.dispatch_state.read_all", return_value=[job(pr=None, state="running")]), \
                mock.patch("tasks.dispatch.load_project"), mock.patch("tasks.dispatch.Hub"), mock.patch("tasks.dispatch.notifier"), \
                mock.patch("tasks.dispatch.fill") as filled, \
                mock.patch("tasks.dispatch.dispatch_run.run_job", side_effect=lambda *a, fill, **k: fill()):
            dispatch._runner(self.cfg, "x")
        return filled.call_count

    def webhook(self):
        popen = mock.Mock(return_value=mock.Mock(pid=4242))
        with mock.patch.object(dispatch_event, "load", return_value=self.cfg):
            dispatch_event.start_fill(mock.Mock(), "demo", popen)
        return popen.call_count

    def test_the_projects_hold_stops_each_automatic_fill_and_a_hand_fill_still_starts(self):
        self.assertEqual(self.run_command("hold-fill", "on", why="a hand fill runs")[0], 0)
        self.assertEqual((self.fill(scheduled=True), self.exits(), self.webhook(), self.popen.call_count), (0, 0, 0, 0))
        self.assertEqual(dispatch_hold.arm_held(self.cfg), None)
        self.assertEqual((self.fill(), self.popen.call_count), (1, 1))
        self.assertEqual(self.run_command("hold-fill", "off")[0], 0)
        self.assertEqual((self.said[-1], self.exits(), self.webhook()), ("automatic fills: on, no hold", 1, 1))

    def test_status_and_the_nightly_report_name_each_hold_with_its_reason_and_the_command_that_lifts_it(self):
        self.hold("arm", "on", "release")
        self.hold("fill", "on", "a hand fill runs")
        self.hold("fill", "status")
        self.assertRegex(self.said[-1], r"^automatic fills: held by the project since .*: a hand fill runs$")
        lines = []
        dispatch.status(self.cfg, lines.append)
        named = [x for x in lines if "held by the project" in x]
        self.assertEqual(len(named), 2)
        self.assertRegex(named[0], r"^arming held by the project since \S+: release; a clear job pull request stays ready and unarmed; "
                                   r"`dispatch hold-arm off --project demo` lifts it$")
        self.assertRegex(named[1], r"^automatic fills held by the project since \S+: a hand fill runs; the webhook, a job's exit and the "
                                   r"scheduled task start no fill and an event's job recovery starts no retry round, `dispatch fill` "
                                   r"and `dispatch fix` by hand still do; `dispatch hold-fill off --project demo` lifts it$")
        report = []
        dispatch_nightly.report(self.cfg, report.append, self.notify, now=datetime.fromisoformat("2026-12-23T06:00:00+00:00"))
        self.assertEqual((report[1:3], self.sent[-1].splitlines()[1:3]), (named, named))
        self.hold("arm", "off")
        self.hold("fill", "off")
        lines.clear()
        dispatch.status(self.cfg, lines.append)
        self.assertFalse(any("held by the project" in x for x in lines))


if __name__ == "__main__":
    unittest.main()
