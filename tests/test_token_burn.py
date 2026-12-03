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


if __name__ == "__main__":
    unittest.main()
