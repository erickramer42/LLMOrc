import contextlib
import importlib.util
import io
import json
import subprocess
import sys
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
_spec = importlib.util.spec_from_file_location("main_pull", ROOT / "scripts" / "main_pull.py")
main_pull = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(main_pull)

HEAD, TARGET = "a" * 40, "b" * 40
GREEN = [{"databaseId": 7, "status": "completed", "conclusion": "success", "headSha": TARGET}]
CLAIM = {"tasks": [{"task_id": "task_20261203_000000_abcdef", "worker": "stdio"}]}


class FakeRun:
    def __init__(self):
        self.replies = {
            ("git", "symbolic-ref"): (0, "dev"),
            ("git", "fetch"): (0, ""),
            ("git", "rev-parse", "HEAD"): (0, HEAD),
            ("git", "rev-parse", "origin/dev"): (0, TARGET),
            ("git", "merge-base"): (0, ""),
            ("gh", "run"): (0, json.dumps(GREEN)),
            ("git", "diff"): (0, "README.md\ntasks/pr_watch.py"),
            ("tasks", "list"): (0, json.dumps({"tasks": []})),
            ("git", "merge", "--ff-only"): (0, ""),
        }
        self.calls = []

    def __call__(self, args, env=None):
        self.calls.append((args, env))
        key = tuple(args[2:4]) if args[0] == sys.executable else None
        for prefix, (code, out) in self.replies.items():
            if key == prefix or tuple(args[:len(prefix)]) == prefix:
                if isinstance(code, Exception):
                    raise code
                return subprocess.CompletedProcess(args, code, out, "boom" if code else "")
        raise AssertionError(f"unexpected command {args}")

    def ran(self, *prefix):
        return [env for args, env in self.calls if tuple(args[:len(prefix)]) == prefix]


class MainPullTests(unittest.TestCase):
    def test_pulls_only_when_safe(self):
        mcp_change = (0, "mcp_server/task_tools.py\nREADME.md")
        board_change = (0, "tasks/board.py")
        claimed = (0, json.dumps(CLAIM))
        cases = [
            ("plain pull", {}, "pulled aaaaaaaaaaaa..bbbbbbbbbbbb (2 files, CI run 7 passed); "
                               "no server restart"),
            ("restart named", {("git", "diff"): mcp_change},
             "restart the MCP servers for mcp_server/task_tools.py"),
            ("board reloads", {("git", "diff"): board_change},
             "board code changed (tasks/board.py): servers reload it"),
            ("claims ignored for other files", {("tasks", "list"): claimed}, "no server restart"),
            ("up to date", {("git", "rev-parse", "origin/dev"): (0, HEAD)},
             "up to date at aaaaaaaaaaaa"),
            ("refused: wrong branch", {("git", "symbolic-ref"): (0, "main")}, "is on main"),
            ("refused: fetch failed", {("git", "fetch"): (1, "")}, "git fetch origin failed: boom"),
            ("refused: diverged", {("git", "merge-base"): (1, "")}, "not a fast-forward"),
            ("refused: merge-base error", {("git", "merge-base"): (128, "")}, "exit 128"),
            ("refused: no run", {("gh", "run"): (0, "[]")}, "no push CI run"),
            ("refused: other sha", {("gh", "run"): (0, json.dumps([dict(GREEN[0], headSha=HEAD)]))},
             "no push CI run"),
            ("refused: running", {("gh", "run"): (0, json.dumps([dict(GREEN[0], status="in_progress",
                                                                     conclusion="")]))},
             "CI run 7 for bbbbbbbbbbbb is in_progress"),
            ("refused: rerun failed", {("gh", "run"): (0, json.dumps(
                GREEN + [dict(GREEN[0], databaseId=9, conclusion="failure")]))}, "CI run 9"),
            ("refused: gh failed", {("gh", "run"): (1, "")}, "gh run list failed"),
            ("refused: gh missing", {("gh", "run"): (OSError("no gh"), "")}, "gh run list could not run"),
            ("refused: gh garbage", {("gh", "run"): (0, "not json")}, "printed no JSON"),
            ("refused: server claimed", {("git", "diff"): mcp_change, ("tasks", "list"): claimed},
             "mcp_server/task_tools.py change while tasks are claimed: "
             "task_20261203_000000_abcdef (stdio)"),
            ("refused: board claimed", {("git", "diff"): board_change, ("tasks", "list"): claimed},
             "tasks/board.py change while"),
            ("refused: claims unreadable", {("git", "diff"): board_change,
                                            ("tasks", "list"): (1, "")}, "list failed"),
            ("refused: claims malformed", {("git", "diff"): board_change,
                                           ("tasks", "list"): (0, "{}")}, "no tasks field"),
            ("refused: merge failed", {("git", "merge", "--ff-only"): (1, "")}, "git merge --ff-only"),
        ]
        for name, over, expected in cases:
            with self.subTest(name):
                run = FakeRun()
                run.replies.update(over)
                out = io.StringIO()
                with contextlib.redirect_stdout(out):
                    code = main_pull.main([], run)
                line = out.getvalue()
                self.assertEqual(line.count("\n"), 1, line)
                self.assertIn(expected, line)
                refused = name.startswith("refused")
                self.assertEqual(code, 1 if refused else 0)
                merges = run.ran("git", "merge", "--ff-only")
                tried = name == "refused: merge failed" or not refused and name != "up to date"
                self.assertEqual([e["LLMORC_MAIN_PULL"] for e in merges], ["1"] if tried else [])

    def test_board_code_matches_the_board_hash(self):
        from tasks import board
        read = []
        real = Path.read_bytes

        def record(path):
            read.append(path.resolve().relative_to(ROOT).as_posix())
            return real(path)

        with mock.patch.object(Path, "read_bytes", record):
            board._code_hash()
        self.assertEqual(sorted(read), sorted(main_pull.BOARD_CODE))


if __name__ == "__main__":
    unittest.main()
