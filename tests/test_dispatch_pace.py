"""The usage pace (tasks/dispatch_pace.py) and the transcript spend split (tasks/token_spend.py)."""

import clean_env  # noqa: F401  # isort: skip
import json
import os
import sys
import tempfile
import unittest
from datetime import datetime, timedelta
from pathlib import Path
from unittest import mock

REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from tasks import dispatch_config, dispatch_pace, dispatch_queue, dispatch_saver, dispatch_usage, token_spend  # noqa: E402
from tasks.dispatch_config import DispatchError, Pace  # noqa: E402
from tests.dispatch_fakes import make_config  # noqa: E402

NOW = datetime(2027, 1, 2, 12, 0).astimezone()
RESET = datetime(2027, 1, 6, 21, 0).astimezone()
HOURS_GONE, WEEK_HOURS = 63, 168
LINE = HOURS_GONE / WEEK_HOURS


def rows(used: float, rate: float, hours: int = 25, end: datetime = NOW, reset: datetime = RESET) -> list:
    """Hourly readings to `end`, the share rising by `rate` an hour to `used`."""
    return [(end - timedelta(hours=k), round(used - rate * k, 6), reset) for k in range(hours, -1, -1)]


def written(at: datetime) -> str:
    return at.astimezone().isoformat()


def event(used: float, at: datetime, reset: datetime = RESET) -> dict:
    stamp = int(reset.timestamp())
    return {"type": "rate_limit_event", "written_at": written(at), "rate_limit_info": {
        "status": "allowed", "resetsAt": stamp, "rateLimitType": "seven_day",
        "unifiedWindows": {"seven_day": {"utilization": used, "resetsAt": stamp, "status": "allowed"}}}}


class PaceTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.cfg = make_config(self.root, max_jobs=6, pace=Pace(on=True))

    def tearDown(self):
        self.tmp.cleanup()

    def keep(self, cfg, history: list) -> None:
        cfg.state_dir.mkdir(parents=True, exist_ok=True)
        dispatch_usage.path(cfg).write_text(json.dumps({"history": {"seven_day": [
            [a.isoformat(), u, r.isoformat()] for a, u, r in history]}}), encoding="utf-8")

    def test_the_usage_file_keeps_each_newer_reading_thinned_to_one_per_quarter_hour_unless_the_share_moved(self):
        log = self.root / "a.log"
        base = NOW - timedelta(hours=1)
        events = [event(0.30, base), event(0.30, base + timedelta(minutes=5)), event(0.31, base + timedelta(minutes=6)),
                  event(0.31, base + timedelta(minutes=30))]
        log.write_text("\n".join(json.dumps(e) for e in events), encoding="utf-8")
        dispatch_usage.observe(self.cfg, [log], NOW)
        dispatch_usage.observe(self.cfg, [log], NOW)
        got = [(a, u) for a, u, _ in dispatch_usage.readings(self.cfg, "seven_day")]
        self.assertEqual(got, [(base, 0.30), (base + timedelta(minutes=6), 0.31), (base + timedelta(minutes=30), 0.31)])

    def test_readings_with_no_written_at_keep_only_the_newest_of_the_kind_at_now(self):
        old, new = self.root / "old.log", self.root / "new.log"
        for log, used in ((old, 0.20), (new, 0.30)):
            e = event(used, NOW)
            del e["written_at"]
            log.write_text(json.dumps(e), encoding="utf-8")
        dispatch_usage.observe(self.cfg, [old, new], NOW)
        self.assertEqual([(a, u) for a, u, _ in dispatch_usage.readings(self.cfg, "seven_day")], [(NOW, 0.30)])

    def test_the_plan_line_is_even_without_points_and_runs_through_the_points_of_this_window_only(self):
        start = RESET - dispatch_pace.WEEK
        mid = datetime(2027, 1, 3, 18, 0).astimezone()
        cases = (
            ((), NOW, LINE, False),
            (((mid, 0.80), (RESET, 0.97)), mid, 0.80, True),
            (((mid, 0.80), (RESET, 0.97)), mid + (RESET - mid) / 2, 0.885, True),
            (((mid, 0.80), (RESET, 0.97)), start + (mid - start) / 2, 0.40, True),
            (((start - timedelta(days=1), 0.5), (RESET + timedelta(days=1), 0.5)), NOW, LINE, False),
        )
        for points, at, want, planned in cases:
            with self.subTest(at=at, points=len(points)):
                line, shaped = dispatch_pace.plan_line(self.cfg._replace(pace=Pace(points=points)), RESET)
                self.assertAlmostEqual(dispatch_pace.expected(line, at), want, places=6)
                self.assertEqual(shaped, planned)

    def test_an_old_missing_or_reset_reading_is_unknown_and_no_projection_comes_from_under_six_hours(self):
        cases = (([], "no seven_day reading"), (rows(0.4, 0.01, end=NOW - timedelta(hours=4)), "4 h old"),
                 (rows(0.4, 0.01, reset=NOW - timedelta(minutes=1)), "reset at"))
        for history, words in cases:
            with self.subTest(words=words):
                got = dispatch_pace.measure(self.cfg, NOW, history)
                self.assertFalse(got.known)
                self.assertIn(words, got.why)
                self.assertIn("unknown", dispatch_pace.line(self.cfg, NOW, got))
        short = dispatch_pace.measure(self.cfg, NOW, rows(0.50, 0.05, hours=5))
        self.assertEqual((short.known, short.projected, short.reaches, short.step), (True, False, None, dispatch_pace.OVER))

    def test_the_steps_from_the_used_share_and_the_projected_pass_of_the_next_point_and_the_saver_latch(self):
        cases = (
            (LINE + 0.005, 0.375 / 63, False, dispatch_pace.ON_LINE),
            (0.50, 0.0048, False, dispatch_pace.OVER),
            (0.25, 0.0060, False, dispatch_pace.UNDER),
            (0.40, 0.0062, False, dispatch_pace.HALVE),
            (0.40, 0.0080, False, dispatch_pace.SAVER),
            (0.40, 0.0060, True, dispatch_pace.SAVER),
            (0.30, 0.0075, True, dispatch_pace.SAVER),
            (0.37, 0.0060, True, dispatch_pace.ON_LINE),
        )
        for used, rate, latched, want in cases:
            with self.subTest(used=used, rate=rate, latched=latched):
                self.assertEqual(dispatch_pace.measure(self.cfg, NOW, rows(used, rate), latched).step, want)

    def test_a_metering_factor_counts_the_speed_as_work_and_a_projection_past_its_time_uses_it_at_full_metering(self):
        cfg = self.cfg._replace(pace=Pace(on=True, metering_until=NOW + timedelta(hours=10), metering_factor=0.5))
        got = dispatch_pace.measure(cfg, NOW, rows(0.40, 0.005))
        self.assertAlmostEqual(got.speeds[0], 0.5, places=6)
        self.assertEqual(got.reaches, NOW + timedelta(hours=55))
        flat = dispatch_pace.measure(self.cfg, NOW, rows(0.40, 0.005))
        self.assertEqual(flat.reaches, NOW + timedelta(hours=100))

    def test_the_line_names_used_expected_speed_end_and_step_and_says_what_an_off_key_would_do(self):
        self.keep(self.cfg, rows(0.40, 0.0062))
        on = dispatch_pace.line(self.cfg, NOW)
        for words in ("0.40 used", f"{LINE:.2f} expected by now (even line)", "+0.6 points/h over 6 h",
                      "reaches usage_hold 0.9", "step: halve max_jobs 6 -> 3"):
            self.assertIn(words, on)
        self.assertIn("dispatch.pace is off (would be: halve", dispatch_pace.line(self.cfg._replace(pace=Pace()), NOW))
        bare = make_config(self.root / "bare")
        for cfg, want in ((self.cfg._replace(pace=Pace()), "would be: halve"), (bare._replace(pace=Pace(on=True)), "unknown"),
                          (bare, None)):
            with self.subTest(on=cfg.pace.on, kept=cfg is not bare):
                got = dispatch_pace.lines(cfg, NOW)
                self.assertEqual(len(got), 0 if want is None else 1)
                if want:
                    self.assertIn(want, got[0])

    def test_tend_tells_each_step_once_in_the_window_and_the_saver_off_again_once_back_under_the_line(self):
        sent = []
        notify = lambda key, text: sent.append(key) or ""  # noqa: E731
        self.keep(self.cfg, rows(0.40, 0.0080))
        for _ in range(2):
            dispatch_pace.tend(self.cfg, notify, NOW)
        self.assertEqual([k.split(":")[2] for k in sent], ["saver"])
        self.keep(self.cfg, rows(0.40, 0.0060))
        dispatch_pace.tend(self.cfg, notify, NOW)
        self.assertEqual(len(sent), 1)
        self.keep(self.cfg, rows(0.37, 0.0060))
        dispatch_pace.tend(self.cfg, notify, NOW)
        self.assertEqual([k.split(":")[2] for k in sent], ["saver", "saver-off"])
        self.assertFalse(json.loads(dispatch_pace.path(self.cfg).read_text(encoding="utf-8"))["saver"])

    def test_an_unknown_pace_or_an_off_key_writes_nothing_and_steps_nothing(self):
        for cfg, history in ((self.cfg, rows(0.40, 0.0080, end=NOW - timedelta(hours=5))),
                             (self.cfg._replace(pace=Pace()), rows(0.40, 0.0080))):
            with self.subTest(on=cfg.pace.on):
                self.keep(cfg, history)
                dispatch_pace.tend(cfg, lambda k, t: self.fail("told"), NOW)
                self.assertFalse(dispatch_pace.path(cfg).exists())
                self.assertEqual((dispatch_pace.slots(cfg, NOW), dispatch_saver.state(cfg, NOW)), (None, None))

    def test_the_halve_step_holds_items_past_half_the_slots_but_one_tagged_urgent(self):
        self.keep(self.cfg, rows(0.40, 0.0062))
        paced = dispatch_pace.slots(self.cfg, NOW)
        self.assertEqual(paced[0], 3)
        items = [dispatch_queue.parse_line(i, f"- t{i} [ready: sonnet high{tag}]")[0]
                 for i, tag in enumerate(("", "", "", "", " urgent"), 1)]
        got = [e.blocker for e in dispatch_queue.plan(items, [], 6, 9, paced=paced)[0]]
        self.assertEqual(got, [None, None, None, paced[1], None])

    def test_the_saver_step_turns_the_saver_on_by_itself_and_a_persons_saver_stands(self):
        self.keep(self.cfg, rows(0.40, 0.0080))
        got = dispatch_saver.state(self.cfg, NOW)
        self.assertEqual((got.source, got.until), (dispatch_saver.PACE, RESET))
        self.assertTrue(dispatch_saver.hold(self.cfg, NOW).urgent_ok)
        for data, want in (({"source": "until", "until": (NOW + timedelta(days=1)).isoformat(), "why": "mine"}, "until"),
                           ({"source": "off", "until": RESET.isoformat()}, None)):
            with self.subTest(source=data["source"]):
                dispatch_saver.path(self.cfg).write_text(json.dumps(data), encoding="utf-8")
                held = dispatch_saver.state(self.cfg, NOW)
                self.assertEqual(held.source if held else None, want)

    def test_the_pace_files_latch_holds_the_saver_only_in_its_own_window_and_stands_while_the_pace_is_unknown(self):
        before, gone = RESET - dispatch_pace.WEEK, NOW - timedelta(minutes=1)
        stale = rows(0.40, 0.0060, end=NOW - timedelta(hours=5))
        cases = (
            (RESET, rows(0.40, 0.0060), RESET),
            (before, rows(0.40, 0.0060), None),
            (RESET, stale, RESET),
            (RESET, [], RESET),
            (before, stale, None),
            (gone, rows(0.40, 0.0060, reset=gone), None),
        )
        for stored, history, want in cases:
            with self.subTest(stored=stored, kept=len(history)):
                self.keep(self.cfg, history)
                dispatch_pace.path(self.cfg).write_text(json.dumps({"reset": stored.isoformat(timespec="seconds"), "told": ["saver"],
                                                          "saver": True}), encoding="utf-8")
                held = dispatch_saver.state(self.cfg, NOW)
                self.assertEqual(held.until if held else None, want)
                if held:
                    self.assertEqual(held.source, dispatch_saver.PACE)

    def test_the_config_block_is_off_by_default_and_refuses_a_bad_point_factor_or_key(self):
        proj = mock.Mock(github="o/demo", coordination=None, owner=None)
        proj.name = "demo"
        base = {"client": "agent", "settings_flag": "--settings", "worktree_root": "trees"}
        parse = lambda pace: dispatch_config.parse({**base, **({} if pace is None else {"pace": pace})}, proj, self.root, self.root)  # noqa: E731
        self.assertEqual(parse(None).pace, Pace())
        got = parse({"on": True, "points": [["2027-01-06T21:00", 0.97], ["2027-01-03T18:00", 0.8]],
                     "metering": {"until": "2027-01-03T18:00", "factor": 0.5}, "target_usd": 400}).pace
        self.assertEqual((got.on, [s for _, s in got.points], got.metering_factor, got.target_usd), (True, [0.8, 0.97], 0.5, 400.0))
        for bad in ({"points": [["soon", 0.5]]}, {"points": [["2027-01-03T18:00", 1.5]]}, {"on": "yes"},
                    {"metering": {"until": "2027-01-03T18:00", "factor": 0}}, {"steps": []}, {"target_usd": -1}):
            with self.subTest(bad=bad), self.assertRaises(DispatchError):
                parse(bad)


