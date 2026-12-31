import clean_env  # noqa: F401  # isort: skip
import contextlib
import importlib.util
import io
import json
import re
import tempfile
import unittest
from collections import Counter
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
_spec = importlib.util.spec_from_file_location("token_split", ROOT / "scripts" / "token_split.py")
token_split = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(token_split)
token_burn = token_split.token_burn

PRICES = {"model-a": (10.0, 50.0, 1.0)}
PROJECTS = {"alpha": ["alpha"], "beta": ["beta", "bravo"]}
MEASURE, JOB = re.compile(token_split.MEASURE_DEFAULT), re.compile(token_split.JOB_DEFAULT)
ANCHOR = datetime(2026, 12, 9, 21, tzinfo=timezone.utc)
EMPTY = {"input": 0, "cache_write_5m": 0, "cache_write_1h": 0, "cache_read": 0, "output": 0}


def utc(*parts):
    return datetime(*parts, tzinfo=timezone.utc)


def entry(msg_id, stamp, cwd, context, output=0, model="model-a-2"):
    return {"type": "assistant", "timestamp": stamp, "cwd": cwd,
            "message": {"id": msg_id, "model": model,
                        "usage": {"input_tokens": 0, "cache_read_input_tokens": context, "output_tokens": output}}}


def put(folder, name, entries):
    path = Path(folder) / name
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("\n".join(json.dumps(e) for e in entries) + "\n", encoding="utf-8")


