"""agent_tools.prompt_wait: a session left on an unanswered tool_use is listed with its command and wait."""

import clean_env  # noqa: F401  # isort: skip
import json
import sys
import tempfile
import unittest
from datetime import datetime, timezone
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from agent_tools import prompt_wait  # noqa: E402

NOW = datetime.now(timezone.utc)


def stamp(minutes: float) -> str:
    return datetime.fromtimestamp(NOW.timestamp() - minutes * 60, timezone.utc).isoformat().replace("+00:00", "Z")


def use(tool_id: str, minutes: float, command: str) -> dict:
    return {"type": "assistant", "timestamp": stamp(minutes), "message": {"content": [
        {"type": "tool_use", "id": tool_id, "name": "Bash", "input": {"command": command}}]}}


def result(tool_id: str, minutes: float) -> dict:
    return {"type": "user", "timestamp": stamp(minutes), "message": {"content": [
        {"type": "tool_result", "tool_use_id": tool_id, "content": "ok"}]}}


def said(minutes: float) -> dict:
    return {"type": "user", "timestamp": stamp(minutes), "message": {"content": "go on"}}


def started(tool_id: str, minutes: float) -> dict:
    return {"type": "call-started", "timestamp": stamp(minutes), "toolUseId": tool_id, "name": "Bash"}


class WaitingTests(unittest.TestCase):
    def read(self, *rows: dict) -> list[str]:
        with tempfile.TemporaryDirectory() as tmp:
            head = {"type": "user", "timestamp": stamp(30), "message": {"content": [{"type": "text", "text": "You are lane7 now"}]}}
            (Path(tmp) / "abc12345.jsonl").write_text("\n".join(json.dumps(r) for r in (head, *rows)), encoding="utf-8")
            return prompt_wait.waiting([tmp], r"^You are (lane\d+)\b", NOW)

    def test_the_last_unanswered_call_is_listed_with_its_lane_command_and_wait(self):
        self.assertEqual(self.read(use("a", 9, "ls"), result("a", 8), use("b", 5, "git push origin dev")),
                         ["lane7 waits 5m: Bash git push origin dev"])

    def test_an_answered_interrupted_or_fresh_call_is_not_listed(self):
        cases = {"answered": [use("a", 9, "ls"), result("a", 8)],
                 "interrupted": [use("a", 9, "ls"), said(8)],
                 "fresh": [use("a", 0.2, "ls")]}
        for name, rows in cases.items():
            with self.subTest(name):
                self.assertEqual(self.read(*rows), [])

    def test_a_call_that_has_started_is_running_not_a_prompt_and_another_unstarted_call_still_is(self):
        self.assertEqual(self.read(use("a", 9, "git push origin HEAD"), started("a", 9)), [])
        self.assertEqual(self.read(use("a", 9, "git push origin HEAD"), started("other", 9)),
                         ["lane7 waits 9m: Bash git push origin HEAD"])
        both = {"type": "assistant", "timestamp": stamp(7), "message": {"content": [
            {"type": "tool_use", "id": "p", "name": "Bash", "input": {"command": "git push origin HEAD"}},
            {"type": "tool_use", "id": "q", "name": "Bash", "input": {"command": "rm -rf build"}}]}}
        self.assertEqual(self.read(both, started("p", 7)), ["lane7 waits 7m: Bash rm -rf build"])


if __name__ == "__main__":
    unittest.main()
