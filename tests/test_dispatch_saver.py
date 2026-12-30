"""The token saver (ADR-0212): it ends itself at the weekly window's reset with no command, an urgent item still fills, a hand-made hold and setting stay as they were, a safety pull request keeps its model and effort, and an absent block changes nothing."""

import clean_env  # noqa: F401  # isort: skip
import json
import sys
import unittest
from datetime import datetime, timedelta
from pathlib import Path
from unittest import mock

REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from plugin.hooks import ci_inbox  # noqa: E402
from tasks import (  # noqa: E402
    dispatch,
    dispatch_config,
    dispatch_hold,
    dispatch_preread,
    dispatch_queue,
    dispatch_run,
    dispatch_saver,
    dispatch_usage,
)
from tasks.dispatch_config import DispatchError, PreRead, Saver  # noqa: E402
from tests.dispatch_fakes import FakeHub, make_config, raw_pull  # noqa: E402
from tests.test_dispatch_owns import Base as OwnsBase  # noqa: E402
from tests.test_dispatch_owns import job  # noqa: E402
from tests.test_dispatch_preread import FakeClient, answer, git_run  # noqa: E402

HEAD = "a" * 40
NOW = datetime.now().astimezone().replace(microsecond=0)
RESET = NOW + timedelta(days=3)
DOWN = Saver(weekly_share=0.8, model="haiku", effort="low")


def put_usage(cfg, used=0.6, reset=RESET, kind="seven_day", status="allowed") -> None:
    """The usage file as the dispatcher keeps it after a job's stream reported the weekly window."""
    target = dispatch_usage.path(cfg)
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(json.dumps({"windows": {kind: {"used": used, "resets_at": reset.isoformat(), "status": status,
                                                      "overage": False}}}), encoding="utf-8")


class Base(OwnsBase):
    def setUp(self):
        super().setUp()
        self.cfg = make_config(self.root, saver=DOWN)
        self.out = []

    def on(self, *, until=None, cfg=None, why="", now=NOW):
        dispatch_saver.command(cfg or self.cfg, "on", until, why, self.out.append, now)

    def off(self, cfg=None, now=NOW):
        dispatch_saver.command(cfg or self.cfg, "off", None, "", self.out.append, now)

    def overlay_bytes(self):
        try:
            return dispatch_saver.path(self.cfg).read_bytes()
        except FileNotFoundError:
            return None


class Expiry(Base):
    def test_it_is_on_until_the_weekly_reset_and_off_after_it_with_no_command(self):
        put_usage(self.cfg)
        self.on(why="week is thin")
        kept = self.overlay_bytes()
        self.assertEqual(json.loads(kept)["source"], dispatch_saver.WINDOW)
        urgent_only = dispatch_usage.Hold
        cases = [("just on", NOW, True), ("a day later", NOW + timedelta(days=1), True),
                 ("a second before the reset", RESET - timedelta(seconds=1), True),
                 ("at the reset", RESET, False), ("a week later", NOW + timedelta(days=9), False)]
        for name, at, want in cases:
            with self.subTest(name), mock.patch.object(dispatch_usage, "_now", return_value=at):
                self.assertEqual(dispatch_saver.state(self.cfg) is not None, want)
                self.assertEqual(isinstance(dispatch_saver.hold(self.cfg), urgent_only), want)
                self.assertEqual(dispatch._usage_hold(self.cfg) is not None, want)
                self.assertEqual(dispatch_saver.step(self.cfg, False), ("haiku", "low") if want else ("", ""))
                self.assertEqual(bool(dispatch_saver.session_line(self.cfg)), want)
                self.assertEqual(any("saver on" in line for line in dispatch_saver.lines(self.cfg)), want)
        self.assertEqual(self.overlay_bytes(), kept)

    def test_status_names_the_state_the_reason_and_the_end_time(self):
        put_usage(self.cfg)
        self.on(why="week is thin")
        text = "\n".join(self.out)
        for words in ("saver on", "week is thin", f"ends {RESET:%a %H:%M}", "tagged urgent", "haiku low", "never step down",
                      "dispatch saver off --project demo"):
            self.assertIn(words, text)
        self.out.clear()
        dispatch_saver.command(self.cfg, "status", None, "", self.out.append, RESET + timedelta(hours=1))
        self.assertEqual(self.out, ["saver: off"])

    def test_a_damaged_overlay_counts_as_off_and_status_says_so(self):
        dispatch_saver.path(self.cfg).parent.mkdir(parents=True, exist_ok=True)
        for text in ("{", "[]", json.dumps({"source": "window", "until": "never"}), json.dumps({"source": "else", "until": RESET.isoformat()})):
            with self.subTest(text=text):
                dispatch_saver.path(self.cfg).write_text(text, encoding="utf-8")
                self.assertIsNone(dispatch_saver.state(self.cfg, NOW))
                self.assertIsNone(dispatch_saver.hold(self.cfg, NOW))
                self.assertIn("could not be read", dispatch_saver.lines(self.cfg, NOW)[0])


