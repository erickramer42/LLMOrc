import clean_env  # noqa: F401  # isort: skip
import contextlib
import io
import os
import unittest
from argparse import Namespace
from datetime import datetime
from unittest import mock

from agent_tools import notes_sweep
from agent_tools.notes_sweep import Facts
from plugin import coord_text
from plugin.hooks import state_check
from tasks import projects
from tests.coord_support import CoordCase, run_hook

NOW = datetime(2026, 12, 29, 22, 0)


def facts(pulls=None, items=None, dead=(), cap=30, denied=(), tags=None):
    asked = []

    def pull(number):
        asked.append(number)
        return (pulls or {}).get(number)

    out = Facts(pull, lambda key: (items or {}).get(key), lambda pid: pid not in dead, cap, lambda pid: pid in denied,
                notes_sweep.tag_check(lambda: None if tags is None else set(tags)))
    out.asked = asked
    return out


class NotesSweepCase(CoordCase):

    def setUp(self):
        super().setUp()
        self.configure()

    def rule(self):
        return projects.load_project("demo", self.projects).coordination

    def put(self, text, rel="coordination.md"):
        (self.state / rel).parent.mkdir(parents=True, exist_ok=True)
        (self.state / rel).write_bytes(text.encode("utf-8"))

    def read(self, rel="coordination.md"):
        return (self.state / rel).read_bytes().decode("utf-8")

    def sweep(self, f=None, apply=True, **kw):
        return notes_sweep.sweep(self.rule(), f or facts(), NOW, apply, **kw)


