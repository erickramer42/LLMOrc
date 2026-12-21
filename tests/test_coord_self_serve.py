import clean_env  # noqa: F401  # isort: skip
import json
import os
import unittest
from datetime import datetime, timedelta, timezone
from unittest import mock

from plugin import coord_text
from plugin.hooks import message_shape, self_serve
from tasks import pr_actions
from tasks.board import STAMP, Board
from tasks.projects import ProjectError, load_project
from tests.coord_support import CoordCase, run_hook

ASK = {"to": "boss", "answers": ["`python -m tasks pr-actions --project {project}`: is a PR moving", "`python -m tasks pr-decide --project {project} --pr N --item N --why`: an owner decision"]}
BLOCK = {"lane_prefix": "lane", "coordinator": "lane1", "state_dir": "state", "ask_first": ASK}


def stamp(minutes_ago):
    return (datetime.now(timezone.utc) - timedelta(minutes=minutes_ago)).strftime(STAMP)


def item(pr, move, state, since=1, what="pull", **extra):
    return {"key": f"#{pr}", "what": what, "pr": pr, "head": "abc", "move": move, "need": "n", "state": state,
            "since": stamp(since), **extra}


class SelfServeCase(CoordCase):

    def setUp(self):
        super().setUp()
        self.records = self.tmp / "records"
        patch = mock.patch.dict(os.environ, {"LLMORCH_RECORDS_DIR": str(self.records)})
        patch.start()
        self.addCleanup(patch.stop)

    def list_(self, *items, age=0):
        where = self.records / "pr_watch" / "demo.actions.json"
        where.parent.mkdir(parents=True)
        where.write_text(json.dumps({"project": "demo", "written_utc": stamp(age), "items": list(items)}), encoding="utf-8")

    def send(self, message, to="boss", **block):
        self.configure({**BLOCK, **block})
        data = {"tool_name": "SendMessage", "tool_input": {"to": to, "message": message}}
        return run_hook(message_shape, self.argv(), data)[::2]


class RefusalTests(SelfServeCase):

    def test_review_asks_by_what_pr_watch_holds(self):
        waiting = item(7, pr_actions.CHECKS, "waiting on checks")
        read = [item(7, pr_actions.WORKER, "submitted: read"), item(7, pr_actions.WORKER, "open, posted by x", what="read", key="t1")]
        cases = [
            ("checks running", [waiting], "review #7 please", True),
            ("a read open", read, "re-read #7 please", True),
            ("approval pending at green", [item(7, pr_actions.CHECKS, "reapproved: ready")], "approve #7", True),
            ("read unclaimed past its wait", [item(7, pr_actions.WORKER, "submitted: read"), item(7, pr_actions.WORKER, "open", since=30, what="read")],
             "review #7 please", False),
            ("another pr", [waiting], "review #8 please", False),
            ("author's move", [item(7, pr_actions.AUTHOR, "checks failed: x")], "review #7", False),
            ("not a review ask", [waiting], "#7 is green, any news on the roadmap?", False),
            ("list older than its limit", [waiting], "review #7", False),
        ]
        for name, items, text, refused in cases:
            with self.subTest(name):
                self.records.mkdir(exist_ok=True)
                self.list_(*items, age=60 if name == "list older than its limit" else 0)
                code, err = self.send(text)
                self.assertEqual(code, 2 if refused else 0, err)
                if refused:
                    self.assertIn("pr-actions --project demo", err)
                    self.assertIn("#7", err)
                (self.records / "pr_watch" / "demo.actions.json").unlink()
                (self.records / "pr_watch").rmdir()

    def test_other_targets_and_a_missing_list_pass(self):
        self.assertEqual(self.send("review #7", to="lane2")[0], 0)
        self.assertEqual(self.send("review #7")[0], 0)
        self.assertEqual(self.send("review #7", ask_first=None)[0], 0)


class ConfigTests(SelfServeCase):

    def test_path_is_the_one_pr_actions_reads(self):
        self.assertEqual(self_serve.actions_path("demo"), pr_actions.path(Board(self.records / "tasks"), "demo"))

    def test_rendered_into_both_skills_only_when_set(self):
        self.configure({**BLOCK})
        rule = load_project("demo", self.projects).coordination
        given = coord_text.values(rule, "board", project="demo")
        self.assertEqual(len(given["ask_first_rule"].strip().splitlines()), 1)
        self.assertIn("Before you message boss", given["ask_first_rule"])
        self.assertIn("pr-decide --project demo --pr N --item N --why", given["ask_first_rule"])
        for role in ("lane", "coordinator"):
            text = coord_text.render((coord_text.PLUGIN_DIR / "skills" / role / "SKILL.md").read_text(encoding="utf-8"), given)
            self.assertIn("pr-actions --project demo", text)
        self.configure({**BLOCK, "ask_first": None})
        bare = load_project("demo", self.projects).coordination
        self.assertEqual(coord_text.values(bare, "board", project="demo")["ask_first_rule"], "")

    def test_malformed_blocks_are_refused(self):
        for bad in ({"to": "boss"}, {"to": "Boss", "answers": ["x"]}, {"to": "boss", "answers": []}, {"to": "boss", "answers": [3]}, "boss"):
            with self.subTest(bad):
                self.configure({**BLOCK, "ask_first": bad})
                with self.assertRaises(ProjectError):
                    load_project("demo", self.projects)


if __name__ == "__main__":
    unittest.main()
