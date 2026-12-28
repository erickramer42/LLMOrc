"""The core-macos result the nightly release arm reads (scripts/release_macos.py): an older result carries to dev's head only when the path rule flags no portability path between them, else a macOS run on dev is asked for, and the arm never goes on with macOS red, running or unknown."""

import clean_env  # noqa: F401  # isort: skip
import contextlib
import io
import json
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from scripts import release_macos

DISPATCH = ["workflow", "run", "macos.yml", "--repo", "o/r", "--ref", "dev"]


def check(conclusion, started="2026-12-28T01:00:00Z", name="core-macos", status="completed"):
    return {"name": name, "status": status, "conclusion": conclusion if status == "completed" else None,
            "started_at": started}


class Gh:
    def __init__(self, runs, fail=False, total=None):
        self.runs, self.fail, self.total, self.calls = runs, fail, total, []

    def __call__(self, args):
        self.calls.append(args)
        if args[0] == "workflow":
            return subprocess.CompletedProcess(args, 0, "", "")
        if self.fail:
            return subprocess.CompletedProcess(args, 1, "", "HTTP 502")
        sha = args[-1].split("/commits/")[1].split("/")[0]
        mine = self.runs.get(sha, [])
        body = {"total_count": self.total or len(mine), "check_runs": mine}
        return subprocess.CompletedProcess(args, 0, json.dumps(body), "")


class Dev(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = tmp.name
        self.git = ["git", "-C", self.root, "-c", "user.email=ci@example.invalid", "-c", "user.name=ci"]
        subprocess.run(self.git[:3] + ["init", "-q"], check=True)
        self.base = self.commit("README.md", "r\n")

    def commit(self, path, body):
        Path(self.root, path).parent.mkdir(parents=True, exist_ok=True)
        Path(self.root, path).write_text(body, encoding="utf-8")
        subprocess.run(self.git + ["add", "-A"], check=True)
        subprocess.run(self.git + ["commit", "-qm", path], check=True)
        return subprocess.run(self.git + ["rev-parse", "HEAD"], check=True, capture_output=True,
                              text=True).stdout.strip()

    def arm(self, gh, head):
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            code = release_macos.main(["o/r", head], gh, self.root)
        return code, out.getvalue().strip()

    def test_a_pass_at_dev_head_arms_and_asks_nothing(self):
        for runs in ([check("success")], [check("success", name="macos / core-macos")],
                     [check("failure", "2026-12-28T01:00:00Z"), check("success", "2026-12-28T02:00:00Z")]):
            with self.subTest(runs=runs):
                gh = Gh({self.base: runs})
                self.assertEqual(self.arm(gh, self.base), (0, "core-macos passed at dev's head"))
                self.assertNotIn(DISPATCH, gh.calls)

    def test_an_older_pass_carries_when_no_portability_path_changed(self):
        head = self.commit("tasks/plain.py", "x = 1\n")
        gh = Gh({self.base: [check("success")], head: [check("skipped")]})
        self.assertEqual(self.arm(gh, head),
                         (0, f"core-macos passed at {self.base[:12]}, and no portability path changed up to {head[:12]}"))
        self.assertNotIn(DISPATCH, gh.calls)

    def test_a_portability_change_since_the_newest_result_asks_for_a_run_and_does_not_arm(self):
        for path, body in (("tasks/dispatch_push_guard.py", "x = 1\n"), ("tasks/plain.py", "import sys\nx = sys.platform\n"),
                           (".github/workflows/x.yml", "a: 1\n")):
            with self.subTest(path=path):
                self.setUp()
                head = self.commit(path, body)
                gh = Gh({self.base: [check("success")]})
                code, line = self.arm(gh, head)
                self.assertEqual(code, 1)
                self.assertEqual(line, f"core-macos is success at {self.base[:12]}, and a portability path changed "
                                       "since: macOS asked to run on dev, the next run arms")
                self.assertEqual(gh.calls[-1], DISPATCH)

    def test_no_result_or_a_canceled_one_asks_for_a_run(self):
        gh = Gh({})
        self.assertEqual(self.arm(gh, self.base),
                         (1, "no core-macos result on the last 1 dev commits: macOS asked to run on dev, the next run arms"))
        self.assertEqual(gh.calls[-1], DISPATCH)
        gh = Gh({self.base: [check("cancelled")]})
        self.assertEqual(self.arm(gh, self.base)[0], 1)
        self.assertEqual(gh.calls[-1], DISPATCH)

    def test_the_stop_switch_holds_the_ask_for_a_run(self):
        gh = Gh({})
        stopped = release_macos.stop_writes.WritesStopped("release-pr macOS run refused: STOP_WRITES is set")
        with mock.patch.object(release_macos.stop_writes, "check", side_effect=stopped):
            code, line = self.arm(gh, self.base)
        self.assertEqual((code, line), (1, "no core-macos result on the last 1 dev commits; no macOS run asked for: "
                                           "release-pr macOS run refused: STOP_WRITES is set"))
        self.assertNotIn(DISPATCH, gh.calls)

    def test_red_or_running_never_arms_and_asks_for_nothing(self):
        for runs, want in (([check("failure")], "core-macos is failure at dev's head: fix it or rerun it"),
                           ([check("success", "2026-12-28T01:00:00Z"), check("timed_out", "2026-12-28T02:00:00Z")],
                            "core-macos is timed_out at dev's head"),
                           ([check(None, status="in_progress")], "core-macos is in_progress at dev's head: the next run arms")):
            with self.subTest(want=want):
                gh = Gh({self.base: runs})
                code, line = self.arm(gh, self.base)
                self.assertEqual(code, 1)
                self.assertTrue(line.startswith(want), line)
                self.assertNotIn(DISPATCH, gh.calls)

    def test_an_unknown_result_never_arms_and_asks_for_nothing(self):
        for gh in (Gh({}, fail=True), Gh({self.base: [check("success")]}, total=101)):
            with self.subTest(fail=gh.fail):
                code, line = self.arm(gh, self.base)
                self.assertEqual(code, 1)
                self.assertTrue(line.startswith("core-macos is unknown: "), line)
                self.assertNotIn(DISPATCH, gh.calls)
        self.assertEqual(self.arm(Gh({}), "no-such-ref")[0], 1)


if __name__ == "__main__":
    unittest.main()