class TagTests(NotesSweepCase):

    def test_each_tag_moves_its_line_when_its_end_has_come_and_keeps_it_before(self):
        cases = [
            ("a merged pull request", "(until #540)", facts(pulls={540: "MERGED"}), True),
            ("a closed pull request", "(until #540)", facts(pulls={540: "CLOSED"}), True),
            ("an open pull request", "(until #540)", facts(pulls={540: "OPEN"}), False),
            ("a done item", "(until item:some-id)", facts(items={"some-id": "done"}), True),
            ("a doing item", "(until item:some-id)", facts(items={"some-id": "doing"}), False),
            ("a time passed", "(until 2026-12-29 21:59)", facts(), True),
            ("the minute itself", "(until 2026-12-29 22:00)", facts(), True),
            ("a time to come", "(until 2026-12-30 21:00)", facts(), False),
            ("a day passed", "(until 2026-12-28)", facts(), True),
            ("a dead process", "(until pid:23440)", facts(dead={23440}), True),
            ("a live process", "(until pid:23440)", facts(), False),
            ("spaces inside the tag", "(until   #540 )", facts(pulls={540: "MERGED"}), True),
        ]
        for label, tag, f, moves in cases:
            with self.subTest(label):
                text = f"# Open\n- the work {tag}\n- other line\n"
                self.put(text)
                out = self.sweep(f)
                self.assertEqual(self.read(), "# Open\n- other line\n" if moves else text)
                self.assertEqual((out.moved, out.findings), (int(moves), 0))
                self.assertEqual(len(out.lines), int(moves))
                (self.state / "archive" / "2026-12-29-coordination.md").unlink(missing_ok=True)

    def test_an_unread_fact_or_a_tag_of_no_known_form_moves_nothing_and_is_a_finding(self):
        for tag, f in [("(until #540)", facts()), ("(until item:gone)", facts(items={"other": "done"})),
                       ("(until 2026-13-45 99:99)", facts()), ("(until tomorrow)", facts()), ("(until #540)", facts(cap=0, pulls={540: "MERGED"}))]:
            with self.subTest(tag, cap=f.cap):
                text = f"- the work {tag}\n"
                self.put(text)
                out = self.sweep(f)
                self.assertEqual((self.read(), out.moved, out.findings), (text, 0, 1))
                self.assertTrue(out.lines[0].startswith("unread coordination.md:1:"), out.lines)
                self.assertFalse((self.state / "archive").exists())

    def test_a_tag_moves_a_line_only_when_it_ends_the_line_and_a_mid_line_form_is_one_check(self):
        merged = facts(pulls={540: "MERGED"})
        cases = [
            ("a tag in the middle", "- hold X (until #540), then do Y\n", False, 1),
            ("a mention of the tag form", "- the (until ...) tag ends a line\n", False, 0),
            ("a mid-line tag of no form", "- hold (until tomorrow), then Y\n", False, 0),
            ("trailing spaces after the tag", "- hold X (until #540)   \n", True, 0),
            ("a run of tags", "- hold X (until #540) (until #541)\n", True, 0),
            ("a run with a tag in the middle too", "- hold (until #1) X (until #540) (until #541)\n", True, 0),
        ]
        for label, text, moves, checks in cases:
            with self.subTest(label):
                self.put(text)
                out = self.sweep(merged)
                self.assertEqual((self.read(), out.moved), ("" if moves else text, int(moves)))
                self.assertEqual([x.split()[0] for x in out.lines if x.startswith(("check", "unread"))], ["check"] * checks)
                self.assertEqual(out.findings, checks)
                (self.state / "archive" / "2026-12-29-coordination.md").unlink(missing_ok=True)

    def test_a_process_the_system_denies_is_unread_for_a_tag_and_no_hint_for_a_line(self):
        denied = facts(dead={23440}, denied={23440})
        text = "- watch (until pid:23440)\n- see PID 23440 gone\n"
        self.put(text)
        out = self.sweep(denied)
        self.assertEqual((self.read(), out.moved, out.findings), (text, 0, 1))
        self.assertEqual(len(out.lines), 1)
        self.assertTrue(out.lines[0].startswith("unread coordination.md:1:"), out.lines)
        out = self.sweep(facts(dead={23440}))
        self.assertEqual((self.read(), out.moved), ("- see PID 23440 gone\n", 1))

    def test_the_lines_nested_under_a_tagged_list_line_go_with_it_and_nothing_else_does(self):
        self.put("# Notes\n"
                 "- keep one\n"
                 "- done work (until #5)\n"
                 "  - its detail\n"
                 "\n"
                 "    more detail\n"
                 "```\n- fenced (until #5)\n```\n"
                 "| row (until #5) |\n"
                 "## Heading (until #5)\n"
                 "plain prose (until #5)\n"
                 "1. numbered (until #5)\n"
                 "- last\n")
        out = self.sweep(facts(pulls={5: "MERGED"}))
        self.assertEqual(self.read(), "# Notes\n- keep one\n```\n- fenced (until #5)\n```\n| row (until #5) |\n"
                                       "## Heading (until #5)\nplain prose (until #5)\n- last\n")
        self.assertEqual(self.read("archive/2026-12-29-coordination.md"),
                         "# Archived from coordination.md, 2026-12-29\n\n- done work (until #5)\n  - its detail\n\n    more detail\n1. numbered (until #5)\n")
        self.assertEqual(out.moved, 2)

    def test_the_first_tag_counts_and_a_nested_tag_moves_alone_under_a_parent_that_stays(self):
        self.put("- a (until #2) (until #1)\n- parent (until #2)\n  - child (until #1)\n    - grandchild (until #3)\n  - child two\n")
        out = self.sweep(facts(pulls={1: "MERGED", 2: "OPEN", 3: "OPEN"}))
        self.assertEqual(self.read(), "- a (until #2) (until #1)\n- parent (until #2)\n  - child two\n")
        self.assertEqual(self.read("archive/2026-12-29-coordination.md").split("\n\n", 1)[1],
                         "  - child (until #1)\n    - grandchild (until #3)\n")
        self.assertEqual((out.moved, out.findings), (1, 0))

    def test_a_dry_run_names_each_move_and_writes_nothing(self):
        text = "- done (until #5)\n"
        self.put(text)
        out = self.sweep(facts(pulls={5: "MERGED"}), apply=False)
        self.assertEqual((self.read(), out.lines, out.moved), (text, ["would move coordination.md:1 to archive/ (until #5): - done (until #5)"], 0))
        self.assertFalse((self.state / "archive").exists())

    def test_a_second_sweep_appends_to_the_days_archive_and_every_line_is_kept(self):
        self.put("- one (until #1)\n- two (until #2)\n- three\n")
        self.sweep(facts(pulls={1: "MERGED"}))
        self.sweep(facts(pulls={2: "MERGED"}))
        self.assertEqual(self.read("archive/2026-12-29-coordination.md"),
                         "# Archived from coordination.md, 2026-12-29\n\n- one (until #1)\n- two (until #2)\n")
        self.assertEqual(self.read(), "- three\n")

    def test_a_file_that_changed_while_the_sweep_ran_is_left_as_it_is_and_the_archive_is_undone(self):
        self.put("- one (until #1)\n")
        self.put("# older\n", "archive/2026-12-29-coordination.md")
        newer = "- one (until #1)\n- written meanwhile\n"
        out = self.sweep(facts(pulls={1: "MERGED"}), before_write=lambda: self.put(newer))
        self.assertEqual((self.read(), self.read("archive/2026-12-29-coordination.md"), out.moved), (newer, "# older\n", 0))
        self.assertEqual(len(out.lines), 1)
        self.assertTrue(out.lines[0].startswith("dropped coordination.md:"), out.lines)
        self.assertEqual(out.findings, 1)
        self.put("- one (until #1)\n")
        (self.state / "archive" / "2026-12-29-coordination.md").unlink()
        self.sweep(facts(pulls={1: "MERGED"}), before_write=lambda: self.put(newer))
        self.assertFalse((self.state / "archive" / "2026-12-29-coordination.md").exists())

    def test_a_pull_request_is_asked_once_and_no_more_than_the_cap_are_asked(self):
        self.put("".join(f"- line {n} (until #{n})\n" for n in range(1, 6)) + "- again (until #1)\n- note #1 and #9\n")
        f = facts(pulls={n: "OPEN" for n in range(1, 10)}, cap=3)
        self.sweep(f, apply=False)
        self.assertEqual(f.asked, [1, 2, 3])


