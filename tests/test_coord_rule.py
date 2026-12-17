import json
import unittest

from tasks import projects
from tasks.projects import ProjectError
from tests.coord_support import CoordCase

GOOD = {"lane_prefix": "lane", "coordinator": "lane1", "state_dir": "state"}


class CoordinationRuleTests(CoordCase):

    def test_a_minimal_block_gets_the_board_defaults_and_paths_resolve_beside_the_projects_file(self):
        self.configure()
        rule = projects.load_project("demo", self.projects).coordination
        self.assertEqual((rule.lane_prefix, rule.coordinator, rule.board_file, rule.allowed, rule.max_lines,
                          rule.max_bytes, rule.deny_file),
                         ("lane", "lane1", "coordination.md", ("coordination.md",), (("coordination.md", 40),),
                          1_000_000, None))
        self.assertEqual(rule.state_dir, self.state.resolve())

    def test_a_full_block_is_read(self):
        self.configure({**GOOD, "deny_file": "deny.json", "board": {
            "file": "board.md", "allowed": ["board.md", "notes.md", "sweeps/"], "max_lines": {"board.md": 10},
            "max_bytes": 5000}})
        rule = projects.load_project("demo", self.projects).coordination
        self.assertEqual((rule.board_file, rule.allowed, rule.max_lines, rule.max_bytes, rule.deny_file),
                         ("board.md", ("board.md", "notes.md", "sweeps/"), (("board.md", 10),), 5000,
                          (self.tmp / "deny.json").resolve()))

    def test_no_block_is_none(self):
        self.configure(None)
        self.assertIsNone(projects.load_project("demo", self.projects).coordination)

    def test_each_malformed_block_is_refused_naming_the_key_and_the_fix(self):
        cases = [
            ("a list", [], "coordination takes lane_prefix"),
            ("no state_dir", {"lane_prefix": "lane", "coordinator": "lane1"}, "coordination takes lane_prefix"),
            ("a stray key", {**GOOD, "gate": 1}, "coordination takes lane_prefix"),
            ("a capital prefix", {**GOOD, "lane_prefix": "Lane"}, "lane_prefix takes lower-case letters"),
            ("a prefix with a digit", {**GOOD, "lane_prefix": "lane2"}, "lane_prefix takes lower-case letters"),
            ("a coordinator of another prefix", {**GOOD, "coordinator": "boss1"}, "coordinator takes the coordinator's lane name"),
            ("a coordinator with no number", {**GOOD, "coordinator": "lane"}, "coordinator takes"),
            ("an empty state_dir", {**GOOD, "state_dir": " "}, "state_dir takes a path"),
            ("an empty deny_file", {**GOOD, "deny_file": ""}, "deny_file takes a path"),
            ("a board that is a list", {**GOOD, "board": []}, "coordination.board takes"),
            ("a board key that is unknown", {**GOOD, "board": {"size": 1}}, "coordination.board takes"),
            ("a board file with a folder", {**GOOD, "board": {"file": "a/b.md"}}, "board.file takes"),
            ("a board file that is not markdown", {**GOOD, "board": {"file": "b.txt"}}, "board.file takes"),
            ("allowed without the board file", {**GOOD, "board": {"allowed": ["roadmap.md"]}}, "must list board.file"),
            ("allowed with a nested name", {**GOOD, "board": {"allowed": ["coordination.md", "a/b.md"]}}, "board.allowed takes"),
            ("a limit on a name not allowed", {**GOOD, "board": {"max_lines": {"other.md": 5}}}, "max_lines maps a name"),
            ("a zero limit", {**GOOD, "board": {"max_lines": {"coordination.md": 0}}}, "max_lines maps a name"),
            ("a boolean byte cap", {**GOOD, "board": {"max_bytes": True}}, "max_bytes takes a whole number"),
        ]
        for label, block, fragment in cases:
            with self.subTest(label):
                self.configure(block)
                with self.assertRaises(ProjectError) as cm:
                    projects.load_project("demo", self.projects)
                self.assertIn(fragment, str(cm.exception))
                self.assertIn("'demo'", str(cm.exception))


if __name__ == "__main__":
    unittest.main()