class Urgent(Base):
    def test_the_plan_holds_every_item_but_an_urgent_one_and_the_running_rounds_start_as_before(self):
        put_usage(self.cfg)
        self.on()
        items = [dispatch_queue.parse_line(i, f"- {t} [ready: sonnet high {tag}]")[0]
                 for i, (t, tag) in enumerate((("plain", ""), ("hot", "urgent"), ("note", "report")), 1)]
        with mock.patch.object(dispatch_usage, "_now", return_value=NOW):
            held = dispatch._usage_hold(self.cfg)
            blockers = [e.blocker for e in dispatch_queue.plan(items, [], 3, 4, usage=held)[0]]
            gate = dispatch_run.start_gate(self.cfg, [], lambda: None, lambda c: None, job={"item": "x", "report": False})
        self.assertIn("token saver", held[0])
        self.assertTrue(held[1])
        self.assertEqual([bool(b) for b in blockers], [True, False, True])
        self.assertIn("token saver", blockers[0])
        self.assertIsNone(gate)

    def test_a_usage_hold_of_the_client_wins_and_the_plan_names_it(self):
        put_usage(self.cfg)
        put_usage(self.cfg, used=0.95, kind="five_hour", reset=NOW + timedelta(hours=2))
        self.on(until=(NOW + timedelta(days=1)).isoformat())
        with mock.patch.object(dispatch_usage, "_now", return_value=NOW):
            self.assertIn("usage window", dispatch._usage_hold(self.cfg)[0])