class HintTests(NotesSweepCase):

    def test_an_untagged_line_naming_a_finished_fact_is_listed_and_stays(self):
        text = ("- merged #540 waits\n- done item:build-x here\n- see PID 23440 gone\n| a table row naming #540 |\n"
                "- open #541 still\n- live PID 1 runs\n- #540 and #541 together\n- item:todo open\n- tagged #540 (until #541)\n"
                "```\n- fenced #540\n```\n## heading #540\nplain #540\n")
        self.put(text)
        out = self.sweep(facts(pulls={540: "MERGED", 541: "OPEN"}, items={"build-x": "done", "todo": "open"}, dead={23440}))
        self.assertEqual(self.read(), text)
        self.assertEqual([x.split(": names")[0] for x in out.lines],
                         ["check coordination.md:1", "check coordination.md:2", "check coordination.md:3", "check coordination.md:4"])
        self.assertIn("names merged #540 and has no (until) tag", out.lines[0])
        self.assertIn("names done item build-x", out.lines[1])
        self.assertIn("names dead pid 23440", out.lines[2])
        self.assertEqual((out.findings, out.moved), (4, 0))

    def test_an_unread_fact_is_no_hint(self):
        self.put("- names #540 and nothing is known\n")
        self.assertEqual(self.sweep(facts()).lines, [])


class LimitTests(NotesSweepCase):

    def test_each_line_over_the_limit_and_a_file_over_its_bytes_is_listed(self):
        self.configure({"lane_prefix": "lane", "coordinator": "lane1", "state_dir": "state",
                        "board": {"max_line_chars": {"coordination.md": 10}, "file_bytes": {"coordination.md": 40}}})
        self.put("short\n" + "x" * 11 + "\n" + "y" * 10 + "\n" + "z" * 30 + "\n")
        out = self.sweep()
        self.assertEqual([x.split(": ")[0] for x in out.lines], ["long coordination.md:2", "long coordination.md:4", "big coordination.md"])
        self.assertIn("11 characters, over 10", out.lines[0])
        self.assertIn("over 40", out.lines[2])
        self.assertEqual(out.findings, 3)