class SplitTests(unittest.TestCase):
    def test_kind_and_project_of_a_folder(self):
        cases = [
            ("X:\\Code\\alpha", False, ("alpha", "session")),
            ("X:/Code/Alpha-dispatch-wt/fix-1", False, ("alpha", "job")),
            ("X:/Code/alpha", True, ("alpha", "delegate")),
            ("X:/Code/alpha-dispatch-wt/m92-run", False, ("alpha", "measurement")),
            ("X:/Code/deny-measure-dev/bravo", False, ("beta", "measurement")),
            ("X:/Code/alpha-dispatch-wt/m92-run", True, ("alpha", "measurement")),
            ("C:/Temp/tmp-1", False, ("other", "session")),
            ("", False, ("other", "session")),
        ]
        for cwd, nested, want in cases:
            with self.subTest(cwd=cwd, nested=nested):
                self.assertEqual(token_split.classify(cwd, nested, PROJECTS, MEASURE, JOB), want)

    def test_weeks_run_from_the_anchor_both_ways(self):
        cases = [(utc(2026, 12, 9, 21), utc(2026, 12, 9, 21)), (utc(2026, 12, 16, 20, 59), utc(2026, 12, 9, 21)),
                 (utc(2026, 12, 16, 21), utc(2026, 12, 16, 21)), (utc(2026, 12, 9, 20), utc(2026, 12, 2, 21))]
        for when, want in cases:
            with self.subTest(when=when):
                self.assertEqual(token_split.week_start(when, ANCHOR), want)

    def test_reads_each_call_once_and_splits_spend_above_200k(self):
        with tempfile.TemporaryDirectory() as tmp:
            put(tmp, "p/a.jsonl", [
                entry("m1", "2026-12-10T00:00:00Z", "X:/alpha", 100_000),
                entry("m2", "2026-12-10T00:00:01Z", "X:/alpha", 300_000),
                entry("m2", "2026-12-10T00:00:02Z", "X:/alpha", 300_000, output=10),
                entry("m3", "2026-12-10T00:00:03Z", "X:/alpha", 5, model="<synthetic>"),
                entry("old", "2026-12-01T00:00:00Z", "X:/alpha", 1),
                {"type": "user", "timestamp": "2026-12-10T00:00:04Z"}])
            put(tmp, "p/a/nested/b.jsonl", [entry("s1", "2026-12-10T01:00:00Z", "X:/alpha", 400_000)])
            put(tmp, "p/b.jsonl", [entry("m1", "2026-12-10T00:00:00Z", "X:/alpha", 100_000)])
            found = list(token_split.calls(Path(tmp), utc(2026, 12, 9), None, PROJECTS, MEASURE, JOB))
            self.assertEqual(sorted((c.kind, c.context) for c in found),
                             [("delegate", 400_000), ("session", 5), ("session", 100_000), ("session", 300_000)])
            cells, models, unpriced = token_split.tally(found, [], PRICES, ANCHOR)
        week = utc(2026, 12, 9, 21)
        session = cells[(week, "alpha", "session")]
        self.assertAlmostEqual(session.usd, 0.1 + 0.3 + 0.0005, places=6)
        self.assertEqual(token_split.share(session), "75%")
        self.assertEqual(token_split.share(cells[(week, "alpha", "delegate")]), "100%")
        self.assertEqual(dict(unpriced), {})
        self.assertAlmostEqual(models[(week, "alpha", "model-a-2")], 0.1 + 0.3 + 0.0005 + 0.4, places=6)

    def test_a_model_with_no_price_is_named_and_a_placeholder_costs_nothing(self):
        cases = [("<synthetic>", 0.0), ("model-a-9", 0.0), ("model-b-1", None), (None, None)]
        for model, want in cases:
            with self.subTest(model=model):
                self.assertEqual(token_burn.estimate_usd(PRICES, model, EMPTY), want)
        found = [token_split.Call(utc(2026, 12, 10), "alpha", "session", "model-b-1", EMPTY, False, 1)]
        self.assertEqual(dict(token_split.tally(found, [], PRICES, ANCHOR)[2]), {"model-b-1": 1})

    def test_pool_reads_and_replay_reads_have_dollars_and_no_size(self):
        with tempfile.TemporaryDirectory() as tmp:
            ledger = Path(tmp) / "alpha.costs.jsonl"
            rows = [{"time": "2026-12-10T00:00:00+00:00", "cost_usd": 2.5, "model": "m"},
                    {"time": "2026-12-10T00:00:00+00:00", "cost_usd": 1.0, "model": "m", "route": "m60"},
                    {"time": "2026-12-10T00:00:00+00:00", "cost_usd": 4.0, "route": "uncopied"},
                    {"time": "2026-12-01T00:00:00+00:00", "cost_usd": 9.0}, {"cost_usd": 1}]
            ledger.write_text("\n".join(json.dumps(r) for r in rows) + "\nnot json\n", encoding="utf-8")
            read, bad = token_split.pool_rows("alpha", ledger, utc(2026, 12, 9), None)
            self.assertEqual(bad, 2)
            self.assertEqual(token_split.pool_rows("alpha", Path(tmp) / "none", utc(2026, 12, 9), None), ([], 0))
        cells, _, _ = token_split.tally([], read, PRICES, ANCHOR)
        week = utc(2026, 12, 9, 21)
        self.assertEqual({k[2]: round(c.usd, 2) for k, c in cells.items()}, {"pool read": 6.5, "measurement": 1.0})
        self.assertEqual(token_split.share(cells[(week, "alpha", "pool read")]), "n/a")

    def test_a_replay_read_in_a_measurement_cell_is_not_counted_as_spend_below_200k(self):
        week = utc(2026, 12, 9, 21)
        found = [token_split.Call(utc(2026, 12, 10), "alpha", "measurement", "model-a-2",
                                  dict(EMPTY, cache_read=300_000), False, 300_000),
                 token_split.Call(utc(2026, 12, 10), "alpha", "measurement", "model-a-2",
                                  dict(EMPTY, cache_read=100_000), False, 100_000)]
        read = [(utc(2026, 12, 10), "alpha", "measurement", "m", 6.0)]
        cells, _, _ = token_split.tally(found, read, PRICES, ANCHOR)
        cell = cells[(week, "alpha", "measurement")]
        self.assertAlmostEqual(cell.usd, 6.4, places=6)
        self.assertEqual(token_split.share(cell), "75%")
        lines = token_split.report(cells, {}, Counter(), {}, utc(2026, 12, 20), [])
        self.assertTrue(any("all sized" in line and line.rstrip().endswith("75%") for line in lines), lines)

    def test_report_prints_each_week_beside_its_weekly_spend_before(self):
        with tempfile.TemporaryDirectory() as tmp:
            put(tmp, "p/a.jsonl", [entry("m1", "2026-12-10T00:00:00Z", "X:/alpha", 300_000),
                                   entry("m2", "2026-12-11T00:00:00Z", "X:/beta-dispatch-wt/x", 1000)])
            prices = Path(tmp) / "prices.json"
            prices.write_text(json.dumps({"prices": {"model-a": {"input": 10, "output": 50, "cache_read": 1000}}}),
                              encoding="utf-8")
            out = io.StringIO()
            with contextlib.redirect_stdout(out):
                code = token_split.main(["2026-12-09T21:00:00Z", "--until", "2026-12-12T00:00:00Z",
                                         "--transcripts", tmp, "--prices", str(prices), "--project", "alpha=alpha",
                                         "--project", "beta=beta", "--before", "alpha=100-150"])
        self.assertEqual(code, 0)
        text = out.getvalue()
        self.assertIn("alpha: $300 (before the limits doubled $100 to $150 a week: 2.0x its top)", text)
        self.assertRegex(text, r"session\s+\$\s+300\s+100%\s+1 calls\s+above 200k context: 100%")
        self.assertRegex(text, r"beta: \$1\n\s+job")
        self.assertIn("by model: model-a-2 $300", text)
        self.assertIn("model-a-2 as model-a 10/50/1000", text)

    def test_before_takes_a_name_and_a_range(self):
        self.assertEqual(token_split.parse_before(["a=590-925", "b=3"]), {"a": (590.0, 925.0), "b": (3.0, 3.0)})
        for bad in ("a", "a=", "=1-2", "a=x-2", "a=5-2", "a=0-2"):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                token_split.parse_before([bad])


if __name__ == "__main__":
    unittest.main()