class Refused(Base):
    def test_on_is_refused_with_no_end_and_writes_nothing(self):
        stale = make_config(self.root, state_dir=self.root / "stale", saver=DOWN)
        put_usage(stale, reset=NOW - timedelta(hours=1))
        short = make_config(self.root, state_dir=self.root / "short", saver=DOWN)
        put_usage(short, kind="five_hour", reset=NOW + timedelta(hours=2))
        cases = [("no usage file", self.cfg, None, "weekly usage window's reset time"),
                 ("a window that reset", stale, None, "weekly usage window's reset time"),
                 ("only a five hour window", short, None, "weekly usage window's reset time"),
                 ("a bad time", self.cfg, "tomorrow", "is not a time"),
                 ("a past time", self.cfg, (NOW - timedelta(hours=1)).isoformat(), "has passed"),
                 ("past any window", self.cfg, (NOW + timedelta(days=9)).isoformat(), "over 8 days")]
        for name, cfg, until, words in cases:
            with self.subTest(name), self.assertRaisesRegex(DispatchError, words):
                self.on(until=until, cfg=cfg)
            self.assertFalse(dispatch_saver.path(cfg).exists())

    def test_until_takes_a_time_within_the_cap_and_only_with_on(self):
        for name, until, source in (("a local time", (NOW + timedelta(hours=5)).replace(tzinfo=None).isoformat(), dispatch_saver.UNTIL),
                                    ("with an offset", (NOW + timedelta(days=7, hours=23)).isoformat(), dispatch_saver.UNTIL)):
            with self.subTest(name):
                self.on(until=until)
                data = json.loads(self.overlay_bytes())
                self.assertEqual(data["source"], source)
                self.assertEqual(dispatch_usage._at(data["until"]), dispatch_usage._at(until))
        for verb in ("off", "status"):
            with self.subTest(verb), self.assertRaisesRegex(DispatchError, "goes with `saver on`"):
                dispatch_saver.command(self.cfg, verb, "2030-01-01T00:00", "", self.out.append, NOW)
        with self.assertRaisesRegex(DispatchError, "on, off or status"):
            dispatch_saver.command(self.cfg, "maybe", None, "", self.out.append, NOW)

    def test_the_guard_runs_for_on_and_off_and_not_for_status(self):
        put_usage(self.cfg)
        seen = []
        for verb in ("on", "off", "status"):
            dispatch_saver.command(self.cfg, verb, None, "", self.out.append, NOW, guard=lambda cfg, cwd, verb=verb: seen.append(verb))
        self.assertEqual(seen, ["on", "off"])

        def refuse(cfg, cwd):
            raise DispatchError("not from here")
        with self.assertRaisesRegex(DispatchError, "not from here"):
            dispatch_saver.command(self.cfg, "on", None, "", self.out.append, NOW, guard=refuse)
        self.assertFalse(dispatch_saver.path(self.cfg).exists())


class Auto(Base):
    def test_the_weekly_share_turns_it_on_by_itself_and_a_hand_off_lasts_to_the_reset(self):
        cases = [("under the share", 0.79, False), ("at the share", 0.8, True), ("over it", 0.97, True)]
        for name, used, want in cases:
            with self.subTest(name):
                put_usage(self.cfg, used=used)
                got = dispatch_saver.state(self.cfg, NOW)
                self.assertEqual(got is not None, want)
                if want:
                    self.assertEqual((got.source, got.until), (dispatch_saver.AUTO, RESET))
                    self.assertIn("weekly_share", dispatch_saver.lines(self.cfg, NOW)[0])
        put_usage(self.cfg, used=0.9)
        self.off()
        self.assertIsNone(dispatch_saver.state(self.cfg, NOW + timedelta(days=1)))
        self.assertIn("off by hand", dispatch_saver.lines(self.cfg, NOW)[0])
        self.assertEqual(dispatch_saver.step(self.cfg, False, NOW), ("", ""))
        self.on()
        self.assertEqual(dispatch_saver.state(self.cfg, NOW).source, dispatch_saver.WINDOW)
        self.off(now=NOW)
        self.off(now=NOW)
        self.assertIsNone(dispatch_saver.state(self.cfg, NOW))

    def test_a_full_window_with_no_share_counts_as_full_and_an_unreadable_share_turns_nothing_on(self):
        for name, used, status, want in (("rejected with no share", None, "rejected", True), ("no share, allowed", None, "allowed", False),
                                         ("a string share", "high", "allowed", False)):
            with self.subTest(name):
                put_usage(self.cfg, used=used, status=status)
                self.assertEqual(dispatch_saver.state(self.cfg, NOW) is not None, want)

    def test_off_with_nothing_on_removes_the_overlay_and_writes_no_marker(self):
        put_usage(self.cfg, used=0.1)
        self.on()
        self.off()
        self.assertIsNone(self.overlay_bytes())
        self.assertEqual(self.out[-1], "saver: off")