class ConfigTests(NotesSweepCase):

    def test_coordination_notes_names_the_files_each_with_its_limits_and_archive(self):
        self.configure({"lane_prefix": "lane", "coordinator": "lane1", "state_dir": "state", "notes": [
            {"path": "open.md", "max_line_chars": 20, "archive": "old"}, {"path": "more/work.md", "max_bytes": 3, "roadmap": True}],
            "board": {"allowed": ["coordination.md"]}})
        self.put("- a (until #1)\n- " + "b" * 30 + "\n", "open.md")
        self.put("- c (until #1)\n- d\n", "more/work.md")
        self.put("- board (until #1)\n")
        out = self.sweep(facts(pulls={1: "MERGED"}))
        self.assertEqual((self.read("open.md").splitlines(), self.read("more/work.md"), self.read()), (["- " + "b" * 30], "- d\n", "- board (until #1)\n"))
        self.assertTrue((self.state / "old" / "2026-12-29-open.md").is_file())
        self.assertTrue((self.state / "archive" / "2026-12-29-more--work.md").is_file())
        self.assertEqual([x.split(": ")[0] for x in out.lines if not x.startswith("moved")], ["long open.md:2", "big more/work.md"])
        self.assertIn("4 bytes after the moves, over 3", out.lines[-1])

    def test_two_notes_files_with_one_stem_archive_to_two_files_even_in_one_folder(self):
        for archive in ("archive", "old"):
            with self.subTest(archive=archive):
                self.configure({"lane_prefix": "lane", "coordinator": "lane1", "state_dir": "state", "notes": [
                    {"path": "a.md", "archive": archive}, {"path": "b/a.md", "archive": archive}],
                    "board": {"allowed": ["coordination.md"]}})
                self.put("- top (until #1)\n", "a.md")
                self.put("- nested (until #1)\n", "b/a.md")
                out = self.sweep(facts(pulls={1: "MERGED"}))
                self.assertEqual(out.moved, 2)
                self.assertEqual((self.read(f"{archive}/2026-12-29-a.md").split("\n\n", 1)[1],
                                  self.read(f"{archive}/2026-12-29-b--a.md").split("\n\n", 1)[1]), ("- top (until #1)\n", "- nested (until #1)\n"))

    def test_archive_names_stay_apart_when_a_part_holds_hyphens_and_ordinary_names_are_unchanged(self):
        names = {path: notes_sweep.archive_name(path, NOW) for path in
                 ("a--b.md", "a/b.md", "a-/b.md", "a/-b.md", "a-b.md", "a%2D-b.md", "a--/b.md", "a/--b.md", "x/a-b.md")}
        self.assertEqual(len(set(names.values())), len(names), names)
        self.assertEqual((names["a/b.md"], names["a-b.md"], names["x/a-b.md"]), ("2026-12-29-a--b.md", "2026-12-29-a-b.md", "2026-12-29-x--a-b.md"))

    def test_a_project_with_only_a_board_sweeps_the_board_with_its_own_limits_and_one_with_no_coordination_runs_nothing(self):
        self.put("- one (until #1)\n")
        got = notes_sweep.for_project("demo", self.projects, apply=True, now=NOW, facts=facts(pulls={1: "MERGED"}))
        self.assertEqual((got.moved, self.read()), (1, ""))
        self.configure(None)
        self.assertIsNone(notes_sweep.for_project("demo", self.projects, apply=True, now=NOW, facts=facts(pulls={1: "MERGED"})))

    def test_the_command_line_reads_project_apply_and_json(self):
        from agent_tools import cli_parser
        got = cli_parser.build_parser()[0].parse_args(["notes-sweep", "--project", "demo", "--apply", "--json"])
        self.assertEqual((got.project, got.apply, got.json), ("demo", True, True))
        self.assertEqual(vars(cli_parser.build_parser()[0].parse_args(["notes-sweep"]))["apply"], False)

    def test_the_command_exits_0_clean_1_on_findings_and_2_on_a_bad_config(self):
        def run(**kw):
            out = io.StringIO()
            err = io.StringIO()
            with mock.patch.dict(os.environ, {"LLMORCH_PROJECTS_FILE": str(self.projects)}), \
                    mock.patch.object(notes_sweep, "live_facts", return_value=facts(pulls={1: "MERGED"})), \
                    contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
                code = notes_sweep.main(Namespace(project="demo", apply=False, json=False, **kw))
            return code, out.getvalue(), err.getvalue()
        self.put("- a (until #1)\n")
        code, out, _ = run()
        self.assertEqual((code, out.startswith("would move")), (0, True))
        self.put("- names #1\n")
        self.assertEqual(run()[0], 1)
        self.configure({"lane_prefix": "lane", "coordinator": "lane1", "state_dir": "state", "notes": {"path": "x.txt"}})
        code, _, err = run()
        self.assertEqual(code, 2)
        self.assertIn("coordination.notes.path", err)
        self.configure(None)
        self.assertEqual(run()[::2], (0, ""))