class SpendTest(unittest.TestCase):
    def test_messages_count_once_at_their_last_copy_and_split_into_jobs_sessions_and_other(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            since = NOW - timedelta(days=1)

            def msg(mid, cwd, out, model="opus-5", at=NOW):
                return json.dumps({"type": "assistant", "timestamp": at.isoformat(), "cwd": cwd, "message": {
                    "id": mid, "model": model, "usage": {"input_tokens": 1_000_000, "output_tokens": out}}})
            (root / "p").mkdir()
            (root / "p" / "a.jsonl").write_text("\n".join((
                msg("m1", "X:\\Code\\repo", 0), msg("m1", "X:\\Code\\repo", 1_000_000),
                msg("m2", "X:/Code/wt/job-1", 0), msg("m3", "X:/Code/repo/trees/j", 0),
                msg("m4", "X:/elsewhere", 0), msg("m5", "X:/Code/repo", 0, model="fable"),
                msg("m6", "X:/Code/repo", 0, at=since - timedelta(hours=1)), "not json")), encoding="utf-8")
            os.utime(root / "p" / "a.jsonl", (NOW.timestamp(), NOW.timestamp()))
            (root / "p" / "old.jsonl").write_text(msg("m7", "X:/Code/repo", 0), encoding="utf-8")
            os.utime(root / "p" / "old.jsonl", (since.timestamp() - 60, since.timestamp() - 60))
            prices = (("opus", (("input", 4.0), ("output", 20.0))),)
            where = token_spend.places([("demo", "X:/Code/repo", "X:/Code/wt"), ("nest", "", "X:/Code/repo/trees")])
            got = token_spend.split(token_spend.messages(root, since), where, prices)
        self.assertEqual(got.usd, {("demo", "session"): 24.0, ("demo", "job"): 4.0, ("nest", "job"): 4.0, ("other", "other"): 4.0})
        self.assertEqual(dict(got.unpriced), {"fable": 1})


if __name__ == "__main__":
    unittest.main()
