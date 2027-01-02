"""The client's usage and availability (ADR-0201): rate limit events and error kinds read through the adapter, the hold over a window threshold with its urgent exception, the breaker two outage ends across jobs open and a window reset or a cheap check closes, the waiting end of a job, and a review stage that cannot run, each replayed against a fake client."""

import clean_env  # noqa: F401  # isort: skip
import contextlib
import json
import subprocess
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
    client_adapter,
    dispatch,
    dispatch_config,
    dispatch_end,
    dispatch_preread,
    dispatch_queue,
    dispatch_retry,
    dispatch_run,
    dispatch_safety_read,
    dispatch_state,
    dispatch_usage,
    dispatch_wait,
    pr_hand_check,
)
from tasks.dispatch_config import DispatchError, PreRead, SafetyRead  # noqa: E402
from tests import dispatch_fakes  # noqa: E402
from tests.dispatch_fakes import FakeClient, FakeHub, assistant, completed, make_config, raw_pull, with_hooks  # noqa: E402

HEAD = "a" * 40
NOW = datetime(2026, 12, 28, 12, 0).astimezone()


def limit_event(used=0.92, kind="five_hour", status="allowed", resets=None, overage=False, windows=None, **info) -> dict:
    """A rate limit event in the shape the client's stream gives (counted over its real logs): the used share of every
    window in `unifiedWindows` (here `kind` at `used`, or `windows` as given), the top-level `utilization` only when the window
    is past its warning mark (status allowed_warning), no share at all when `used` is None, and `info` as other fields."""
    at = int((resets or NOW + timedelta(hours=2)).timestamp())
    own = {"resetsAt": at, "status": status, **({} if used is None else {"utilization": used})}
    body = {"status": status, "resetsAt": at, "rateLimitType": kind, "isUsingOverage": overage,
            "unifiedWindows": {kind: own} if windows is None else windows}
    if status == "allowed_warning" and used is not None:
        body["utilization"] = used
    return {"type": "rate_limit_event", "rate_limit_info": {**body, **info}}


def error_result(text: str, **kw) -> dict:
    return {"type": "result", "subtype": "success", "is_error": True, "result": text, "total_cost_usd": 0.0,
            "usage": {"input_tokens": 3, "output_tokens": 1}, **kw}


OK_RESULT = {"type": "result", "subtype": "success", "is_error": False, "result": "Done.", "total_cost_usd": 0.1,
             "usage": {"input_tokens": 10, "output_tokens": 2}}


