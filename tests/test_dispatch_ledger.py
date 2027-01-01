"""A job's usage ledger (tasks/dispatch_ledger.py) and the cost view that reads it (tasks/cost_view.py)."""

import clean_env  # noqa: F401  # isort: skip
import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from tasks import client_adapter, cost_view, dispatch_budget, dispatch_job, dispatch_ledger  # noqa: E402
from tasks.dispatch_env import Files  # noqa: E402
from tests.dispatch_fakes import FakeClient, make_config  # noqa: E402

LINE_KEYS = {"id", "model", "usage", "tools", "start", "end", "sub"}
TOOL_KEYS = {"name", "bytes", "s", "wait_s"}
USAGE_KEYS = {"input_tokens", "output_tokens", "cache_read_input_tokens", "cache_creation_input_tokens"}
PRICES = (("haiku", (("cache_creation", 1.25), ("cache_read", 0.1), ("input", 1.0), ("output", 5.0))),
          ("opus", (("cache_creation", 18.75), ("cache_read", 1.5), ("input", 15.0), ("output", 75.0))))
PLANTED = ("planted-text-9f3", "planted-arg-7c1", "C:/planted/path-2b8", "planted-result-5d4")
TURNS = 2300


def turn(n: int):
    """One main-chain message of the recorded shape: two stream rows of one id (the first holds the usage when the message
    began, the second its final output), a tool call, its result, and every third turn a helper's message."""
    usage = {"input_tokens": 3, "cache_creation_input_tokens": 500 + n % 7, "cache_read_input_tokens": 20000 + 10 * n}
    call = f"call{n}"
    tool = {"type": "tool_use", "id": call, "name": "Bash", "input": {"command": f"echo {PLANTED[1]} {PLANTED[2]} {n}"}}
    text = {"type": "text", "text": PLANTED[0] + " " + "x" * 400}
    rows = [{"type": "assistant", "message": {"id": f"m{n}", "model": "m-opus-5", "usage": {**usage, "output_tokens": 1}, "content": [text]}},
            {"type": "assistant", "message": {"id": f"m{n}", "model": "m-opus-5", "usage": {**usage, "output_tokens": 100 + n % 13}, "content": [tool]}}]
    if n % 3 == 0:
        rows.append({"type": "assistant", "parent_tool_use_id": "outer", "message": {
            "id": f"h{n}", "model": "m-haiku-5", "usage": {"input_tokens": 50, "output_tokens": 40, "cache_read_input_tokens": 900},
            "content": [{"type": "text", "text": PLANTED[0]}]}})
    rows.append({"type": "user", "message": {"content": [{"type": "tool_result", "tool_use_id": call,
                                                          "content": [{"type": "text", "text": PLANTED[3] + "y" * 900}]}]}})
    return rows


def priced_by_hand(n_turns: int) -> float:
    total = 0.0
    for n in range(n_turns):
        total += (3 * 15.0 + (100 + n % 13) * 75.0 + (500 + n % 7) * 18.75 + (20000 + 10 * n) * 1.5) / 1e6
        if n % 3 == 0:
            total += (50 * 1.0 + 40 * 5.0 + 900 * 0.1) / 1e6
    return total


