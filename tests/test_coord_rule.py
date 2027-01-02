import clean_env  # noqa: F401  # isort: skip
import unittest

from tasks import projects, projects_coordination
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
        self.configure({**GOOD, "deny_file": "deny.json", "role_env": "LANE_ROLE", "replaces": ["old_hook[.]py"], "board": {
            "file": "board.md", "allowed": ["board.md", "notes.md", "sweeps/*-last.txt", "run/**"],
            "status_column": " Status ", "max_lines": {"board.md": 10}, "max_bytes": 5000,
            "file_bytes": {"board.md": 6000, "sweeps/a-last.txt": 9}}})
        rule = projects.load_project("demo", self.projects).coordination
        self.assertEqual((rule.board_file, rule.allowed, rule.status_column, rule.max_lines, rule.max_bytes,
                          rule.file_bytes, rule.deny_file, rule.role_env, rule.role_value, rule.replaces),
                         ("board.md", ("board.md", "notes.md", "sweeps/*-last.txt", "run/**"), "Status",
                          (("board.md", 10),), 5000, (("board.md", 6000), ("sweeps/a-last.txt", 9)),
                          (self.tmp / "deny.json").resolve(), "LANE_ROLE", "lane1", ("old_hook[.]py",)))

    def test_the_allowed_globs_decide_which_files_and_folders_the_state_folder_may_hold(self):
        self.configure({**GOOD, "board": {"allowed": ["coordination.md", "sweeps/*-last.txt", "run/Havne/*.ini", "deep/**", "mid/**/b.md"]}})
        rule = projects.load_project("demo", self.projects).coordination
        for rel, ok in [("coordination.md", True), ("sweeps/a-last.txt", True), ("sweeps/a.txt", False),
                        ("sweeps/x/a-last.txt", False), ("run/Havne/a.ini", True), ("run/Havne/a.json", False),
                        ("deep/a/b/c.md", True), ("notes.md", False)]:
            self.assertEqual(rule.allows(rel), ok, rel)
        for parts, ok in [(("sweeps",), True), (("run",), True), (("run", "Havne"), True), (("run", "other"), False),
                          (("sweeps", "x"), False), (("deep", "a", "b"), True), (("other",), False),
                          (("coordination.md",), False), (("mid", "x", "y"), True)]:
            self.assertEqual(rule.holds(parts), ok, parts)
        self.assertEqual((rule.byte_cap("coordination.md"), rule.line_cap("coordination.md"), rule.line_cap("x")),
                         (1_000_000, 40, None))

    def test_the_open_work_is_the_boards_file_with_the_boards_limits_unless_coordination_notes_names_files(self):
        self.configure({**GOOD, "board": {"file": "board.md", "allowed": ["board.md"], "file_bytes": {"board.md": 700},
                                          "max_line_chars": {"board.md": 90}, "archive": "done/old"}})
        rule = projects.load_project("demo", self.projects).coordination
        self.assertEqual(rule.notes_files(), (projects_coordination.NotesFile("board.md", 700, 90, "done/old"),))
        self.assertTrue(rule.allows("done/old/2026-12-29-board.md") and not rule.allows("done/old/x.txt"))
        self.assertEqual((rule.char_cap("board.md"), rule.char_cap("x.md")), (90, None))
        self.configure({**GOOD, "notes": {"path": "open.md", "max_bytes": 500}})
        rule = projects.load_project("demo", self.projects).coordination
        self.assertEqual(rule.notes_files(), (projects_coordination.NotesFile("open.md", 500, None, "archive"),))
        self.assertEqual((rule.byte_cap("open.md"), rule.byte_cap("coordination.md"), rule.allows("open.md")), (500, 1_000_000, True))
        self.configure({**GOOD, "notes": [{"path": "a.md", "max_line_chars": 80, "archive": "old"}, {"path": "b/c.md"},
                                          {"path": "roadmap.md", "roadmap": True, "archive": "rm"},
                                          {"path": "potential_roadmap.md", "roadmap": {"stale_days": 30, "followup_re": "later"}, "archive": "prm"},
                                          {"path": "d.md", "roadmap": False}]})
        rule = projects.load_project("demo", self.projects).coordination
        self.assertEqual([(n.path, n.max_bytes, n.max_line_chars, n.archive, n.roadmap) for n in rule.notes_files()],
                         [("a.md", None, 80, "old", None), ("b/c.md", None, None, "archive", None),
                          ("roadmap.md", None, None, "rm", projects_coordination.RoadmapKeys()),
                          ("potential_roadmap.md", None, None, "prm", projects_coordination.RoadmapKeys(30, followup_re="later")),
                          ("d.md", None, None, "archive", None)])
        self.assertTrue(all(rule.allows(p) for p in ("roadmap.md", "potential_roadmap.md", "rm/2027-01-01-roadmap.md",
                                                      "prm/2027-01-01-potential_roadmap.md")))
        self.assertEqual((rule.char_cap("a.md"), rule.byte_cap("a.md"), rule.allows("old/x.md"), rule.holds(("b",))), (80, 1_000_000, True, True))

    def test_a_coordinator_may_be_the_bare_prefix(self):
        self.configure({**GOOD, "coordinator": "lane"})
        self.assertEqual(projects.load_project("demo", self.projects).coordination.coordinator, "lane")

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
            ("a coordinator with a letter after the prefix", {**GOOD, "coordinator": "lanex"}, "coordinator takes"),
            ("an empty state_dir", {**GOOD, "state_dir": " "}, "state_dir takes a path"),
            ("an empty deny_file", {**GOOD, "deny_file": ""}, "deny_file takes a path"),
            ("a board that is a list", {**GOOD, "board": []}, "coordination.board takes"),
            ("a board key that is unknown", {**GOOD, "board": {"size": 1}}, "coordination.board takes"),
            ("a board file with a folder", {**GOOD, "board": {"file": "a/b.md"}}, "board.file takes"),
            ("a board file that is not markdown", {**GOOD, "board": {"file": "b.txt"}}, "board.file takes"),
            ("allowed without the board file", {**GOOD, "board": {"allowed": ["roadmap.md"]}}, "must list board.file"),
            ("allowed with a parent folder", {**GOOD, "board": {"allowed": ["coordination.md", "../b.md"]}}, "board.allowed takes"),
            ("allowed with a leading slash", {**GOOD, "board": {"allowed": ["coordination.md", "/b.md"]}}, "board.allowed takes"),
            ("allowed with a folder name", {**GOOD, "board": {"allowed": ["coordination.md", "sweeps/"]}}, "board.allowed takes"),
            ("a line limit on a name not allowed", {**GOOD, "board": {"max_lines": {"other.md": 5}}}, "max_lines maps a file"),
            ("a zero limit", {**GOOD, "board": {"max_lines": {"coordination.md": 0}}}, "max_lines maps a file"),
            ("a byte limit on a name not allowed", {**GOOD, "board": {"file_bytes": {"other.md": 5}}}, "file_bytes maps a file"),
            ("a boolean file byte limit", {**GOOD, "board": {"file_bytes": {"coordination.md": True}}}, "file_bytes maps a file"),
            ("an empty status column", {**GOOD, "board": {"status_column": " "}}, "status_column takes"),
            ("a role value with no variable", {**GOOD, "role_value": "lane1"}, "role_env takes"),
            ("a role variable that is not a name", {**GOOD, "role_env": "A-B"}, "role_env takes"),
            ("replaces that is not a list", {**GOOD, "replaces": "x"}, "replaces takes a list"),
            ("replaces with a bad expression", {**GOOD, "replaces": ["("]}, "not a regular expression"),
            ("notes as an empty list", {**GOOD, "notes": []}, "coordination.notes takes an object"),
            ("a notes entry that is a string", {**GOOD, "notes": ["a.md"]}, "coordination.notes takes objects with path"),
            ("a notes entry with no path", {**GOOD, "notes": {"max_bytes": 5}}, "coordination.notes takes objects with path"),
            ("a notes entry with a stray key", {**GOOD, "notes": {"path": "a.md", "size": 5}}, "coordination.notes takes objects with path"),
            ("a notes path that is not markdown", {**GOOD, "notes": {"path": "a.txt"}}, "notes.path takes a file"),
            ("a notes path with a parent folder", {**GOOD, "notes": {"path": "../a.md"}}, "notes.path takes a folder"),
            ("a notes path named twice", {**GOOD, "notes": [{"path": "a.md"}, {"path": "a.md"}]}, "names a path twice"),
            ("a zero notes line limit", {**GOOD, "notes": {"path": "a.md", "max_line_chars": 0}}, "notes.max_line_chars takes a whole number"),
            ("a boolean notes byte limit", {**GOOD, "notes": {"path": "a.md", "max_bytes": True}}, "notes.max_bytes takes a whole number"),
            ("a notes archive outside the state folder", {**GOOD, "notes": {"path": "a.md", "archive": "../x"}}, "notes.archive takes a folder"),
            ("a board archive with a backslash", {**GOOD, "board": {"archive": "a\\b"}}, "board.archive takes a folder"),
            ("a notes path on a drive", {**GOOD, "notes": {"path": "X:/notes/a.md"}}, "notes.path takes a folder"),
            ("a notes path with a drive and no slash", {**GOOD, "notes": {"path": "X:a.md"}}, "notes.path takes a folder"),
            ("a notes archive on a drive", {**GOOD, "notes": {"path": "a.md", "archive": "X:x"}}, "notes.archive takes a folder"),
            ("a roadmap that is a word", {**GOOD, "notes": {"path": "a.md", "roadmap": "yes"}}, "notes.roadmap takes true or an object"),
            ("a roadmap with a stray key", {**GOOD, "notes": {"path": "a.md", "roadmap": {"days": 3}}}, "notes.roadmap takes true or an object"),
            ("a roadmap of zero stale days", {**GOOD, "notes": {"path": "a.md", "roadmap": {"stale_days": 0}}}, "roadmap.stale_days takes a whole number"),
            ("a held pattern with no group", {**GOOD, "notes": {"path": "a.md", "roadmap": {"held_re": "held"}}}, "roadmap.held_re takes a regular expression with at least 1 group"),
            ("a date pattern with one group", {**GOOD, "notes": {"path": "a.md", "roadmap": {"date_re": r"(\d+)-\d+"}}}, "roadmap.date_re takes a regular expression with at least 2 groups"),
            ("a follow-up pattern that is no regex", {**GOOD, "notes": {"path": "a.md", "roadmap": {"followup_re": "("}}}, "roadmap.followup_re takes a regular expression"),
            ("a board archive on a drive", {**GOOD, "board": {"archive": "X:/old"}}, "board.archive takes a folder"),
            ("a board line limit on a name not allowed", {**GOOD, "board": {"max_line_chars": {"other.md": 5}}}, "max_line_chars maps a file"),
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