class RoadmapTests(NotesSweepCase):

    ROADMAP = {"lane_prefix": "lane", "coordinator": "lane1", "state_dir": "state", "board": {"allowed": ["coordination.md"]},
               "notes": [{"path": "coordination.md"}, {"path": "roadmap.md", "roadmap": {"stale_days": 10}, "archive": "old"}]}

    def setUp(self):
        super().setUp()
        self.configure(self.ROADMAP)

    def test_each_item_moves_when_it_ends_with_the_done_mark_and_each_said_case_is_named_and_stays(self):
        tags = ["v1.2", "2.0"]
        cases = [
            ("a done item with its nested lines", "- a [done as #3]\n  - sub\n\n    prose\n- b\n", "- b\n", "- a [done as #3]\n  - sub\n\n    prose\n", []),
            ("the mark on the item's prose line", "- a\n  more [done as #3]\n- b\n", "- b\n", "- a\n  more [done as #3]\n", []),
            ("a done child under an open parent", "- parent\n  - child [done as #3]\n", "- parent\n", "  - child [done as #3]\n", []),
            ("a mark in the middle of a line", "- a [done as #3], b [done as #4]\n", None, None, [1]),
            ("a mark that ends no line", "- a [done as #3] then b\n", None, None, [1]),
            ("a mark inside a code fence", "```\n- a [done as #3]\n```\n", None, None, []),
            ("another mark", "- a [done in #3]\n", None, None, []),
            ("held until a tagged version", "- held until v1.2 is tagged\n", None, None, [1]),
            ("a ready item until a tagged version", "- do x until 1.2 tagged [ready: sonnet low]\n", None, None, [1]),
            ("held until a version not tagged", "- held until v1.3 is tagged\n", None, None, []),
            ("until a tagged version, neither held nor ready", "- do x until v1.2 is tagged\n", None, None, []),
            ("an old follow-up", "- follow-up from 2026-12-01: x\n", None, None, [1]),
            ("a young follow-up", "- follow-up from 2026-12-25: x\n", None, None, []),
            ("a follow-up of no readable date", "- follow-up from 2026-13-40 and 12-01\n", None, None, []),
            ("an old follow-up with an (until) tag", "- follow-up from 2026-12-01 (until 2027-01-05)\n", None, None, []),
            ("an old follow-up with nested lines", "- follow-up from 2026-12-01\n  - rewritten in place\n", None, None, []),
            ("an old line that is no follow-up", "- noted 2026-12-01\n", None, None, []),
            ("an old line under a follow-ups heading", "## Follow-ups\n- noted 2026-12-01\n## Later\n- noted 2026-12-01\n", None, None, [2]),
            ("an old follow-up with a ready tag", "- follow-up from 2026-12-01 [ready: sonnet low]\n", None, None, []),
            ("a tagged release section", "## 2.0\n- x\n", None, None, [1]),
            ("a release section not tagged", "## Release 2.1\n- x\n", None, None, []),
        ]
        for label, text, left, archived, checks in cases:
            with self.subTest(label):
                self.put(text, "roadmap.md")
                out = self.sweep(facts(tags=tags))
                self.assertEqual((self.read("roadmap.md"), out.moved), (text if left is None else left, int(bool(archived))))
                self.assertEqual([int(x.split(":")[1]) for x in out.lines if x.startswith("check roadmap.md:")], checks, out.lines)
                self.assertEqual(out.findings, len(checks))
                archive = self.state / "old" / "2026-12-29-roadmap.md"
                if archived:
                    self.assertEqual(archive.read_text(encoding="utf-8").split("\n\n", 1)[1], archived)
                    archive.unlink()
                self.assertFalse(archive.exists())

    def test_a_month_and_day_date_is_the_latest_such_day_not_after_today(self):
        self.configure({**self.ROADMAP, "notes": [{"path": "roadmap.md", "roadmap": {"stale_days": 10, "date_re": r"\b(\d{2})-(\d{2})\b"}}]})
        self.put("- follow-up (owner 12-30)\n- follow-up (owner 12-01)\n- follow-up (owner 12-20)\n", "roadmap.md")
        out = self.sweep()
        self.assertEqual([x.split(": ", 1)[0] for x in out.lines], ["check roadmap.md:1", "check roadmap.md:2"])
        self.assertIn("from 2025-12-30, 364 days old", out.lines[0])

    def test_a_dry_run_names_the_move_with_the_mark_and_an_unread_tag_list_names_nothing(self):
        text = "- a [done as #3]\n- held until v1.2 is tagged\n## 1.2\n"
        self.put(text, "roadmap.md")
        out = self.sweep(facts(), apply=False)
        self.assertEqual((self.read("roadmap.md"), out.lines), (text, ["would move roadmap.md:1 to old/ [done as #3]: - a [done as #3]"]))

    def test_the_projects_done_mark_and_item_pattern_are_read_from_followups_only_when_a_notes_file_is_a_roadmap(self):
        from agent_tools import followups, md_roadmap
        top = {"settle_item": r"^- "}
        nested = md_roadmap.settle("- parent [ready: sonnet slug=fix]\n  - child\n- b\n", [md_roadmap.Merge(3, frozenset({"fix"}))],
                                   md_roadmap.settings(top)).text
        self.assertEqual(nested, "- parent (ready: sonnet slug=fix)\n  - child [done as #3]\n- b\n")
        cases = [
            ("the project's mark", {"done_mark": "(landed #{n})"}, "- a (landed #3)\n- b [done as #4]\n", "- b [done as #4]\n"),
            ("md_roadmap's mark on the last nested line of a top-level item", top, nested, "- b\n"),
        ]
        for label, cfg, text, left in cases:
            with self.subTest(label):
                self.put(text, "roadmap.md")
                with mock.patch.object(followups, "load_config", return_value=cfg):
                    got = notes_sweep.for_project("demo", self.projects, apply=True, now=NOW, facts=facts())
                self.assertEqual((got.moved, self.read("roadmap.md")), (1, left))
        with mock.patch.object(followups, "load_config", return_value={"done_mark": "no number"}):
            with self.assertRaises(projects.ProjectError):
                notes_sweep.for_project("demo", self.projects, now=NOW, facts=facts())
        self.assertEqual((notes_sweep.DONE_MARK, notes_sweep.SETTLE_ITEM.pattern), (md_roadmap.DEFAULT_MARK, md_roadmap.DEFAULT_ITEM))

    def test_a_project_that_lists_no_roadmap_keeps_its_output(self):
        from agent_tools import followups
        self.configure({**self.ROADMAP, "notes": [{"path": "roadmap.md", "archive": "old"}]})
        text = "- a [done as #3]\n- held until v1.2 is tagged\n## 1.2\n- follow-up from 2026-12-01\n- b (until #3)\n"
        self.put(text, "roadmap.md")
        with mock.patch.object(followups, "load_config", side_effect=AssertionError("read")):
            got = notes_sweep.for_project("demo", self.projects, apply=True, now=NOW, facts=facts(pulls={3: "MERGED"}, tags=["v1.2"]))
        self.assertEqual(got.lines, ["moved roadmap.md:5 to old/ (until #3): - b (until #3)",
                                     "check roadmap.md:1: names merged #3 and has no (until) tag: - a [done as #3]"])
        self.assertEqual((got.moved, got.findings, self.read("roadmap.md")), (1, 1, text.replace("- b (until #3)\n", "")))

    def test_a_roadmap_that_changed_during_the_sweep_is_left_and_its_archive_undone(self):
        newer = "- a [done as #3]\n- written meanwhile\n"
        self.put("- a [done as #3]\n", "roadmap.md")
        out = self.sweep(facts(), before_write=lambda: self.put(newer, "roadmap.md"))
        self.assertEqual((self.read("roadmap.md"), out.moved, (self.state / "old" / "2026-12-29-roadmap.md").exists()), (newer, 0, False))
        self.assertTrue(out.lines[-1].startswith("dropped roadmap.md:"), out.lines)

    def test_a_tag_and_a_mark_in_one_file_move_in_file_order_and_a_done_parent_waits_for_its_tagged_child(self):
        self.put("- p [done as #1]\n  - c (until #2)\n- q (until #2)\n- r [done as #1]\n", "roadmap.md")
        out = self.sweep(facts(pulls={2: "MERGED"}))
        self.assertEqual([x.split(" to ")[0] for x in out.lines], ["moved roadmap.md:2", "moved roadmap.md:3", "moved roadmap.md:4"])
        self.assertEqual(self.read("roadmap.md"), "- p [done as #1]\n")
        out = self.sweep(facts())
        self.assertEqual((out.moved, self.read("roadmap.md")), (1, ""))


