import clean_env  # noqa: F401  # isort: skip
import contextlib
import importlib.util
import io
import json
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
_spec = importlib.util.spec_from_file_location("token_burn", ROOT / "scripts" / "token_burn.py")
token_burn = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(token_burn)


def call(msg_id, stamp, context, blocks, **extra):
    return {"type": "assistant", "timestamp": stamp, **extra,
            "message": {"id": msg_id, "content": blocks,
                        "usage": {"input_tokens": 1, "cache_read_input_tokens": context - 1}}}


def user(stamp, content):
    return {"type": "user", "timestamp": stamp, "message": {"content": content}}


def tool(tool_id, name, **given):
    return {"type": "tool_use", "id": tool_id, "name": name, "input": given}


def result(tool_id, size):
    return {"type": "tool_result", "tool_use_id": tool_id, "content": "x" * size}


SESSION = [
    user("2026-12-01T00:00:00Z", "fix the build"),
    call("m1", "2026-12-01T00:00:01Z", 100, [{"type": "thinking", "thinking": "hm"}]),
    call("m1", "2026-12-01T00:00:02Z", 100, [tool("t1", "Read", file_path="a.py")]),
    user("2026-12-01T00:00:03Z", [result("t1", 60)]),
    {"type": "system", "timestamp": "2026-12-01T00:00:03Z", "message": "retrying"},
    call("m2", "2026-12-01T00:00:04Z", 300, [tool("t2", "Bash", command="git status"),
                                            tool("t3", "Bash", command="sed -n 1,5p a.py")]),
    user("2026-12-01T00:00:05Z", [result("t2", 20), result("t3", 20)]),
    user("2026-12-01T00:00:06Z", "<cross-session-message from=x>hi</cross-session-message>"),
    call("m3", "2026-12-01T00:00:07Z", 200, [tool("t4", "Bash", command="python agent_tools where Foo")]),
    call("s1", "2026-12-01T00:00:08Z", 9000, [tool("t5", "Read")], isSidechain=True),
    call("m4", "2026-12-02T00:00:00Z", 9000, [tool("t6", "Read")]),
]


class TokenBurnTests(unittest.TestCase):
    def test_counts_each_call_once_inside_the_window(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "s.jsonl"
            path.write_text("\n".join(json.dumps(e) for e in SESSION) + "\nnot json\n",
                            encoding="utf-8")
            (Path(tmp) / "s").mkdir()
            (Path(tmp) / "s" / "sub.jsonl").write_text(json.dumps(SESSION[1]), encoding="utf-8")
            out = io.StringIO()
            with contextlib.redirect_stdout(out):
                code = token_burn.main([tmp, "2026-12-01T00:00:00Z", "2026-12-01T12:00:00+00:00"])
        self.assertEqual(code, 0)
        self.assertEqual(out.getvalue().splitlines(), [
            "window 2026-12-01T00:00:00+00:00 to 2026-12-01T12:00:00+00:00; 1 main sessions",
            "calls 3; context per call median 200, p90 300; total input 600",
            "calls by trigger: user or other 1 (16.7% of input); tool result 1 (50.0% of input); "
            "peer message 1 (33.3% of input)",
            "tool calls 4; file reading 2 (50.0%: Read 1, Bash sed -n/grep/cat 1); "
            "agent_tools where 1",
            "tool result text 100 chars; file reading 80.0%"])

    def test_totals_price_each_bucket_by_the_longest_listed_prefix(self):
        def priced(msg_id, stamp, session, model, usage, speed="standard"):
            return session, {"type": "assistant", "timestamp": stamp, "message": {
                "id": msg_id, "model": model, "content": [], "usage": {**usage, "speed": speed}}}
        rows = [
            priced("a", "2026-12-01T18:00:00Z", "s1", "model-a-2",
                   {"input_tokens": 1_000_000, "output_tokens": 1_000_000,
                    "cache_read_input_tokens": 1_000_000, "cache_creation_input_tokens": 3_000_000,
                    "cache_creation": {"ephemeral_5m_input_tokens": 1_000_000,
                                       "ephemeral_1h_input_tokens": 2_000_000}}),
            priced("b", "2026-12-01T19:00:00Z", "s2", "model-a-1",
                   {"input_tokens": 1_000_000, "cache_creation_input_tokens": 1_000_000}, "fast"),
            priced("c", "2026-12-02T18:00:00Z", "s2", "unlisted", {"output_tokens": 5}),
        ]
        prices = {"prices": {"model-a": {"input": 1.0, "output": 10.0, "cache_read": 0.1},
                             "model-a-2": {"input": 2.0, "output": 20.0, "cache_read": 0.2}}}
        with tempfile.TemporaryDirectory() as tmp:
            for session, entry in rows:
                with (Path(tmp) / f"{session}.jsonl").open("a", encoding="utf-8") as f:
                    f.write(json.dumps(entry) + "\n")
            (Path(tmp) / "prices.json").write_text(json.dumps(prices), encoding="utf-8")
            tally = token_burn.Tally(token_burn.parse_time("2026-12-01T00:00:00Z"), None)
            for path in sorted(Path(tmp).glob("*.jsonl")):
                tally.session(path)
            table = token_burn.load_prices(Path(tmp) / "prices.json")
        days = token_burn.totals(tally, "day", table)
        sessions = token_burn.totals(tally, "session", table)
        local = [token_burn.parse_time(e["timestamp"]).astimezone().date().isoformat()
                 for _, e in rows]
        self.assertEqual([(d["day"], d["calls"], d["estimate_usd"], d["unpriced_calls"]) for d in days],
                         [(local[0], 2, 2 + 20 + 0.2 + 2 * 1.25 + 2 * 2 * 2 + 2 * (1 + 1.25), 0),
                          (local[2], 1, 0.0, 1)])
        self.assertEqual([(s["session"], s["cache_write_5m"], s["cache_write_1h"], s["estimate_usd"])
                          for s in sessions],
                         [("s1", 1_000_000, 2_000_000, 32.7), ("s2", 1_000_000, 0, 4.5)])


if __name__ == "__main__":
    unittest.main()