class Keeping(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.log = self.root / "log" / "item-1.stream.log"

    def run_client(self, events, **kw):
        files = Files(self.root / "s.json", None, self.root / "d.json")
        return dispatch_job.run_client(make_config(self.root, prices=PRICES), {"model": "opus", "effort": "low", "branch": "dispatch/x"},
                                       "dispatch1", self.root, "go", self.log, files, popen=lambda *a, **k: FakeClient(events),
                                       kill=lambda p: None, poll_s=0.01, **kw)

    def lines(self):
        return [json.loads(line) for line in dispatch_ledger.path_of(self.log).read_text(encoding="utf-8").splitlines()]

    def test_the_ledger_beside_the_log_names_the_stream_log_it_belongs_to(self):
        for name, ledger in (("a.stream.log", "a.usage.jsonl"), ("a.log", "a.usage.jsonl"), ("a", "a.usage.jsonl"), (".log", ".log.usage.jsonl")):
            with self.subTest(name):
                self.assertEqual(dispatch_ledger.path_of(Path("x") / name), Path("x") / ledger)

    def test_a_stream_past_the_log_cap_gives_a_ledger_of_every_message_priced_within_one_percent_of_the_result(self):
        events = [row for n in range(TURNS) for row in turn(n)]
        total = priced_by_hand(TURNS)
        events.append({"type": "result", "subtype": "success", "total_cost_usd": total, "usage": {}})
        self.run_client(events)
        self.assertEqual(dispatch_job.LOG_CAP, 2_000_000)
        self.assertLessEqual(self.log.stat().st_size, dispatch_job.LOG_CAP)
        self.assertLess(self.log.read_text(encoding="utf-8").count('"type": "assistant"'), 2 * TURNS)
        lines = self.lines()
        self.assertEqual(len(lines), TURNS + len(range(0, TURNS, 3)))
        self.assertEqual(len({line["id"] for line in lines}), len(lines))
        view = cost_view.job(self.log, PRICES)
        self.assertEqual((view["source"], view["messages"], view["unpriced"]), ("ledger", len(lines), 0))
        self.assertAlmostEqual(view["cost_usd"], total, delta=total / 100)
        self.assertAlmostEqual(sum(view["cost_split"].values()), view["cost_usd"], places=3)
        self.assertEqual(set(view["by_tool"]), {"Bash"})
        dispatch_ledger.path_of(self.log).unlink()
        fallback = cost_view.job(self.log, PRICES)
        self.assertEqual((fallback["source"], fallback["wall_s"]), ("log", None))
        self.assertLess(fallback["messages"], len(lines))

    def test_a_line_holds_only_the_listed_keys_and_nothing_a_person_or_a_tool_said(self):
        self.run_client([row for n in range(6) for row in turn(n)])
        written = dispatch_ledger.path_of(self.log).read_text(encoding="utf-8")
        for planted in PLANTED:
            self.assertNotIn(planted, written)
        lines = self.lines()
        self.assertGreater(len(lines), 6)
        for line in lines:
            self.assertLessEqual(set(line), LINE_KEYS)
            self.assertLessEqual(set(line["usage"]), USAGE_KEYS)
            for tool in line["tools"]:
                self.assertLessEqual(set(tool), TOOL_KEYS)
                self.assertEqual(tool["bytes"], 900 + len(PLANTED[3]))
        self.assertEqual(sorted({k for line in lines for k in line}), sorted(LINE_KEYS))
        self.assertEqual(self.lines()[0]["usage"]["output_tokens"], 100)

    def test_the_ledger_keys_and_prices_are_the_clients_and_the_budgets(self):
        self.assertEqual(set(dispatch_ledger.USAGE_KEYS), set(client_adapter.USAGE) | {client_adapter.CACHE_READ})
        self.assertEqual(dispatch_ledger.PRICED, client_adapter.PRICED)
        self.assertEqual(dispatch_ledger.SUBAGENT_TOOLS, dispatch_budget.SUBAGENT_TOOLS)
        self.assertEqual(dispatch_ledger.price_of(PRICES, "m-haiku-5"), dispatch_budget.price_of(PRICES, "m-haiku-5"))

    def test_a_ledger_that_cannot_be_written_never_stops_the_job_and_is_said_once(self):
        events = [row for n in range(4) for row in turn(n)] + [{"type": "result", "total_cost_usd": 0.1}]
        for label, patch in (
            ("not opened", mock.patch.object(dispatch_ledger, "path_of", return_value=self.log / "x.usage.jsonl")),
            ("lost mid-stream", mock.patch.object(dispatch_ledger.Ledger, "_write", side_effect=OSError("disk full"))),
        ):
            with self.subTest(label), patch:
                out = self.run_client(events)
                self.assertEqual((out.code, out.stop), (0, None))
                self.assertIn("the usage ledger could not be written", out.ledger_error)
                self.assertEqual(self.log.read_text(encoding="utf-8").count("\n"), len(events))
        self.assertEqual(self.run_client([turn(0)[0]]).ledger_error, "")

    def test_one_message_of_several_rows_waits_and_unanswered_tools_split_a_jobs_time_and_spend(self):
        clock = {"now": 0.0, "idle": 0.0}
        ledger = dispatch_ledger.Ledger(self.log.with_name("t.usage.jsonl"), 0.0, lambda now: clock["idle"])
        usage = {"input_tokens": 1_000_000, "output_tokens": 0}

        def say(at, event, idle=None):
            clock["idle"] = clock["idle"] if idle is None else idle
            ledger.feed(event, at)

        def call(mid, ids, at):
            return {"type": "assistant", "message": {"id": mid, "model": "m-opus-5", "usage": usage,
                                                     "content": [{"type": "tool_use", "id": i, "name": n, "input": {}} for i, n in ids]}}

        def result(i, size):
            return {"type": "user", "message": {"content": [{"type": "tool_result", "tool_use_id": i, "content": "z" * size}]}}
        say(10.0, call("a", [("a1", "Read")], 10.0))
        say(11.0, call("a", [("a2", "Bash")], 11.0))
        say(12.0, result("a1", 30))
        say(112.0, result("a2", 4000), idle=40.0)
        say(115.0, call("b", [("b1", "Task")], 115.0))
        say(116.0, {"type": "assistant", "parent_tool_use_id": "b1", "message": {"id": "s", "model": "m-haiku-5", "usage": usage, "content": []}})
        say(120.0, {"type": "assistant", "message": {"id": "c", "model": "m-opus-5", "usage": usage, "content": []}})
        ledger.close()
        self.assertEqual(ledger.error, "")
        lines = {line["id"]: line for line in map(json.loads, ledger.path.read_text(encoding="utf-8").splitlines())}
        self.assertEqual(list(lines), ["a", "b", "s", "c"])
        self.assertEqual([t["name"] for t in lines["a"]["tools"]], ["Read", "Bash"])
        self.assertEqual([(t["bytes"], t["s"], t["wait_s"]) for t in lines["a"]["tools"]], [(30, 2.0, 0.0), (4000, 101.0, 40.0)])
        self.assertEqual((lines["a"]["start"], lines["a"]["end"]), (0.0, 11.0))
        self.assertEqual(lines["b"]["tools"], [{"name": "Task"}])
        self.assertEqual(lines["s"]["sub"], True)
        self.assertNotIn("sub", lines["c"])
        self.assertEqual((lines["c"]["start"], lines["c"]["end"]), (112.0, 120.0))
        view = cost_view.job(self.log.with_name("t.stream.log"), PRICES)
        self.assertEqual(view["source"], "ledger")
        self.assertEqual(view["cost_split"], {"model": 16.0, "tool": 15.0, "wait": 15.0})
        self.assertEqual(view["by_tool"], {"Read": 7.5, "Bash": 7.5, "Task": 15.0})
        self.assertEqual(view["wall_s"], {"model": 11.0 + 0.0 + 0.0 + 3.0 + 8.0, "tool": 2.0 + 61.0, "wait": 40.0})

    def test_rows_of_two_parallel_helpers_interleaved_keep_one_line_per_message_and_each_helpers_own_last_input(self):
        ledger = dispatch_ledger.Ledger(self.log.with_name("p.usage.jsonl"))
        usage = {"input_tokens": 1_000_000, "output_tokens": 0}

        def row(parent, mid):
            return {"type": "assistant", "parent_tool_use_id": parent, "message": {"id": mid, "model": "m-haiku-5", "usage": usage, "content": []}}
        ledger.feed({"type": "assistant", "message": {"id": "m", "model": "m-opus-5", "usage": usage, "content": [
            {"type": "tool_use", "id": "t1", "name": "Task", "input": {}}, {"type": "tool_use", "id": "t2", "name": "Task", "input": {}}]}}, 10.0)
        for at, parent, mid in ((11.0, "t1", "x"), (12.0, "t2", "y"), (13.0, "t1", "x"), (14.0, "t2", "y")):
            ledger.feed(row(parent, mid), at)
        ledger.feed({"type": "user", "parent_tool_use_id": "t1", "message": {"content": []}}, 15.0)
        ledger.feed(row("t1", "z"), 16.0)
        ledger.feed(row("t2", "w"), 17.0)
        ledger.close()
        self.assertEqual(ledger.error, "")
        lines = [json.loads(line) for line in ledger.path.read_text(encoding="utf-8").splitlines()] if ledger.path else []
        self.assertEqual(sorted(line["id"] for line in lines), ["m", "w", "x", "y", "z"])
        by_id = {line["id"]: line for line in lines}
        self.assertEqual([(i, by_id[i]["start"], by_id[i]["end"]) for i in "xyzw"], [("x", 11.0, 13.0), ("y", 12.0, 14.0), ("z", 15.0, 16.0), ("w", 17.0, 17.0)])
        self.assertEqual({i: by_id[i].get("sub") for i in "mxyzw"}, {"m": None, "x": True, "y": True, "z": True, "w": True})


if __name__ == "__main__":
    unittest.main()