class HookTests(NotesSweepCase):

    def session(self, env=None, cwd=None):
        with mock.patch.dict(os.environ, {**env} if env else {}), \
                mock.patch.object(notes_sweep, "live_facts", return_value=facts(pulls={1: "MERGED"})), \
                mock.patch("os.getcwd", return_value=str(cwd or self.tmp)):
            return run_hook(state_check, self.argv() + ["--session"])

    def test_the_session_start_sweeps_for_the_coordinator_only(self):
        self.configure({"lane_prefix": "lane", "coordinator": "lane1", "state_dir": "state", "role_env": "LANE_ROLE", "role_value": "lane1"})
        self.put("- a (until #1)\n")
        code, out, _ = self.session({"LANE_ROLE": "lane2"})
        self.assertEqual((code, out, self.read()), (0, "", "- a (until #1)\n"))
        code, out, _ = self.session({"LANE_ROLE": "lane1"})
        self.assertEqual((code, self.read()), (0, ""))
        self.assertIn("moved coordination.md:1 to archive/", out)

    def test_without_a_role_the_main_checkout_is_the_coordinator_and_a_lane_worktree_is_not(self):
        self.put("- a (until #1)\n")
        (self.tmp / "main" / ".git").mkdir(parents=True)
        self.session(cwd=self.tmp / "main")
        self.assertEqual(self.read(), "")
        self.put("- a (until #1)\n")
        (self.tmp / "tree").mkdir()
        (self.tmp / "tree" / ".git").write_text("gitdir: x\n", encoding="utf-8")
        self.session(cwd=self.tmp / "tree")
        self.assertEqual(self.read(), "- a (until #1)\n")

    def test_the_hook_checks_a_notes_files_line_length_and_allows_its_archive_folder(self):
        self.configure({"lane_prefix": "lane", "coordinator": "lane1", "state_dir": "state", "notes": {"path": "open.md", "max_line_chars": 8}})
        self.put("short\nthis is long\n", "open.md")
        self.put("# a\n", "archive/2026-12-29-open.md")
        found = state_check.problems(self.state, self.rule())
        self.assertEqual(len(found), 1)
        self.assertIn("open.md: has a line of 12 characters, over 8", found[0])