class Absent(Base):
    def test_an_absent_block_turns_nothing_on_and_steps_nothing_down_and_a_hand_on_only_holds(self):
        bare = make_config(self.root, state_dir=self.root / "bare")
        put_usage(bare, used=0.85)
        self.assertEqual((dispatch_saver.state(bare, NOW), dispatch_saver.hold(bare, NOW), dispatch_saver.lines(bare, NOW),
                          dispatch_saver.session_line(bare, NOW)), (None, None, [], ""))
        with mock.patch.object(dispatch_usage, "_now", return_value=NOW):
            self.assertIsNone(dispatch._usage_hold(bare))
        self.on(cfg=bare)
        self.assertIsNotNone(dispatch_saver.hold(bare, NOW))
        for safety in (False, True):
            self.assertEqual(dispatch_saver.step(bare, safety, NOW), ("", ""))
            self.assertEqual(dispatch_saver.pick(bare, safety, "sonnet", "high", NOW), ("sonnet", "high"))
        named = make_config(self.root, state_dir=self.root / "named", saver=Saver(weekly_share=0.5))
        put_usage(named, used=0.6)
        self.assertEqual(dispatch_saver.step(named, False, NOW), ("", ""))
        self.assertIsNotNone(dispatch_saver.state(named, NOW))


class Hands(Base):
    def test_the_overlay_never_touches_a_hand_made_hold(self):
        put_usage(self.cfg)
        hand = {"fill": {"why": "release freeze", "since": "2026-12-20T00:00:00Z", "by": "owner"}}
        dispatch_hold.write_file(dispatch_hold.path(self.cfg), hand)
        kept = dispatch_hold.path(self.cfg).read_bytes()
        for step in (lambda: self.on(), lambda: self.off(), lambda: self.on(until=(NOW + timedelta(days=1)).isoformat())):
            step()
            self.assertEqual(dispatch_hold.path(self.cfg).read_bytes(), kept)
        with mock.patch.object(dispatch_usage, "_now", return_value=NOW + timedelta(days=2)):
            self.assertIsNone(dispatch_saver.state(self.cfg))
            self.assertIn("release freeze", dispatch_hold.fill_paused(self.cfg))
        self.assertEqual(dispatch_hold.path(self.cfg).read_bytes(), kept)


class StepDown(Base):
    def fresh(self, name, **kw):
        """A config with its own state folder, the weekly window on record and the saver on by hand."""
        cfg = make_config(self.root, state_dir=self.root / name, saver=DOWN, trunk="dev", fix_models=("sonnet", "opus"), fix_step_from=1,
                          pre_read=PreRead(model="fable", max_cost_usd=1.5, timeout_min=4), **kw)
        put_usage(cfg)
        self.on(cfg=cfg)
        return cfg

    def reader(self, cfg, safety):
        tree = self.root / "trees" / "x"
        tree.mkdir(parents=True, exist_ok=True)
        client = FakeClient(answer([]))
        got = dispatch_preread.read(cfg, job(state="draft", pr=7, head=HEAD, safety=safety), 7, HEAD, tree, git_run(HEAD), client)
        cmd = client.calls[0][0]
        return got["model"], cmd[cmd.index("--model") + 1], (cmd[cmd.index("--effort") + 1] if "--effort" in cmd else "")

    def fixed(self, safety, cfg):
        self.cfg = cfg
        rec = job(state="held", pr=7, head=HEAD, safety=safety)
        records = self.keep(rec)
        dispatch_run.start_fix(cfg, FakeHub(raw_pull()), records[-1], records, "red", self.notify, self.popen)
        new = self.disk()[-1]
        return new["model"], new["effort"]

    def test_a_non_safety_read_and_fix_round_step_down_while_on_and_a_safety_one_never_does(self):
        for name, safety, read, fix in (("non-safety", False, ("haiku", "haiku", "low"), ("haiku", "low")),
                                        ("safety", True, ("fable", "fable", ""), ("opus", "high"))):
            with self.subTest(name):
                self.assertEqual(self.reader(self.fresh(name + "-read"), safety), read)
                self.assertEqual(self.fixed(safety, self.fresh(name + "-fix")), fix)

    def test_after_the_end_or_with_a_model_only_block_the_read_and_round_keep_what_they_had(self):
        with mock.patch.object(dispatch_usage, "_now", return_value=RESET + timedelta(hours=1)):
            self.assertEqual(self.reader(self.fresh("ended-read"), False), ("fable", "fable", ""))
            self.assertEqual(self.fixed(False, self.fresh("ended-fix")), ("opus", "high"))
        model_only = self.cfg._replace(saver=Saver(model="haiku"))
        with mock.patch.object(dispatch_usage, "_now", return_value=NOW):
            self.assertEqual(dispatch_saver.step(model_only, False), ("haiku", ""))
            self.assertEqual(dispatch_saver.pick(model_only, False, "sonnet", "xhigh"), ("haiku", "xhigh"))
            self.assertEqual(dispatch_saver.pick(model_only, True, "sonnet", "xhigh"), ("sonnet", "xhigh"))