class Base(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.root = Path(self._tmp.name)
        self.cfg = make_config(self.root)
        self.sent = []

    def notify(self, key, text):
        self.sent.append((key, text))
        return text

    def log(self, *rows, name="s.log") -> Path:
        path = self.root / name
        path.write_text("".join(json.dumps(r) + "\n" for r in rows), encoding="utf-8")
        return path

    def record(self, item="x", **kw) -> dict:
        rec = dispatch_state.new_record(item, "task", "do it", "sonnet", "high", False, None)
        rec.update(kw)
        dispatch_state.write(self.cfg.state_dir, rec)
        return rec

    def outage(self, kind=client_adapter.SERVER, reset=None) -> client_adapter.Outage:
        return client_adapter.Outage(kind, "boom", reset)


class AdapterEvents(Base):
    client = client_adapter.of()

    def test_a_rate_limit_event_gives_its_window_and_a_percent_is_a_share(self):
        [got] = self.client.rate_limit(limit_event(0.92, "seven_day", "rejected"))
        self.assertEqual((got.kind, got.used, got.status, got.overage), ("seven_day", 0.92, "rejected", False))
        self.assertEqual(got.resets_at, datetime.fromtimestamp(int(NOW.timestamp()) + 7200).astimezone())
        for raw, share in ((92, 0.92), (1.02, 1.0), (1.5, 1.0), (100, 1.0), (0.5, 0.5)):
            with self.subTest(raw=raw):
                self.assertEqual(self.client.rate_limit(limit_event(raw))[0].used, share)
        in_ms = limit_event()
        info = in_ms["rate_limit_info"]
        info["resetsAt"] *= 1000
        info["unifiedWindows"]["five_hour"]["resetsAt"] *= 1000
        self.assertEqual(self.client.rate_limit(in_ms), self.client.rate_limit(limit_event()))
        for other in ({"type": "result"}, {"type": "rate_limit_event"}, "x", None):
            self.assertEqual(self.client.rate_limit(other), [])
        self.assertTrue(self.client.rate_limit(limit_event(overage=True))[0].overage)

    def test_every_window_of_the_event_is_read_with_its_own_share_reset_and_status(self):
        later = NOW + timedelta(days=3)
        both = limit_event(0.92, "seven_day", "allowed_warning", later, windows={
            "five_hour": {"utilization": 0.34, "resetsAt": int((NOW + timedelta(hours=2)).timestamp()), "status": "allowed"},
            "seven_day": {"utilization": 0.92, "resetsAt": int(later.timestamp()), "status": "allowed_warning"}})
        self.assertIn("utilization", both["rate_limit_info"])
        self.assertEqual([(w.kind, w.used, w.status, w.resets_at) for w in self.client.rate_limit(both)], [
            ("five_hour", 0.34, "allowed", self.client._when(int((NOW + timedelta(hours=2)).timestamp()))),
            ("seven_day", 0.92, "allowed_warning", self.client._when(int(later.timestamp())))])
        short = limit_event(0.95)
        self.assertNotIn("utilization", short["rate_limit_info"])
        self.assertEqual([(w.kind, w.used) for w in self.client.rate_limit(short)], [("five_hour", 0.95)])

    def test_an_event_with_no_unified_windows_is_read_from_its_top_level(self):
        old = limit_event(0.92, "seven_day", "allowed_warning")
        del old["rate_limit_info"]["unifiedWindows"]
        [got] = self.client.rate_limit(old)
        self.assertEqual((got.kind, got.used, got.status), ("seven_day", 0.92, "allowed_warning"))
        for bad in (None, "x", [], 3):
            old["rate_limit_info"]["unifiedWindows"] = bad
            with self.subTest(bad=bad):
                self.assertEqual([(w.kind, w.used) for w in self.client.rate_limit(old)], [("seven_day", 0.92)])

    def test_a_top_level_rejected_status_counts_for_the_window_the_event_names(self):
        week = {"utilization": 0.5, "resetsAt": int(NOW.timestamp()) + 99, "status": "allowed"}
        for name, windows in (("named window listed as allowed", {"five_hour": {"utilization": 0.97, "status": "allowed"}, "seven_day": week}),
                              ("named window missing", {"seven_day": week}), ("named window with no share", {"five_hour": {}})):
            with self.subTest(name):
                got = {w.kind: w for w in self.client.rate_limit(limit_event(None, "five_hour", "rejected", windows=windows))}
                self.assertEqual(got["five_hour"].status, "rejected")
                self.assertEqual(got["five_hour"].resets_at, datetime.fromtimestamp(int(NOW.timestamp()) + 7200).astimezone())
                self.assertEqual({k: w.status for k, w in got.items() if k != "five_hour"}, {"seven_day": "allowed"} if "seven_day" in windows else {})

    def test_only_the_five_hour_and_seven_day_windows_are_read_never_another_figure(self):
        figure = {"utilization": 0.99, "resetsAt": int(NOW.timestamp()) + 99, "status": "allowed_warning"}
        event = limit_event(0.3, windows={"five_hour": {"utilization": 0.3, "resetsAt": int(NOW.timestamp()) + 99, "status": "allowed"},
                                          "seven_day_overage_included": figure, "other": figure, "seven_day": "x"},
                            usageScopes={"opus": figure, "all": [figure]}, fastWeeklyPace=figure)
        self.assertEqual([(w.kind, w.used) for w in self.client.rate_limit(event)], [("five_hour", 0.3)])
        for field in ("usageScopes", "fastWeeklyPace", "unifiedWindows"):
            with self.subTest(only=field):
                bare = limit_event(None, "five_hour", "allowed", windows={}, **{field: figure})
                self.assertEqual([w.used for w in self.client.rate_limit(bare)], [])

    def test_the_stream_other_events_are_no_window_whatever_their_figures(self):
        figures = {"utilization": 0.99, "context_window_usage": 0.97, "contextUsage": {"percentage": 98}, "total_cost_usd": 40.0,
                   "usage": {"input_tokens": 900000, "output_tokens": 90000, "cache_read_input_tokens": 5000000}}
        events = [{"type": "assistant", "message": {"id": "m", "content": [], "usage": figures["usage"]}, **figures},
                  {"type": "result", "subtype": "success", "is_error": False, "result": "ok", **figures},
                  {"type": "system", "subtype": "init", **figures}]
        for event in events:
            with self.subTest(type=event["type"]):
                self.assertEqual(self.client.rate_limit(event), [])
        self.seen_by_dispatch(*events)
        self.assertEqual(dispatch_usage.read(self.cfg)["windows"], {})
        self.assertIsNone(dispatch_usage.hold(self.cfg, NOW))

    def seen_by_dispatch(self, *events):
        dispatch_usage.observe(self.cfg, [self.log(*events)], NOW)

    def test_the_windows_of_a_log_come_in_order(self):
        both = limit_event(0.7, "seven_day", windows={"five_hour": {"utilization": 0.6, "status": "allowed"},
                                                      "seven_day": {"utilization": 0.7, "status": "allowed"}})
        log = self.log(limit_event(0.5), {"type": "system"}, both)
        self.assertEqual([(w.kind, w.used) for w in self.client.windows(log)],
                         [("five_hour", 0.5), ("five_hour", 0.6), ("seven_day", 0.7)])
        self.assertEqual(self.client.windows(self.root / "gone.log"), [])

    def test_an_error_result_is_read_by_its_words(self):
        for text, kind in (("AI usage limit reached|1900000000", client_adapter.USAGE_LIMIT),
                           ("Credit balance is too low", client_adapter.USAGE_LIMIT),
                           ("Invalid API key · Please run /login", client_adapter.AUTH),
                           ("API Error: 401 authentication_error", client_adapter.AUTH),
                           ("API Error: 429 rate_limit_error", client_adapter.RATE),
                           ("API Error: 529 Overloaded", client_adapter.SERVER),
                           ("API Error: 500 Internal server error", client_adapter.SERVER),
                           ("API Error: Connection error. (fetch failed: ECONNRESET)", client_adapter.SERVER),
                           ("You've hit your limit · resets 3pm", client_adapter.USAGE_LIMIT)):
            with self.subTest(text=text):
                got = self.client.outage(self.log(error_result(text)))
                self.assertEqual(got.kind, kind)
        got = self.client.outage(self.log(error_result("AI usage limit reached|1900000000")))
        self.assertEqual(got.resets_at, datetime.fromtimestamp(1900000000).astimezone())

    def test_a_jobs_own_words_are_no_outage_unless_a_stream_error_agrees(self):
        for text in ("The mirror answered 500, so I stopped", "quota tests fail: see the log", "billing module: timed out",
                     "rate limit handling is broken in tasks/x.py", "fetch failed: ECONNRESET"):
            with self.subTest(text=text):
                self.assertIsNone(self.client.outage(self.log(error_result(text))))
        agreed = self.log({"type": "system", "subtype": "api_retry", "error_status": 503}, error_result("fetch failed: ECONNRESET"))
        self.assertEqual(self.client.outage(agreed).kind, client_adapter.SERVER)

    def test_a_retry_the_client_recovered_from_is_no_outage_of_a_later_end(self):
        retry = {"type": "system", "subtype": "api_retry", "error_status": 529, "error": "unknown"}
        for rows in ([retry, assistant("m1"), error_result("the model refused the tool")], [retry, assistant("m1")]):
            with self.subTest(result=len(rows) == 3):
                self.assertIsNone(self.client.outage(self.log(*rows)))

    def test_an_end_that_is_no_outage_is_none(self):
        for rows in ([OK_RESULT], [error_result("the model refused the tool")], [error_result("", subtype="error_max_turns")],
                     [{"type": "system"}], []):
            with self.subTest(rows=rows):
                self.assertIsNone(self.client.outage(self.log(*rows)))
        self.assertIsNone(self.client.outage(self.root / "gone.log"))
        recovered = self.log({"type": "assistant", "error": "server_error", "message": {"content": []}}, OK_RESULT)
        self.assertIsNone(self.client.outage(recovered))

    def test_a_stream_with_no_result_is_read_by_its_last_error_event(self):
        log = self.log(assistant("m1"), {"type": "system", "subtype": "api_retry", "error_status": 529, "error": "unknown"})
        self.assertEqual(self.client.outage(log).kind, client_adapter.SERVER)
        log = self.log({"type": "system", "subtype": "api_retry", "error_status": 401})
        self.assertEqual(self.client.outage(log).kind, client_adapter.AUTH)
        log = self.log({"type": "assistant", "error": "billing_error", "message": {"content": []}})
        self.assertEqual(self.client.outage(log).kind, client_adapter.USAGE_LIMIT)
        log = self.log({"type": "assistant", "error": "authentication_failed", "message": {"content": []}}, error_result("x"))
        self.assertEqual(self.client.outage(log).kind, client_adapter.AUTH)

    def test_a_rejected_window_turns_a_rate_error_into_a_usage_one_with_its_reset(self):
        reset = NOW + timedelta(hours=3)
        got = self.client.outage(self.log(limit_event(1.0, status="rejected", resets=reset), error_result("API Error: 429")))
        self.assertEqual((got.kind, got.resets_at), (client_adapter.USAGE_LIMIT, datetime.fromtimestamp(int(reset.timestamp())).astimezone()))
        for text, kind in (("API Error: 500", client_adapter.SERVER), ("API Error: 429", client_adapter.RATE)):
            with self.subTest(after_recovery=text):
                got = self.client.outage(self.log(limit_event(1.0, status="rejected", resets=reset), assistant("m1"),
                                                  error_result(text)))
                self.assertEqual((got.kind, got.resets_at), (kind, None))

    def test_a_read_that_prints_a_login_message_is_the_error_it_stands_for(self):
        def printed(text: str):
            return subprocess.CompletedProcess([], 1, text.encode("utf-8"), b"")
        with mock.patch("subprocess.run", return_value=printed("Invalid API key · Please run /login\n")):
            got = client_adapter.of().run_read(["agent"], "x", self.root, 5)
        self.assertEqual(client_adapter.of().result_outage(got).kind, client_adapter.AUTH)
        with mock.patch("subprocess.run", return_value=printed("garbage")), self.assertRaises(ValueError):
            client_adapter.of().run_read(["agent"], "x", self.root, 5)

    def test_the_client_has_the_rate_events_capability_and_a_check_line_without_tools(self):
        self.assertIn(client_adapter.RATE_EVENTS, client_adapter.of().capabilities)
        cmd = client_adapter.of().check_argv("agent", "haiku", 0.05)
        self.assertEqual(cmd[:6], ["agent", "-p", "--model", "haiku", "--output-format", "json"])
        self.assertEqual(cmd[-2:], ["--max-budget-usd", "0.05"])
        self.assertTrue({"Bash", "Edit", "Write", "Read"} <= set(cmd))


class Hold(Base):
    def seen(self, *events, at=NOW):
        dispatch_usage.observe(self.cfg, [self.log(*events)], at)

    def test_a_window_over_the_threshold_holds_new_jobs_until_it_resets(self):
        self.seen(limit_event(0.92))
        got = dispatch_usage.hold(self.cfg, NOW)
        self.assertTrue(got.urgent_ok)
        self.assertIn("0.92", got.why)
        self.assertIn("five_hour", got.why)
        self.assertEqual(got.until, NOW.replace(microsecond=0) + timedelta(hours=2))
        self.assertIsNone(dispatch_usage.hold(self.cfg, NOW + timedelta(hours=3)))

    def test_a_window_under_the_threshold_or_with_the_hold_off_or_in_overage_holds_nothing(self):
        self.seen(limit_event(0.89))
        self.assertIsNone(dispatch_usage.hold(self.cfg, NOW))
        self.seen(limit_event(0.95))
        self.assertIsNotNone(dispatch_usage.hold(self.cfg, NOW))
        self.assertIsNone(dispatch_usage.hold(self.cfg._replace(usage_hold=0.0), NOW))
        self.assertIsNotNone(dispatch_usage.hold(self.cfg._replace(usage_hold=0.9), NOW))
        self.seen(limit_event(0.95, overage=True))
        self.assertIsNone(dispatch_usage.hold(self.cfg, NOW))

    def test_the_newest_reading_of_a_window_wins_and_a_rejected_one_with_no_share_is_full(self):
        self.seen(limit_event(0.95))
        self.seen(limit_event(0.40))
        self.assertIsNone(dispatch_usage.hold(self.cfg, NOW))
        self.seen(limit_event(None, status="rejected"))
        self.assertIn("1.00", dispatch_usage.hold(self.cfg, NOW).why)

    def test_a_weekly_reading_of_both_windows_holds_on_each_ones_own_share(self):
        soon, later = NOW + timedelta(hours=2), NOW + timedelta(days=3)
        both = limit_event(0.92, "seven_day", "allowed_warning", later, windows={
            "five_hour": {"utilization": 0.34, "resetsAt": int(soon.timestamp()), "status": "allowed"},
            "seven_day": {"utilization": 0.92, "resetsAt": int(later.timestamp()), "status": "allowed_warning"}})
        for name, usage_hold, held in (("one share over the weekly only", 0.9, "seven_day"),
                                       ("weekly share above its use", {"seven_day": 0.95, "default": 0.9}, None),
                                       ("short share under its use", {"five_hour": 0.3, "seven_day": 0.95}, "five_hour"),
                                       ("both over, the later reset is named", {"five_hour": 0.3, "seven_day": 0.9}, "seven_day"),
                                       ("weekly off, short under", {"seven_day": 0}, None)):
            with self.subTest(name):
                cfg = self.cfg._replace(usage_hold=dispatch_config._usage({"usage_hold": usage_hold}, "demo"),
                                        usage_holds=dispatch_config._usage_windows({"usage_hold": usage_hold}, "demo"))
                dispatch_usage.path(cfg).unlink(missing_ok=True)
                dispatch_usage.observe(cfg, [self.log(both)], NOW)
                kept = dispatch_usage.read(cfg)["windows"]
                self.assertEqual({k: v["used"] for k, v in kept.items()}, {"five_hour": 0.34, "seven_day": 0.92})
                got = dispatch_usage.hold(cfg, NOW)
                self.assertEqual(got is None, held is None)
                if got:
                    self.assertIn(f"{held} usage window", got.why)

    def test_a_short_window_at_a_share_with_status_allowed_and_no_top_level_share_holds(self):
        event = limit_event(0.95, "five_hour", "allowed")
        self.assertNotIn("utilization", event["rate_limit_info"])
        self.seen(event)
        self.assertIn("five_hour usage window is 0.95", dispatch_usage.hold(self.cfg, NOW).why)

    def test_a_weekly_warning_does_not_hide_the_short_window_and_a_window_an_event_leaves_out_keeps_its_reading(self):
        week = {"seven_day": {"utilization": 0.5, "resetsAt": int((NOW + timedelta(days=3)).timestamp()), "status": "allowed_warning"}}
        self.seen(limit_event(0.95), limit_event(0.5, "seven_day", "allowed_warning", windows=week))
        kept = dispatch_usage.read(self.cfg)["windows"]
        self.assertEqual({k: v["used"] for k, v in kept.items()}, {"five_hour": 0.95, "seven_day": 0.5})
        self.assertIn("five_hour usage window is 0.95", dispatch_usage.hold(self.cfg, NOW).why)

    def test_a_share_of_another_figure_holds_nothing(self):
        figure = {"utilization": 0.99, "resetsAt": int((NOW + timedelta(hours=2)).timestamp()), "status": "allowed_warning"}
        short = {"utilization": 0.3, "resetsAt": figure["resetsAt"], "status": "allowed"}
        for name, event in (
                ("usageScopes", limit_event(0.3, usageScopes={"opus": figure}, windows={"five_hour": short})),
                ("fastWeeklyPace", limit_event(0.3, fastWeeklyPace=figure, windows={"five_hour": short})),
                ("seven_day_overage_included", limit_event(0.3, windows={"five_hour": short, "seven_day_overage_included": figure}))):
            with self.subTest(name):
                self.seen(event)
                self.assertIsNone(dispatch_usage.hold(self.cfg, NOW))
                self.assertEqual(list(dispatch_usage.read(self.cfg)["windows"]), ["five_hour"])

    def test_a_window_that_reset_is_dropped_from_the_file(self):
        self.seen(limit_event(0.95))
        dispatch_usage.observe(self.cfg, [], NOW + timedelta(hours=3))
        self.assertEqual(dispatch_usage.read(self.cfg)["windows"], {})

    def test_the_plan_holds_every_item_but_an_urgent_one_under_a_window_and_all_under_the_breaker(self):
        items = [dispatch_queue.parse_line(i, f"- {t} [ready: sonnet high {tag}]")[0]
                 for i, (t, tag) in enumerate((("plain", ""), ("hot", "urgent"), ("note", "report")), 1)]
        self.assertTrue(items[1].urgent and not items[0].urgent)
        plain = lambda usage: [e.blocker for e in dispatch_queue.plan(items, [], 3, 4, usage=usage)[0]]  # noqa: E731
        self.assertEqual(plain(None), [None, None, None])
        window = ("window is full", True)
        self.assertEqual(plain(window), ["window is full", None, "window is full"])
        down = ("client is down", False)
        self.assertEqual(plain(down), ["client is down"] * 3)

    def test_the_tag_takes_urgent_once_and_names_it_in_the_options(self):
        item, problem = dispatch_queue.parse_line(1, "- x [ready: sonnet high urgent urgent]")
        self.assertIsNone(item)
        self.assertIn("urgent", problem.fix)

    def test_the_start_gate_holds_a_resume_or_fix_round_the_same_way(self):
        gate = lambda job=None: dispatch_run.start_gate(self.cfg, [], lambda: None, lambda c: None, job=job)  # noqa: E731
        with mock.patch("tasks.stop_writes.reason", return_value=None):
            self.assertIsNone(gate())
            self.seen(limit_event(0.93, resets=datetime.now().astimezone() + timedelta(hours=2)), at=datetime.now().astimezone())
            self.assertIn("usage window", gate())
            self.assertIn("usage window", gate({"item": "x", "report": False}))
            self.assertIsNone(gate({"item": "x", "urgent": True}))
            dispatch_usage.strike(self.cfg, self.record("a"), self.outage(), None, NOW)
            dispatch_usage.strike(self.cfg, self.record("b"), self.outage(), None, NOW)
            self.assertIn("unavailable", gate({"item": "x", "urgent": True}))

    def test_the_config_key_takes_a_share_from_0_to_1(self):
        self.assertEqual(dispatch_config._usage({}, "demo"), 0.9)
        self.assertEqual(dispatch_config._usage({"usage_hold": 0}, "demo"), 0.0)
        self.assertEqual(dispatch_config._usage({"usage_hold": 0.8}, "demo"), 0.8)
        for bad in (True, -0.1, 1.5, "0.9", None):
            with self.subTest(bad=bad), self.assertRaises(DispatchError):
                dispatch_config._usage({"usage_hold": bad}, "demo")

    def test_each_window_kind_holds_at_its_own_share_and_a_number_is_every_window(self):
        weekly = {"seven_day": 0.97, "five_hour": 0.90}
        for name, usage_hold, windows, held in (
                ("weekly under its own higher share, short over its own", weekly, [("seven_day", 0.95), ("five_hour", 0.92)], "five_hour"),
                ("weekly under its own higher share holds nothing", weekly, [("seven_day", 0.95)], None),
                ("weekly at its share holds", weekly, [("seven_day", 0.97)], "seven_day"),
                ("short under its share holds nothing", weekly, [("five_hour", 0.89)], None),
                ("a kind with no share takes default", {"seven_day": 0.97, "default": 0.8}, [("five_hour", 0.85)], "five_hour"),
                ("a kind with no share and no default takes 0.9", {"seven_day": 0.97}, [("five_hour", 0.91), ("seven_day", 0.96)],
                 "five_hour"),
                ("a 0 share turns that window off only", {"seven_day": 0, "default": 0.9}, [("seven_day", 1.0), ("five_hour", 0.8)], None),
                ("a 0 share leaves the others", {"seven_day": 0, "default": 0.9}, [("seven_day", 1.0), ("five_hour", 0.95)], "five_hour"),
                ("a plain number is every window", 0.9, [("seven_day", 0.95)], "seven_day"),
                ("a plain number under it holds nothing", 0.9, [("seven_day", 0.85), ("five_hour", 0.85)], None),
                ("a plain 0 is off", 0, [("seven_day", 1.0), ("five_hour", 1.0)], None)):
            with self.subTest(name):
                cfg = self.cfg._replace(usage_hold=dispatch_config._usage({"usage_hold": usage_hold}, "demo"),
                                        usage_holds=dispatch_config._usage_windows({"usage_hold": usage_hold}, "demo"))
                dispatch_usage.path(cfg).unlink(missing_ok=True)
                for kind, used in windows:
                    self.seen(limit_event(used, kind))
                got = dispatch_usage.hold(cfg, NOW)
                self.assertEqual(got is None, held is None)
                if got:
                    self.assertIn(f"{held} usage window", got.why)
                    self.assertIn(f"share {cfg.usage_share(held):g}", got.why)

    def test_the_status_names_the_window_and_the_share_that_held(self):
        cfg = self.cfg._replace(usage_hold=0.9, usage_holds=(("seven_day", 0.97),))
        self.seen(limit_event(0.98, "seven_day"))
        line = dispatch_usage.lines(cfg, NOW)[0]
        self.assertIn("seven_day", line)
        self.assertIn("share 0.97", line)

    def test_a_bad_shape_is_refused_at_load_with_the_fix_named(self):
        for bad, key in (({"seven_day": 1.5}, "'seven_day'"), ({"seven_day": "0.9"}, "'seven_day'"), ({"seven_day": True}, "'seven_day'"),
                         ({"default": -0.1}, "'default'"), ({"": 0.5}, "''"), ({"default": None}, "'default'"),
                         ([0.9], None), (["seven_day"], None), ("seven_day", None)):
            with self.subTest(bad=bad), self.assertRaises(DispatchError) as caught:
                dispatch_config._usage({"usage_hold": bad}, "demo")
            message = str(caught.exception)
            self.assertIn("dispatch.usage_hold", message)
            if key:
                self.assertTrue(message.endswith(f"; {key}: each takes a share from 0 to 1 (a window kind as the client reports it, or default)"), message)
        for bad, key in (({"seven_day": 1.5}, "'seven_day'"), ({"five_hour": "0.9", "seven_day": 0.5}, "'five_hour'"),
                         ({"": 0.5}, "''"), ({"default": None}, "'default'")):
            with self.subTest(windows=bad), self.assertRaises(DispatchError) as caught:
                dispatch_config._usage_windows({"usage_hold": bad}, "demo")
            message = str(caught.exception).rsplit("; ", 1)[1]
            self.assertTrue(message.startswith(key + ": each takes a share from 0 to 1"), message)
        self.assertEqual(dispatch_config._usage({"usage_hold": {"seven_day": 0.97}}, "demo"), 0.9)
        self.assertEqual(dispatch_config._usage({"usage_hold": {"default": 0.8}}, "demo"), 0.8)
        self.assertEqual(dispatch_config._usage_windows({"usage_hold": {"seven_day": 0.97, "default": 0.8}}, "demo"),
                         (("seven_day", 0.97),))
        self.assertEqual(dispatch_config._usage_windows({"usage_hold": 0.8}, "demo"), ())


class Breaker(Base):
    def test_one_outage_end_opens_nothing_and_two_jobs_in_a_row_open_it_with_one_line(self):
        self.assertFalse(dispatch_usage.strike(self.cfg, self.record("a"), self.outage(), self.notify, NOW))
        self.assertIsNone(dispatch_usage.hold(self.cfg, NOW))
        self.assertTrue(dispatch_usage.strike(self.cfg, self.record("b"), self.outage(client_adapter.AUTH), self.notify, NOW))
        got = dispatch_usage.hold(self.cfg, NOW)
        self.assertFalse(got.urgent_ok)
        self.assertEqual(len(self.sent), 1)
        self.assertTrue(self.sent[0][0].startswith("dispatch:usage:open:"))
        self.assertIn("a and b", self.sent[0][1])
        self.assertFalse(dispatch_usage.strike(self.cfg, self.record("c"), self.outage(), self.notify, NOW))
        self.assertEqual(len(self.sent), 1)

    def test_the_same_job_twice_is_one_strike_and_a_job_that_ran_clean_ends_the_run(self):
        dispatch_usage.strike(self.cfg, self.record("a"), self.outage(), self.notify, NOW)
        dispatch_usage.strike(self.cfg, self.record("a", round=1), self.outage(), self.notify, NOW)
        self.assertIsNone(dispatch_usage.read(self.cfg)["breaker"])
        dispatch_usage.clear_streak(self.cfg)
        dispatch_usage.strike(self.cfg, self.record("b"), self.outage(), self.notify, NOW)
        self.assertIsNone(dispatch_usage.read(self.cfg)["breaker"])
        self.assertEqual(self.sent, [])

    def test_a_known_reset_is_the_breakers_end_and_a_status_line_says_why_and_until_when(self):
        reset = NOW + timedelta(hours=2)
        for item in ("a", "b"):
            dispatch_usage.strike(self.cfg, self.record(item), self.outage(client_adapter.USAGE_LIMIT, reset), self.notify, NOW)
        b = dispatch_usage.read(self.cfg)["breaker"]
        self.assertEqual(dispatch_usage._at(b["until"]), reset.replace(microsecond=0))
        line = dispatch_usage.lines(self.cfg, NOW)[0]
        self.assertIn("breaker open", line)
        self.assertIn("usage", line)
        self.assertIn(f"{reset:%a %H:%M}", line)
        self.assertIn(f"{reset:%a %H:%M}", self.sent[0][1])

    def _open(self, reset=None):
        for item in ("a", "b"):
            dispatch_usage.strike(self.cfg, self.record(item), self.outage(client_adapter.SERVER, reset), self.notify, NOW)
        self.sent.clear()

    def test_before_its_time_the_breaker_stays_and_a_cheap_check_after_it_closes_it_with_one_line(self):
        self._open()
        calls = []
        probe = lambda *a: calls.append(a) or OK_RESULT  # noqa: E731
        said = []
        dispatch_usage.tend(self.cfg, [], self.notify, said.append, probe, NOW + timedelta(minutes=1))
        self.assertEqual((calls, self.sent), ([], []))
        dispatch_usage.tend(self.cfg, [], self.notify, said.append, probe, NOW + timedelta(minutes=6))
        self.assertEqual(len(calls), 1)
        self.assertEqual(calls[0][1], dispatch_usage.CHECK_PROMPT)
        self.assertIn("--max-budget-usd", calls[0][0])
        self.assertIsNone(dispatch_usage.read(self.cfg)["breaker"])
        self.assertEqual(len(self.sent), 1)
        self.assertTrue(self.sent[0][0].startswith("dispatch:usage:close:"))
        self.assertIsNone(dispatch_usage.hold(self.cfg, NOW + timedelta(minutes=6)))

    def test_a_failed_check_keeps_it_open_and_each_wait_is_longer(self):
        self._open()
        down = lambda *a: error_result("API Error: 529 overloaded")  # noqa: E731
        at, waits = NOW + timedelta(minutes=6), []
        for _ in range(4):
            dispatch_usage.tend(self.cfg, [], self.notify, lambda s: None, down, at)
            b = dispatch_usage.read(self.cfg)["breaker"]
            waits.append(dispatch_usage._at(b["until"]) - at)
            at = dispatch_usage._at(b["until"])
        self.assertEqual(waits, [timedelta(minutes=m) for m in (10, 20, 40, 80)])
        self.assertEqual(self.sent, [])
        self.assertEqual(dispatch_usage.backoff(20), timedelta(minutes=dispatch_usage.BACKOFF_CAP_MIN))

    def test_a_check_that_raises_or_times_out_is_a_no(self):
        self._open()
        for exc in (subprocess.TimeoutExpired("agent", 5), OSError("no client"), ValueError("not json")):
            with self.subTest(exc=exc):
                def probe(*a, exc=exc):
                    raise exc
                self.assertFalse(dispatch_usage.check(self.cfg, probe))

    def test_a_window_that_reset_closes_the_breaker_with_no_check(self):
        reset = NOW + timedelta(hours=1)
        self._open(reset)
        boom = mock.Mock(side_effect=AssertionError("no check"))
        dispatch_usage.tend(self.cfg, [], self.notify, lambda s: None, boom, reset + timedelta(minutes=1))
        boom.assert_not_called()
        self.assertIsNone(dispatch_usage.read(self.cfg)["breaker"])
        self.assertEqual(len(self.sent), 1)

    def test_a_usage_file_that_cannot_be_written_leaves_the_breaker_as_it_was_and_the_fill_goes_on(self):
        reset, at = NOW + timedelta(hours=1), NOW + timedelta(hours=1, minutes=1)
        no_check = mock.Mock(side_effect=AssertionError("no check"))
        paths = (("reset", reset, no_check), ("check passed", None, lambda *a: OK_RESULT),
                 ("check failed", None, lambda *a: error_result("API Error: 529 overloaded")))
        fails = (("_write", PermissionError("in use")), ("_locked", TimeoutError("another update of usage.json is running")))
        for (path, when, probe), (name, exc) in [(p, f) for p in paths for f in fails]:
            with self.subTest(path=path, fails=name):
                self.cfg, said = make_config(self.root / f"{path}-{name}"), []
                self._open(when)
                before = dispatch_usage.read(self.cfg)["breaker"]
                with mock.patch.object(dispatch_usage, name, side_effect=exc):
                    dispatch_usage.tend(self.cfg, [], self.notify, said.append, probe, at)
                self.assertEqual((dispatch_usage.read(self.cfg)["breaker"], self.sent), (before, []))
                self.assertIn("left as it was", said[-1])

    def test_tend_reads_the_windows_of_the_recent_job_logs(self):
        log = self.log(limit_event(0.95, resets=datetime.now().astimezone() + timedelta(hours=1)))
        dispatch_usage.tend(self.cfg, [{"log": str(log)}, {"log": None}, {}], self.notify, lambda s: None)
        self.assertIsNotNone(dispatch_usage.hold(self.cfg))

    def test_a_usage_file_that_is_torn_reads_as_empty(self):
        dispatch_usage.path(self.cfg).parent.mkdir(parents=True, exist_ok=True)
        dispatch_usage.path(self.cfg).write_text("{not json", encoding="utf-8")
        self.assertEqual(dispatch_usage.read(self.cfg), {"windows": {}, "strikes": [], "breaker": None, "history": {}})
        self.assertIsNone(dispatch_usage.hold(self.cfg))


class Round(Base):
    """A whole job round against a fake client whose stream is replayed."""

    def run_round(self, item, stream, kind="task", code=1, rnd=0, dirty=False):
        self.cfg.repo.mkdir(parents=True, exist_ok=True)
        rec = dispatch_state.new_record(item, kind, "do it", "sonnet", "high", False, None, rnd)
        rec["lane"] = "dispatch1"
        if kind == "fix":
            rec.update(pr=7, head=HEAD, due="red")

        def git(args, **kw):
            if "worktree" in args and "add" in args:
                Path(args[args.index("add") + 3]).mkdir(parents=True, exist_ok=True)
            if dirty and "status" in args:
                return completed(" M src/a.py\n")
            return completed("")

        self.hub = FakeHub(raw_pull(7))
        with mock.patch("tasks.stop_writes.reason", return_value=None), \
                mock.patch("tasks.dispatch_job.footer", return_value="You are dispatch1.\n\nTask: x"):
            return dispatch_run.run_job(self.cfg, mock.Mock(profile=None), rec, self.hub, self.notify,
                                        run=with_hooks(git, self.cfg.repo / "hooks"), popen=lambda argv, **kw: FakeClient(stream, code))

    def test_a_job_the_client_ends_on_an_error_waits_with_no_retry_spent_and_its_worktree_kept(self):
        out = self.run_round("x", [assistant("m1", tool="Read", args={"file_path": "a"}), limit_event(0.5),
                                   error_result("API Error: 529 Overloaded")])
        self.assertEqual(out["state"], "waiting")
        self.assertIsNone(out.get("fault"))
        self.assertFalse(dispatch_state.spent(out))
        self.assertEqual(out["wait"]["kind"], client_adapter.SERVER)
        self.assertEqual(out["wait"]["tries"], 0)
        self.assertTrue(out["worktree"])
        self.assertIn("no retry is spent", out["note"])
        self.assertNotIn(("waiting", "failed"), {(out["state"], r["state"]) for r in dispatch_state.read_all(self.cfg.state_dir)})
        self.assertEqual(dispatch_retry.faulted([out]), [])
        self.assertEqual(self.sent, [])

    def test_a_died_client_with_no_result_and_a_usage_error_waits_for_the_reset(self):
        reset = datetime.now().astimezone() + timedelta(hours=2)
        out = self.run_round("x", [limit_event(1.0, status="rejected", resets=reset),
                                   {"type": "assistant", "error": "rate_limit", "message": {"id": "m", "content": []}}])
        self.assertEqual((out["state"], out["wait"]["kind"]), ("waiting", client_adapter.USAGE_LIMIT))
        self.assertEqual(dispatch_usage._at(out["wait"]["until"]), dispatch_usage._at(out["wait"]["reset"]))
        self.assertIsNotNone(dispatch_usage.hold(self.cfg))

    def test_two_jobs_in_a_row_open_the_breaker_once_and_a_round_ending_in_a_result_of_its_own_does_not(self):
        lines = lambda: [k.split(":")[2] for k, _ in self.sent if k.startswith("dispatch:usage")]  # noqa: E731
        for between, code in (([OK_RESULT], 0), ([error_result("", subtype="error_max_turns")], 1)):
            with self.subTest(code=code):
                self.cfg, self.sent = make_config(self.root / f"between{code}"), []
                self.run_round("a", [error_result("Invalid API key · Please run /login")])
                self.assertEqual(lines(), [])
                self.assertNotEqual(self.run_round("c", between, code=code)["state"], "waiting")
                self.run_round("b", [error_result("API Error: 500")])
                self.assertEqual(lines(), [])
                self.run_round("d", [error_result("API Error: 500")])
                self.assertEqual(lines(), ["open"])
                self.assertIsNotNone(dispatch_usage.read(self.cfg)["breaker"])

    def test_an_item_whose_rounds_wait_past_the_cap_fails_and_is_told_and_counts_again_after_a_round_of_its_own(self):
        stream, cap = [error_result("API Error: 529 Overloaded")], dispatch_usage.WAITS_MAX
        for between, code in ((stream, 1), ([OK_RESULT], 0)):
            with self.subTest(capped=code == 1):
                self.cfg, self.sent = make_config(self.root / f"cap{code}"), []
                for rnd in range(cap):
                    self.assertEqual(self.run_round("x", stream, rnd=rnd)["wait"]["ends"], rnd + 1)
                self.assertEqual(self.sent, [])
                out = self.run_round("x", between, code=code, rnd=cap)
                if code:
                    self.assertEqual((out["state"], out["fault"]), ("failed", "failed"))
                    self.assertIn(f"past the cap of {cap} waits", out["note"])
                    self.assertEqual([k for k, _ in self.sent], [f"dispatch:x:waits:{cap}"])
                else:
                    self.assertNotEqual(out["state"], "waiting")
                after = self.run_round("x", stream, rnd=cap + 1)
                self.assertEqual((after["state"], (after.get("wait") or {}).get("ends")), ("waiting", 1))

    def test_an_error_that_is_none_of_the_four_still_fails_and_keeps_its_retry(self):
        out = self.run_round("x", [assistant("m1")], code=2)
        self.assertEqual((out["state"], out["fault"]), ("failed", "failed"))

    def test_a_fix_round_that_waits_holds_its_pull_request_with_the_round_kept_over_a_dirty_tree_too(self):
        for dirty in (False, True):
            with self.subTest(dirty=dirty):
                self.cfg = make_config(self.root / f"dirty{dirty}")
                out = self.run_round("x", [error_result("API Error: 529 Overloaded")], kind="fix", dirty=dirty)
                self.assertEqual((out["state"], out["fix_due"], out["wait"]["kind"]), ("held", "red", client_adapter.SERVER))
                self.assertEqual((out.get("stop"), [c for c in self.hub.calls if c.startswith("disarm")]), (None, []))
                self.assertFalse(dispatch_state.spent(out))
                self.assertEqual(dispatch_retry.fix_due([out]), [out])
                self.assertIn("waits until", dispatch_usage.wait_left(out, datetime.now().astimezone()))
                self.assertIsNone(dispatch_usage.wait_left(out, datetime.now().astimezone() + timedelta(hours=9)))

    def test_the_waits_of_one_item_grow_round_after_round(self):
        first = self.run_round("x", [error_result("API Error: 529")])
        second = dispatch_usage.waiting_fields({"item": "x", "round": 1}, self.outage(), [first])
        third = dispatch_usage.waiting_fields({"item": "x", "round": 2}, self.outage(),
                                              [first, {"item": "x", "round": 1, "wait": second["wait"]}])
        self.assertEqual([first["wait"]["tries"], second["wait"]["tries"], third["wait"]["tries"]], [0, 1, 2])


class Resume(Base):
    def waiting(self, **wait) -> dict:
        base = {"kind": "server", "why": "boom", "since": dispatch_state.stamp(), "until": None, "reset": None, "tries": 0}
        return self.record("x", state="waiting", worktree=str(self.root), wait={**base, **wait})

    def pass_(self, rec, probe, at=NOW):
        said = []
        with mock.patch("tasks.stop_writes.reason", return_value=None), \
                mock.patch.object(dispatch_retry, "_resume_args", return_value=(rec, "n", {})), \
                mock.patch.object(dispatch_retry, "_round", return_value="x resumed") as rounds:
            checked = dispatch_wait.look(self.cfg, lambda: None, lambda c: None, probe, at)
            dispatch_wait.resume(self.cfg, [rec], said.append, None, None, lambda: None, lambda c: None, checked, at)
        return said, rounds

    def at(self, minutes):
        return (NOW + timedelta(minutes=minutes)).isoformat()

    def test_a_job_waits_until_its_time_and_then_a_cheap_check_starts_it(self):
        rec = self.waiting(until=self.at(10))
        probe = mock.Mock(return_value=OK_RESULT)
        said, rounds = self.pass_(rec, probe)
        self.assertIn("waits until", said[0])
        rounds.assert_not_called()
        probe.assert_not_called()
        said, rounds = self.pass_(rec, probe, NOW + timedelta(minutes=11))
        rounds.assert_called_once()
        probe.assert_called_once()
        self.assertEqual(said, ["x resumed"])

    def test_a_failed_check_puts_the_next_look_one_longer_wait_on_and_spends_nothing(self):
        rec = self.waiting(until=self.at(0))
        said, rounds = self.pass_(rec, mock.Mock(return_value=error_result("API Error: 529")))
        rounds.assert_not_called()
        self.assertEqual(rec["wait"]["tries"], 1)
        self.assertEqual(dispatch_usage._at(rec["wait"]["until"]), NOW + timedelta(minutes=10))
        self.assertEqual(rec["state"], "waiting")
        self.assertIn("cheap check failed", said[0])

    def test_a_window_that_reset_starts_the_job_with_no_check(self):
        rec = self.waiting(until=self.at(-5), reset=self.at(-5))
        probe = mock.Mock(side_effect=AssertionError("no check"))
        _, rounds = self.pass_(rec, probe)
        rounds.assert_called_once()

    def test_the_open_breaker_and_a_window_over_the_threshold_hold_the_resume(self):
        rec = self.waiting(until=self.at(-5))
        soon = datetime.now().astimezone() + timedelta(hours=2)
        dispatch_usage.observe(self.cfg, [self.log(limit_event(0.95, resets=soon))])
        said, rounds = self.pass_(rec, mock.Mock(return_value=OK_RESULT))
        rounds.assert_not_called()
        self.assertIn("usage window", said[0])

    def test_one_check_serves_every_waiting_job_of_the_pass(self):
        first, second = self.waiting(until=self.at(-1)), self.record("y", state="waiting", worktree=str(self.root),
                                                                       wait={"kind": "server", "until": self.at(-1)})
        probe = mock.Mock(return_value=OK_RESULT)
        with mock.patch("tasks.stop_writes.reason", return_value=None), \
                mock.patch.object(dispatch_retry, "_resume_args", return_value=(first, "n", {})), \
                mock.patch.object(dispatch_retry, "_round", return_value="ok") as rounds:
            checked = dispatch_wait.look(self.cfg, lambda: None, lambda c: None, probe, NOW)
            dispatch_wait.resume(self.cfg, [first, second], lambda s: None, None, None, lambda: None, lambda c: None, checked, NOW)
        probe.assert_called_once()
        self.assertEqual(rounds.call_count, 2)

    def test_only_a_task_that_waits_is_a_resume_and_a_person_may_drop_or_resume_it(self):
        task, fix = self.waiting(), self.record("f", kind="fix", state="held", pr=3)
        self.assertEqual(dispatch_wait.waiting([task, fix]), [task])
        self.assertIn("waiting", dispatch_retry.RESUMABLE)
        from tasks import dispatch_drop
        self.assertIn("waiting", dispatch_drop.DROPPABLE)


class Reads(Base):
    def setUp(self):
        super().setUp()
        self.tree = self.root / "trees" / "x"
        (self.tree / "src").mkdir(parents=True)
        (self.tree / "src" / "a.py").write_text("x = 1\n", encoding="utf-8")
        self.cfg = make_config(self.root, trunk="dev", pre_read=PreRead(), safety_read=SafetyRead(on=True))

    def git(self, head=HEAD):
        def run(argv, **kw):
            if argv[3:] == ["rev-parse", "HEAD"]:
                return subprocess.CompletedProcess(argv, 0, head + "\n", "")
            if argv[3] == "diff":
                return subprocess.CompletedProcess(argv, 0, "diff --git a/src/a.py b/src/a.py\n+x = 1\n", "")
            return subprocess.CompletedProcess(argv, 1, "", "unknown")
        return run

    def read(self, obj):
        rec = self.record("x", state="draft", pr=7, head=HEAD, worktree=str(self.tree))
        return rec, dispatch_preread.read(self.cfg, rec, 7, HEAD, self.tree, self.git(), lambda *a: obj)

    def test_a_pre_read_the_client_cannot_run_is_unavailable_never_clean_and_costs_nothing_to_retry(self):
        _, got = self.read(error_result("Invalid API key · Please run /login"))
        self.assertEqual((got["state"], got["outage"], got["findings"]), ("unavailable", "authentication", []))
        self.assertNotEqual(got["state"], dispatch_preread.CLEAN)
        self.assertIn("never counts as clean", got["note"])
        self.assertEqual(got["tries"], 0)
        self.assertGreater(dispatch_usage._at(got["next"]), datetime.now().astimezone())
        _, other = self.read(error_result("the model said no"))
        self.assertEqual(other["state"], "failed")

    def test_the_held_pull_request_is_never_armed_and_the_event_pass_lifts_it_once_a_read_has_run(self):
        hub = FakeHub(raw_pull(7, head=HEAD))
        rec = self.record("x", state="ready", pr=7, head=HEAD, worktree=str(self.tree))
        rec["pre_read"] = {"state": "unavailable", "head": HEAD, "outage": "server"}
        got = dispatch_end.settle(self.cfg, hub, rec, hub.view(7), [])
        self.assertEqual(got["state"], "held")
        self.assertIn("not clean", got["note"])
        self.assertNotIn("arm 7", hub.calls)
        rec["pre_read"] = {"state": "clean", "head": HEAD}
        self.assertEqual(dispatch_end.settle(self.cfg, hub, rec, hub.view(7), [])["state"], "armed")

    def test_a_pre_read_blocker_holds_the_arm_until_a_push_a_drop_or_a_hand_check_settles_it_and_a_concern_holds_nothing(self):
        blocker = {"file": "src/a.py", "line": 3, "problem": "x is never read.", "fix": "Read x in f.", "severity": "blocker"}
        moved = "b" * 40

        def check(body, *still):
            return {"repo": self.cfg.github, "pr": 7, "head": HEAD, "body": body, "blockers": list(still)}
        cases = [
            ("a blocker", [blocker], HEAD, {}, None, True),
            ("a read from before the severity is all blockers", [{**blocker, "severity": None}], HEAD, {}, None, True),
            ("concerns only", [{**blocker, "severity": "concern"}], HEAD, {}, None, False),
            ("a push that moved the head", [blocker], moved, {"head": moved}, None, False),
            ("a person's dispatch drop", [blocker], HEAD, {"state": "dropped"}, None, False),
            ("a hand check that names it settled", [blocker], HEAD, {}, check("src/a.py:3: x is read in f now."), False),
            ("a hand check with no blocker that says nothing of it", [blocker], HEAD, {}, check("Reads well."), True),
            ("a hand check that names another line", [blocker], HEAD, {}, check("src/a.py:30 is fine."), True),
            ("a hand check that leaves it open", [blocker], HEAD, {}, check("src/a.py:3 holds.", "src/a.py:3: x is never read"),
             True),
            ("a safety record, which its owner arms", [blocker], HEAD, {"safety": True}, None, False),
        ]
        for name, findings, head, change, hand, held in cases:
            with self.subTest(name):
                records = self.root / "records" / name.replace(" ", "-").replace(",", "").replace("'", "")
                if hand:
                    where = pr_hand_check._file(records, self.cfg.github, 7, HEAD)
                    where.parent.mkdir(parents=True)
                    where.write_text(json.dumps(hand), encoding="utf-8")
                hub = FakeHub(raw_pull(7, head=head))
                rec = {**self.record("x", state="ready", pr=7, head=HEAD), **change,
                       "pre_read": {"state": "findings", "head": HEAD, "findings": findings}}
                with mock.patch.dict("os.environ", {"LLMORCH_RECORDS_DIR": str(records)}), \
                        mock.patch.object(dispatch_end, "_safety", return_value={"state": "ready"}):
                    got = dispatch_end.settle(self.cfg, hub, rec, hub.view(7), [])
                self.assertEqual((got["state"] == "held", "arm 7" in hub.calls), (held, not held and not rec.get("safety")))
                if held:
                    self.assertIn("src/a.py:3", got["note"])
        self.assertIsNone(dispatch_preread.state_held(self.cfg.state_dir, None, self.cfg.github, 7, HEAD))
        (dispatch_state.jobs_dir(self.cfg.state_dir) / "y-0.json").write_text("{torn", encoding="utf-8")
        self.assertIn("cannot be read", dispatch_preread.state_held(self.cfg.state_dir, None, self.cfg.github, 7, HEAD))

    def test_a_safety_pull_request_is_held_without_disarming_the_owners_arm(self):
        hub = FakeHub(raw_pull(7, head=HEAD, armed="owner"))
        rec = self.record("x", state="armed", pr=7, head=HEAD, safety=True, intent="keep it true")
        rec["pre_read"] = {"state": "unavailable", "head": HEAD, "outage": "usage"}
        self.assertEqual(dispatch_end.settle(self.cfg, hub, rec, hub.view(7), [])["state"], "held")
        self.assertNotIn("disarm 7", hub.calls)

    def test_a_later_round_reads_again_and_a_head_that_moved_is_not_held(self):
        rec = self.record("x", state="draft", pr=7, head=HEAD)
        rec["pre_read"] = {"state": "unavailable", "head": HEAD}
        changes = {"pr": 7, "state": "draft"}
        self.assertTrue(dispatch_preread.due(self.cfg, rec, changes, []))
        self.assertFalse(dispatch_preread.due(self.cfg, rec, changes, [{**rec, "pre_read": {"state": "clean"}}]))
        self.assertTrue(dispatch_preread.due(self.cfg, rec, changes, [rec]))
        rec["head"] = "b" * 40
        self.assertIsNone(dispatch_preread.unavailable(rec))
        self.assertIn("pre-read unavailable", dispatch_preread.line({"pre_read": {"state": "unavailable", "cost": 0.0, "findings": []}}))

    def held(self, worktree=None):
        return self.record("x", state="held", pr=7, head=HEAD, worktree=worktree or str(self.tree),
                           pre_read={"state": "unavailable", "head": HEAD, "outage": "server"})

    def again(self, fresh, at=NOW, broken=False):
        settled, self.trees = [], []

        @contextlib.contextmanager
        def at_head(cfg, pr, head, run, what):
            if broken:
                raise DispatchError("git worktree add failed")
            self.trees.append((pr, head, what))
            yield self.tree
        with mock.patch.object(dispatch_preread, "read", return_value=dict(fresh)) as read:
            dispatch_wait.reread(self.cfg, lambda s: None, subprocess.run, settled.append, at, at_head)
        return read, settled, next(r for r in dispatch_state.read_all(self.cfg.state_dir) if r["item"] == "x")

    def test_the_fills_reread_reads_at_the_head_in_a_tree_of_its_own_and_settles_the_pull_request(self):
        self.held(worktree=str(self.root / "gone"))
        read, settled, rec = self.again({"state": "clean", "note": "clean: no finding", "head": HEAD})
        read.assert_called_once()
        self.assertEqual((settled, self.trees, rec["pre_read"]["state"]), ([7], [(7, HEAD, "pre-read")], "clean"))

    def test_a_reread_that_cannot_run_again_stays_held_and_skips_each_fill_until_a_longer_wait_is_over(self):
        self.held()
        gone = {"state": "unavailable", "note": "unavailable", "head": HEAD, "outage": "server"}
        at, waits = NOW, []
        for _ in range(3):
            read, settled, rec = self.again(gone, at)
            read.assert_called_once()
            self.assertEqual((settled, rec["pre_read"]["state"]), ([], "unavailable"))
            due = dispatch_usage._at(rec["pre_read"]["next"])
            waits.append(due - at)
            self.again(gone, due - timedelta(minutes=1))[0].assert_not_called()
            at = due
        self.assertEqual(waits, [timedelta(minutes=m) for m in (10, 20, 40)])

    def test_no_reread_runs_under_the_hold_and_a_tree_that_cannot_be_made_keeps_it_held(self):
        self.held()
        read, _, rec = self.again({"state": "clean", "note": "clean", "head": HEAD}, broken=True)
        read.assert_not_called()
        self.assertEqual((rec["pre_read"]["state"], rec["pre_read"]["tries"]), ("unavailable", 1))
        dispatch_usage.strike(self.cfg, {"item": "a", "round": 0}, self.outage(), None, NOW)
        dispatch_usage.strike(self.cfg, {"item": "b", "round": 0}, self.outage(), None, NOW)
        self.again({"state": "clean", "note": "clean", "head": HEAD}, NOW + timedelta(hours=9))[0].assert_not_called()

    def test_a_safety_read_the_client_cannot_run_is_unavailable_and_taken_again_not_called_done(self):
        pull = {"number": 7, "head": HEAD, "branch": "dispatch/x"}
        with mock.patch.object(dispatch_safety_read, "settings_of", return_value=self.root / "s.json"), \
                mock.patch.object(dispatch_safety_read, "base_of", return_value=("c" * 40, "full")):
            got = dispatch_safety_read.read(self.cfg, None, pull, ([], "", "none"), None, self.tree, self.git(),
                                            lambda *a: error_result("API Error: 429 rate_limit_error"))
        self.assertEqual((got["state"], got["outage"]), ("unavailable", "rate"))
        self.assertIsNone(dispatch_safety_read.draft(got))
        self.assertIn("unavailable", dispatch_safety_read.summary(got, None))
        marker = dispatch_safety_read.findings_path(self.cfg, 7, HEAD)
        marker.parent.mkdir(parents=True, exist_ok=True)
        marker.write_text(json.dumps({**got, "pr": 7}), encoding="utf-8")
        self.assertIsNone(dispatch_safety_read.held_by(self.cfg, marker, datetime.now().astimezone()))
        marker.write_text(json.dumps({"pr": 7, "head": HEAD, "state": "done"}), encoding="utf-8")
        self.assertIn("ended done", dispatch_safety_read.held_by(self.cfg, marker, datetime.now().astimezone()))

    def test_a_push_under_the_hold_holds_the_pull_request_and_the_fill_starts_its_read_once_the_client_is_back(self):
        rec = self.record("x", state="ready", pr=7, head=HEAD, safety=True, intent="keep it true")
        hub, starts, settled = FakeHub(raw_pull(7, head=HEAD)), [], []
        start = lambda args, log: starts.append(args) or 1  # noqa: E731
        soon = datetime.now().astimezone() + timedelta(hours=1)
        dispatch_usage.observe(self.cfg, [self.log(limit_event(0.95, resets=soon))])
        self.assertIn("not started", dispatch_safety_read.on_push(self.cfg, 7, start, hub))
        held = dispatch_end.settle(self.cfg, hub, rec, hub.view(7), [])
        self.assertEqual(held["state"], "held")
        self.assertTrue(held["note"].startswith(dispatch_safety_read.HELD))
        self.assertNotIn("disarm 7", hub.calls)
        dispatch_wait.safety_again(self.cfg, lambda s: None, start, settled.append, hub)
        self.assertEqual(starts, [])
        dispatch_usage.observe(self.cfg, [], soon + timedelta(minutes=1))
        dispatch_wait.safety_again(self.cfg, lambda s: None, start, settled.append, hub)
        self.assertEqual(starts, [["safety-read", "7", "--head", HEAD]])
        self.record("x", state="held", pr=7, head=HEAD, safety=True, note=held["note"])
        dispatch_safety_read.findings_path(self.cfg, 7, HEAD).write_text(json.dumps({"pr": 7, "head": HEAD, "state": "done"}),
                                                                         encoding="utf-8")
        dispatch_wait.safety_again(self.cfg, lambda s: None, start, settled.append, hub)
        self.assertEqual((len(starts), settled), (1, [7]))

    def test_a_safety_read_that_cannot_run_again_starts_again_only_once_a_longer_wait_is_over(self):
        self.record("x", state="held", pr=7, head=HEAD, safety=True, intent="keep it true")
        hub, starts = FakeHub(raw_pull(7, head=HEAD, labels=("safety",))), []
        gone = {"pr": 7, "head": HEAD, "state": "unavailable", "outage": "server", "note": "unavailable: boom"}

        @contextlib.contextmanager
        def at_head(*a, **kw):
            yield self.tree

        def detached_read_in_place(args, log):
            starts.append(args)
            with mock.patch.object(dispatch_safety_read, "tree_at", at_head), \
                    mock.patch.object(dispatch_safety_read, "read", return_value=dict(gone)):
                dispatch_safety_read.command(self.cfg, 7, args[3], None, False, lambda s: None, hub)
            return 1
        start = detached_read_in_place
        self.assertIn("started", dispatch_safety_read.on_push(self.cfg, 7, start, hub))
        waits = []
        for n in range(3):
            got, now = dispatch_safety_read.marker(self.cfg, 7, HEAD), datetime.now().astimezone()
            due = dispatch_usage._at(got["next"])
            waits.append((got["tries"], round((due - now).total_seconds() / 60)))
            dispatch_wait.safety_again(self.cfg, lambda s: None, start, lambda pr: None, hub, due - timedelta(minutes=1))
            self.assertEqual(dispatch_safety_read.on_push(self.cfg, 7, start, hub, due - timedelta(minutes=1)), "")
            self.assertEqual(len(starts), n + 1)
            dispatch_wait.safety_again(self.cfg, lambda s: None, start, lambda pr: None, hub, due + timedelta(seconds=1))
            self.assertEqual(len(starts), n + 2)
        self.assertEqual(waits, [(0, 5), (1, 10), (2, 20)])


class Locks(Base):
    """The fill's work that waits on the client runs with the start lock free."""

    def lock_free(self, *a, **kw):
        try:
            with dispatch_state.start_lock(self.cfg.state_dir, wait_s=0):
                self.free.append(True)
        except TimeoutError:
            self.free.append(False)

    def test_the_fills_cheap_checks_and_reread_run_with_the_start_lock_free(self):
        past = datetime.now().astimezone() - timedelta(hours=1)

        def breaker():
            for item in ("a", "b"):
                dispatch_usage.strike(self.cfg, {"item": item, "round": 0}, self.outage(), None, past)

        def waiting():
            self.record("w", state="waiting", worktree=str(self.root), wait={"kind": "server", "until": past.isoformat()})

        def held_read():
            self.record("r", state="held", pr=7, head=HEAD, worktree=str(self.root),
                        pre_read={"state": "unavailable", "head": HEAD, "outage": "server"})

        @contextlib.contextmanager
        def at_head(*a, **kw):
            yield self.root
        gone = {"state": "unavailable", "note": "unavailable", "head": HEAD, "outage": "server"}
        for name, setup in (("breaker", breaker), ("resume", waiting), ("reread", held_read)):
            with self.subTest(name):
                self.cfg, self.free = make_config(self.root / name), []
                setup()
                with mock.patch("tasks.stop_writes.reason", return_value=None), \
                        mock.patch("tasks.dispatch.lines_of", return_value=[]), \
                        mock.patch.object(dispatch_usage, "check", side_effect=lambda *a: self.lock_free() or False), \
                        mock.patch.object(dispatch_preread, "read", side_effect=lambda *a, **k: self.lock_free() or dict(gone)), \
                        mock.patch.object(dispatch_preread, "keep"), mock.patch.object(dispatch_safety_read, "tree_at", at_head):
                    dispatch.fill(self.cfg, lambda s: None, popen=mock.Mock(), run=lambda *a, **k: completed(), free=lambda: 64.0,
                                  hub=FakeHub(raw_pull(7, head=HEAD)), notify=self.notify)
                self.assertEqual(self.free, [True])


def setUpModule():
    dispatch_fakes.unguarded()


if __name__ == "__main__":
    unittest.main()