class NightlyTests(NotesSweepCase):

    def nightly(self):
        from tasks import dispatch_nightly
        said = []
        with mock.patch.dict(os.environ, {"LLMORCH_PROJECTS_FILE": str(self.projects)}), \
                mock.patch.object(notes_sweep, "live_facts", return_value=facts(pulls={1: "MERGED"})):
            dispatch_nightly.sweep_notes("demo", NOW, said.append)
        return said

    def test_the_nightly_applies_the_sweep_says_its_lines_and_never_stops_on_a_failure(self):
        self.put("- a (until #1)\n")
        said = self.nightly()
        self.assertEqual((len(said), said[0].startswith("notes sweep: moved coordination.md:1"), self.read()), (1, True, ""))
        self.assertEqual(self.nightly(), [])
        self.configure({"lane_prefix": "lane", "coordinator": "lane1", "state_dir": "state", "notes": []})
        self.assertTrue(self.nightly()[0].startswith("notes sweep: not run: "))
        self.configure(None)
        self.assertEqual(self.nightly(), [])


class RuleTextTests(NotesSweepCase):

    def test_the_coordinator_skill_names_the_file_that_holds_the_open_work_and_the_four_tags(self):
        text = coord_text.values(self.rule(), "coordination.md")["notes_rule"]
        self.assertIn("`coordination.md`", text)
        for tag in ("(until #N)", "(until item:<id>)", "(until YYYY-MM-DD HH:MM)", "(until pid:N)"):
            self.assertIn(tag, text)
        self.configure({"lane_prefix": "lane", "coordinator": "lane1", "state_dir": "state",
                        "notes": [{"path": "open.md", "max_line_chars": 90, "archive": "old"}]})
        text = coord_text.values(self.rule(), "coordination.md")["notes_rule"]
        self.assertIn("`open.md`", text)
        self.assertNotIn("`coordination.md`", text)
        self.assertIn("`old/`", text)
        self.assertIn("90 characters", text)

    def test_the_skill_names_each_notes_files_own_archive_folder(self):
        self.configure({"lane_prefix": "lane", "coordinator": "lane1", "state_dir": "state", "notes": [
            {"path": "open.md", "archive": "old"}, {"path": "b/work.md", "archive": "done"}, {"path": "c.md"}]})
        text = coord_text.values(self.rule(), "coordination.md")["notes_rule"]
        for pair in ("`open.md` to `old/`", "`b/work.md` to `done/`", "`c.md` to `archive/`"):
            self.assertIn(pair, text)


if __name__ == "__main__":
    unittest.main()
