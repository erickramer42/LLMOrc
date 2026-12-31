"""agent_tools changes: what differs from the caller's last call, an unread source never unchanged, the action file's age."""

import clean_env  # noqa: F401  # isort: skip
import argparse
import contextlib
import io
import json
import os
import sys
import tempfile
import unittest
from datetime import datetime, timezone
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from agent_tools import changes  # noqa: E402
from tasks import dispatch_config  # noqa: E402

NOW = datetime(2026, 12, 30, 12, 0, tzinfo=timezone.utc)
SINCE = "2026-12-30T11:00:00Z"


def item(pr: int, move: str = "checks", state: str = "waiting on checks", since: str = SINCE) -> dict:
    return {"key": f"#{pr}", "what": "pull", "pr": pr, "head": "a" * 40, "draft": False, "move": move,
            "need": "wait for its checks", "state": state, "since": since}


class StableTest(unittest.TestCase):
    def test_a_row_differs_only_when_its_content_does(self):
        same = [
            ("pr-actions", "#606 waits on the checks for 59 min (since 2026-12-30 11:01): wait; waiting on checks",
             "#606 waits on the checks for 1 h 0 min (since 2026-12-30 11:01): wait; waiting on checks"),
            ("dispatch", "uds fix1 running #606 12m denied 2", "uds fix1 running #606 13m denied 2"),
            ("questions", "uds asked 2 h 0 min ago: which one?", "uds asked 2 h 1 min ago: which one?"),
            ("prompts", "lane waits 3m: Bash git push", "lane waits 4m: Bash git push"),
            ("orphans", "worktree a 1 uncommitted path, idle 73 h: commit it", "worktree a 1 uncommitted path, idle 74 h: commit it"),
        ]
        for name, before, after in same:
            with self.subTest(name=name):
                self.assertEqual(changes.stable(name, before), changes.stable(name, after))
        different = [
            ("pr-actions", "#606 waits on the checks for 5 min: wait; a", "#606 waits on the author for 5 min: wait; a"),
            ("dispatch", "uds fix1 running #606 12m", "uds fix1 ready #606 12m"),
            ("dispatch", "uds fix1 running #606 12m", "uds fix2 running #606 12m"),
        ]
        for name, before, after in different:
            with self.subTest(name=name, before=before):
                self.assertNotEqual(changes.stable(name, before), changes.stable(name, after))

    def test_an_indented_line_joins_the_row_above(self):
        rows = changes._rows("prs", ["#250 d40a0a31 ci red", "  fuzz smoke: deadly signal", "#254 d23b83eb ci ok"])
        self.assertEqual([line for _, line in rows],
                         ["#250 d40a0a31 ci red | fuzz smoke: deadly signal", "#254 d23b83eb ci ok"])


def source(name: str, *lines: str, error: str = "") -> changes.Source:
    return changes.Source(name, [] if error else changes._rows(name, list(lines)), error)


class ReportTest(unittest.TestCase):
    def call(self, sources, prior, full=False, ages=""):
        return changes.report("havne", NOW, sources, ages, prior, full)

    def baseline(self, sources, prior=None):
        with tempfile.TemporaryDirectory() as tmp:
            where = Path(tmp) / "b.json"
            changes.save(where, NOW, sources, prior)
            return changes.load(where)

    def test_the_first_call_and_full_print_every_row_and_a_later_call_only_the_difference(self):
        first = [source("prs", "#1 ci ok", "#2 ci red"), source("dispatch", "x fix1 running #1 3m")]
        prior = self.baseline(first)
        self.assertEqual(self.call(first, None)[1:], ["prs: #1 ci ok", "prs: #2 ci red", "dispatch: x fix1 running #1 3m"])
        self.assertEqual(self.call(first, prior, full=True)[1:], self.call(first, None)[1:])
        later = [source("prs", "#1 ci ok", "#2 ci ok"), source("dispatch", "x fix1 running #1 9m")]
        out = self.call(later, prior)
        self.assertEqual(out[1:], ["+ prs: #2 ci ok", "- prs: #2 ci red"])
        self.assertEqual(self.call(first, prior)[1:], ["no row changed in the sources that were read"])

    def test_an_unread_source_is_named_on_every_call_never_unchanged_nor_gone_and_keeps_its_last_rows(self):
        good = [source("prs", "#1 ci ok"), source("dispatch", "x fix1 running #1 3m")]
        prior = self.baseline(good)
        down = [source("prs", "#1 ci ok"), source("dispatch", error="no state folder")]
        for _ in range(2):
            out = self.call(down, prior)
            self.assertEqual(out[1:], ["dispatch: not read (no state folder)", "no row changed in the sources that were read"])
            prior = self.baseline(down, prior)
        back = [source("prs", "#1 ci ok"), source("dispatch", "x fix1 ready #1 9m")]
        self.assertEqual(self.call(back, prior)[1:], ["+ dispatch: x fix1 ready #1 9m", "- dispatch: x fix1 running #1 3m"])

    def test_two_rows_with_one_key_are_counted_each(self):
        two = [source("dispatch", "x fix1 running #1 3m", "x fix1 running #1 9m")]
        prior = self.baseline(two)
        one = [source("dispatch", "x fix1 running #1 10m")]
        self.assertEqual(self.call(one, prior)[1:], ["- dispatch: x fix1 running #1 9m"])
        self.assertEqual(self.call(two, self.baseline(one))[1:], ["+ dispatch: x fix1 running #1 9m"])
        self.assertEqual(self.call(two, prior)[1:], ["no row changed in the sources that were read"])

    def test_the_header_gives_the_action_file_age(self):
        head = self.call([source("prs")], None, ages="25 min old, over 20 min: the service may be stopped")[0]
        self.assertIn("pr-actions file 25 min old, over 20 min", head)
        self.assertIn("round and dispatch read now", head)


class ActionsTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.records = Path(tmp.name)
        self.proj = SimpleNamespace(name="havne")

    def write(self, written: str, *items: dict) -> None:
        folder = self.records / "pr_watch"
        folder.mkdir(parents=True, exist_ok=True)
        (folder / "havne.actions.json").write_text(json.dumps({"project": "havne", "written_utc": written, "items": list(items)}),
                                                   encoding="utf-8")

    def test_the_age_is_printed_and_a_stale_file_says_the_service_may_be_stopped(self):
        for written, want in (("2026-12-30T11:56:00Z", "4 min old"), ("2026-12-30T11:00:00Z", "1 h 0 min old, over 20 min")):
            with self.subTest(written=written):
                self.write(written, item(606))
                found, age = changes.actions_source(self.proj, self.records, NOW)
                self.assertTrue(age.startswith(want), age)
                self.assertEqual(len(found.rows), 1)

    def test_no_file_and_a_broken_one_are_unread_not_empty(self):
        found, age = changes.actions_source(self.proj, self.records, NOW)
        self.assertEqual((found.rows, found.error, age), ([], changes.NO_FILE, ""))
        self.write("not a time", item(606))
        found, _ = changes.actions_source(self.proj, self.records, NOW)
        self.assertTrue(found.error)


class DispatchTest(unittest.TestCase):
    def test_a_project_with_no_dispatcher_has_no_source_and_a_failed_status_is_named(self):
        proj = SimpleNamespace(name="havne")
        with mock.patch.object(changes.dispatch_config, "load", side_effect=dispatch_config.NoDispatch("none")):
            self.assertIsNone(changes.dispatch_source(proj))
        with mock.patch.object(changes.dispatch_config, "load", side_effect=dispatch_config.DispatchError("bad arm")):
            found = changes.dispatch_source(proj)
        self.assertEqual((found.rows, found.error), ([], "bad arm"))
        with mock.patch.object(changes.dispatch_config, "load", return_value=object()), \
                mock.patch.object(changes.dispatch, "status", side_effect=OSError("state folder gone")):
            found = changes.dispatch_source(proj)
        self.assertEqual((found.rows, found.error), ([], "state folder gone"))
        with mock.patch.object(changes.dispatch_config, "load", return_value=object()), \
                mock.patch.object(changes.dispatch, "status", side_effect=lambda cfg, say: say("x fix1 running #1 3m")):
            self.assertEqual(changes.dispatch_source(proj).rows, [("x fix1 running #1", "x fix1 running #1 3m")])


class MainTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.records = Path(tmp.name)
        patches = [mock.patch.dict(os.environ, {"LLMORCH_RECORDS_DIR": str(self.records)}),
                   mock.patch.object(changes.review, "project", return_value=SimpleNamespace(name="havne")),
                   mock.patch.object(changes, "round_sources", side_effect=lambda *a: [source("prs", *self.prs)]),
                   mock.patch.object(changes, "dispatch_source", return_value=None)]
        for p in patches:
            p.start()
            self.addCleanup(p.stop)
        self.prs = ["#1 ci ok"]
        folder = self.records / "pr_watch"
        folder.mkdir()
        (folder / "havne.actions.json").write_text(json.dumps({
            "project": "havne", "written_utc": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
            "items": [item(606)]}), encoding="utf-8")

    def run_as(self, caller: str, full: bool = False) -> list[str]:
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            code = changes.main(argparse.Namespace(project=None, full=full, json=False, caller=caller))
        self.assertEqual(code, 0)
        return out.getvalue().splitlines()

    def test_each_caller_has_its_own_last_call(self):
        self.assertIn("first call, full", self.run_as("one")[0])
        self.assertEqual(self.run_as("one")[1:], ["no row changed in the sources that were read"])
        self.assertIn("first call, full", self.run_as("two")[0])
        self.prs = ["#1 ci red"]
        self.assertEqual(self.run_as("one")[1:], ["+ prs: #1 ci red", "- prs: #1 ci ok"])
        self.assertEqual(self.run_as("one")[1:], ["no row changed in the sources that were read"])
        full = self.run_as("one", full=True)
        self.assertIn("(full)", full[0])
        self.assertEqual(len(full), 3)
        self.assertEqual((full[1], full[2].startswith("pr-actions: #606 waits on the checks")), ("prs: #1 ci red", True))
        self.assertRegex(self.run_as("one")[0], r"pr-actions file \d+ min old")


if __name__ == "__main__":
    unittest.main()