class Block(unittest.TestCase):
    def test_the_block_parses_with_defaults_and_refuses_bad_values_with_the_fix_named(self):
        self.assertIsNone(dispatch_config._saver(None, "demo"))
        self.assertEqual(dispatch_config._saver({}, "demo"), Saver(0.0, "", ""))
        self.assertEqual(dispatch_config._saver({"weekly_share": 1, "model": "haiku", "effort": "low"}, "demo"), Saver(1.0, "haiku", "low"))
        for bad in ({"weekly_share": 1.5}, {"weekly_share": -0.1}, {"weekly_share": True}, {"weekly_share": "0.8"}, {"model": "Has Space"},
                    {"model": 5}, {"effort": "Low"}, {"on": True}, ["haiku"], "on"):
            with self.subTest(bad=bad), self.assertRaisesRegex(DispatchError, "dispatch.saver takes"):
                dispatch_config._saver(bad, "demo")


class SessionLine(Base):
    RULE = mock.Mock(role_env="DEMO_ROLE", role_value="boss")

    def setUp(self):
        super().setUp()
        self.projects = self.root / "projects.json"
        self.projects.write_text(json.dumps({"projects": {"demo": {"dispatch": {}}, "plain": {"root": "x"}}}), encoding="utf-8")

    def notice(self, env, at=NOW, project="demo"):
        with mock.patch("tasks.dispatch_config.load", return_value=self.cfg), mock.patch.object(dispatch_usage, "_now", return_value=at):
            return ci_inbox.saver_notice(project, self.projects, self.RULE, env, str(self.root))

    def test_only_a_coordinator_gets_the_one_line_and_only_while_it_is_on(self):
        put_usage(self.cfg)
        self.assertEqual(self.notice({"DEMO_ROLE": "boss"}), "")
        self.on()
        for name, env, at, want in (("the coordinator", {"DEMO_ROLE": "boss"}, NOW, True), ("a lane", {"DEMO_ROLE": "lane3"}, NOW, False),
                                    ("no role", {}, NOW, False), ("the coordinator after the end", {"DEMO_ROLE": "boss"}, RESET, False)):
            with self.subTest(name):
                got = self.notice(env, at)
                self.assertEqual(bool(got), want)
                if want:
                    for words in ("no helper sessions", "as few turns as you can", f"{RESET:%a %H:%M}"):
                        self.assertIn(words, got)
                    self.assertEqual(len(got.splitlines()), 1)

    def test_a_project_with_no_dispatch_block_or_one_the_dispatcher_cannot_load_says_nothing(self):
        put_usage(self.cfg)
        self.on()
        boss = {"DEMO_ROLE": "boss"}
        self.assertEqual(self.notice(boss, project="plain"), "")
        self.assertEqual(self.notice(boss, project="missing"), "")
        self.projects.write_text("{", encoding="utf-8")
        self.assertEqual(self.notice(boss), "")
        self.projects.write_text(json.dumps({"projects": {"demo": {"dispatch": {}}}}), encoding="utf-8")
        with mock.patch("tasks.dispatch_config.load", side_effect=DispatchError("bad block")):
            self.assertEqual(ci_inbox.saver_notice("demo", self.projects, self.RULE, boss, str(self.root)), "")


if __name__ == "__main__":
    unittest.main()
