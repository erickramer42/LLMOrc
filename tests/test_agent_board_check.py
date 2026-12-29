"""agent_tools board check, session and replace: a board's limits and schema from lanes.json, and edits kept inside them."""

import clean_env  # noqa: F401  # isort: skip
import io
import json
import os
import re
import sys
import tempfile
import threading
import time
import unittest
from datetime import date
from pathlib import Path
from unittest import mock

REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from agent_tools import board_check, board_edit, lane_config  # noqa: E402
from tests.test_agent_lanes import LANES, ProjectCase, call, git  # noqa: E402

RULES = {"max_bytes": 6000, "max_lines": 60, "max_line_chars": 400,
         "headings": ["# Coordination (local)", "## Now", "## Branches waiting", "## Sessions", "## Owner", "## Open"],
         "heading_patterns": [r"## v\d+\.\d+\.\d+ left$"], "dated": "## Now", "max_age_days": 1,
         "branch_pattern": r"`((?:feat|fix|test|docs)/[\w./-]+?)(?:@[0-9a-f]+)?`",
         "columns": ["Session", "Model", "Task"], "trim": "## Now", "trim_keep": ["owner"]}
TODAY = date(2026, 12, 4)
GOOD = "# Coordination (local)\n\n## Now (2026-12-04, 14:00)\n- x\n\n## Sessions\n\n## v0.9.1 left\n"
BOARD = "\n".join(["# Coordination (local)", "", "## Now (2026-12-04)", "- a; b; c", "", "## Sessions",
                   "| Session | Model | Task |", "|---|---|---|", "| s2 | m | old |", "", "## Owner", ""])


def rules(**over) -> board_check.Rules:
    return board_check.rules({"board": {"file": "b.md", "section": "## Sessions", **RULES, **over}})


class ShapeTests(unittest.TestCase):
    def test_each_shape_rule_as_havnes_selftest_pins_it(self):
        r = rules()
        cases = [
            ("a good board", board_check.shape_problems(GOOD, r, TODAY), []),
            ("a dated Now a day old", board_check.shape_problems(GOOD, r, date(2026, 12, 5)), []),
            ("a stale Now", board_check.shape_problems(GOOD, r, date(2026, 12, 6)),
             ["'## Now' is dated 2026-12-04: rewrite it for today"]),
            ("an unknown heading", board_check.shape_problems(GOOD + "## Notes\n", r, TODAY),
             ["line 9: heading '## Notes' is not one of the fixed sections"]),
            ("a release's left section", board_check.shape_problems(GOOD + "## v1.2.3 left\n", r, TODAY), []),
            ("too many lines", len(board_check.shape_problems(GOOD + "-\n" * 60, r, TODAY)), 1),
            ("a long line", len(board_check.shape_problems(GOOD + "x" * 401 + "\n", r, TODAY)), 1),
            ("too many bytes", any("bytes" in p for p in board_check.shape_problems(
                GOOD + ("x" * 300 + "\n") * 25, r, TODAY)), True),
            ("a branch is read from backticks", re.findall(r.branch_pattern, "`fix/a-b@0123abc` and `x/y`"),
             ["fix/a-b"]),
        ]
        for name, got, want in cases:
            with self.subTest(name):
                self.assertEqual(got, want)

    def test_a_date_that_is_not_one_is_a_problem_not_a_crash(self):
        self.assertEqual(board_check.shape_problems(GOOD.replace("2026-12-04", "2026-13-40"), rules(), TODAY),
                         ["'## Now' is dated 2026-13-40, not a date: write it as YYYY-MM-DD"])

    def test_a_heading_that_only_starts_like_the_dated_one_is_not_read(self):
        board = GOOD.replace("## Now (2026-12-04, 14:00)", "## Nowhere (2020-01-01)\n## Now (2026-12-04)")
        known = rules(headings=["## Nowhere", "## Now", "# Coordination (local)", "## Sessions"])
        self.assertEqual(board_check.shape_problems(board, known, TODAY), [])

    def test_the_table_header_and_each_rows_cell_count_follow_the_columns(self):
        r = rules()
        board = GOOD.replace("## Sessions\n", "## Sessions\n| Session | Task |\n|---|---|\n| s1 | a | b | c |\n")
        self.assertEqual(board_check.shape_problems(board, r, TODAY), [
            "line 7: the header is | Session | Task |, not | Session | Model | Task |",
            "line 9: 4 cells, the table has 3: a | inside a cell splits it, write it as /"])

    def test_a_rule_left_out_of_the_config_is_not_checked(self):
        bare = board_check.rules({"board": {"file": "b.md", "section": "## Sessions", "max_lines": 60,
                                            "max_line_chars": 400}})
        self.assertEqual(board_check.shape_problems(GOOD + "## Notes\n" + "x" * 7000 + "\n", bare, date(2027, 1, 1)),
                         ["line 10: 7000 chars (max 400): split or point to a brief"])

    def test_each_bad_rule_is_refused_with_the_fix(self):
        for over, says in (({"max_bytes": 0}, "board.max_bytes is a whole number"),
                           ({"headings": "## Now"}, "board.headings is a list"),
                           ({"heading_patterns": ["("]}, "is not a regex"),
                           ({"branch_pattern": "`[a-z/]+`"}, "one group"),
                           ({"dated": ""}, "board.dated is a non-empty string")):
            with self.subTest(over), self.assertRaisesRegex(lane_config.LaneConfigError, says):
                rules(**over)

    def test_the_hook_checks_only_an_edit_of_the_board(self):
        board = Path("state/coordination.md").resolve()
        hook = json.dumps({"tool_input": {"file_path": str(board)}})
        self.assertTrue(board_check.hook_target(hook, board))
        self.assertFalse(board_check.hook_target(json.dumps({"tool_input": {"file_path": "other/coordination.md"}}),
                                                 board))
        self.assertFalse(board_check.hook_target("not json", board))


class EditTests(unittest.TestCase):
    def test_each_edit_rule_as_havnes_selftest_pins_it(self):
        r = rules()
        t = board_edit.set_row(BOARD, r, "s2", "new")
        self.assertIn("| s2 | m | new |", t)
        self.assertNotIn("old", t)
        self.assertEqual(board_edit.set_row(BOARD, r, "s3", "first", {"Model": "m3"}).split("\n")[9],
                         "| s3 | m3 | first |")
        self.assertEqual(board_edit.set_row(BOARD, r, "s3", "first").split("\n")[9], "| s3 | - | first |")
        self.assertEqual(board_edit.replace_once(BOARD, "old", "x").count("| x |"), 1)
        t, cut = board_edit.trim_once(BOARD, r)
        self.assertEqual(("- a; b" in t and "; c" not in t, cut), (True, "; c"))
        small = rules(max_bytes=len(BOARD.encode()) - 3)
        t, cut = board_edit.fit(BOARD, small)
        self.assertEqual((len(t.encode()) <= small.max_bytes, cut), (True, ["; c"]))
        self.assertIsNone(board_edit.trim_once(BOARD.replace("a; b; c", "owner a; b"), r))
        nowhere = BOARD.replace("## Now (2026-12-04)", "## Nowhere\n- x; y\n## Now (2026-12-04)")
        self.assertEqual(board_edit.trim_once(nowhere, r)[1], "; c")

    def test_each_refused_edit(self):
        r = rules()
        for name, call_it in (("a pipe in a task", lambda: board_edit.set_row(BOARD, r, "s2", "a|b")),
                              ("an unknown column", lambda: board_edit.set_row(BOARD, r, "s2", "a", {"Lane": "x"})),
                              ("an absent substring", lambda: board_edit.replace_once(BOARD, "zzz", "x")),
                              ("a repeated substring", lambda: board_edit.replace_once(BOARD, "|", "x")),
                              ("no Sessions section", lambda: board_edit.set_row("# x\n", r, "s", "t"))):
            with self.subTest(name), self.assertRaises(board_edit.BoardEditError):
                call_it()


class HeadingAndFormTests(unittest.TestCase):
    def test_a_heading_matches_as_written_or_by_its_short_name(self):
        for name, line, heading, want in (("as written", "## Open (havne1)", "## Open (havne1)", True),
                                          ("short name", "## Open (havne1)", "## Open", True),
                                          ("bare", "## Open", "## Open", True),
                                          ("another suffix", "## Open (havne2)", "## Open (havne1)", False),
                                          ("a longer name", "## Opened", "## Open", False)):
            with self.subTest(name):
                self.assertEqual(board_check.same_heading(line, heading), want)

    def test_add_line_takes_the_heading_as_written_and_the_full_one_picks_its_own(self):
        text = "# Coordination (local)\n## Open (a)\n- one\n## Open (b)\n- two\n"
        for section in ("Open (b)", "## Open (b)"):
            with self.subTest(section):
                self.assertEqual(board_edit.add_line(text, section, "- new").split("\n")[5], "- new")
        self.assertEqual(board_edit.add_line(text, "Open", "- new").split("\n")[3], "- new")
        with self.assertRaises(board_edit.BoardEditError):
            board_edit.add_line(text, "Open (c)", "- new")

    def test_an_added_line_that_reads_as_a_bad_heading_is_refused_and_an_old_problem_does_not_block(self):
        r = rules()
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "b.md"
            path.write_text(BOARD, encoding="utf-8")
            done = board_edit.apply(path, r, lambda t: board_edit.add_line(t, "Owner", "#603 opened"), form=True)
            self.assertEqual(done.status, 1)
            self.assertIn("heading '#603 opened' is not one of the fixed sections", done.lines[0])
            self.assertEqual(path.read_text(encoding="utf-8"), BOARD)
            path.write_text(BOARD + "## Notes\n", encoding="utf-8")
            done = board_edit.apply(path, r, lambda t: board_edit.add_line(t, "Owner", "- #603 opened"), form=True)
            self.assertEqual((done.status, done.written), (0, True))
            self.assertIn("- #603 opened", path.read_text(encoding="utf-8"))


class ConcurrentEditTests(unittest.TestCase):
    def test_two_lanes_editing_at_once_both_keep_their_row(self):
        r = rules()
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "b.md"
            path.write_text(BOARD, encoding="utf-8")
            outcomes = {}

            def lane(key):
                def edit(text):
                    time.sleep(0.3)
                    return board_edit.set_row(text, r, key, f"task {key}")
                outcomes[key] = board_edit.apply(path, r, edit)

            threads = [threading.Thread(target=lane, args=(k,)) for k in ("s3", "s4")]
            for t in threads:
                t.start()
            for t in threads:
                t.join()
            text = path.read_text(encoding="utf-8")
            self.assertEqual({k: o.status for k, o in outcomes.items()}, {"s3": 0, "s4": 0})
            self.assertIn("| s3 |", text)
            self.assertIn("| s4 |", text)
            self.assertEqual(sorted(p.name for p in Path(tmp).iterdir()), ["b.md"])

    def test_a_lock_held_past_the_wait_refuses_and_a_stale_one_is_broken(self):
        r = rules()
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "b.md"
            path.write_text(BOARD, encoding="utf-8")
            lock = Path(tmp) / "b.md.lock"
            lock.write_text("", encoding="utf-8")
            with mock.patch.object(board_edit, "LOCK_WAIT_S", 0.0):
                held = board_edit.apply(path, r, lambda t: board_edit.set_row(t, r, "s3", "x"))
            self.assertEqual(held.status, 1)
            self.assertIn("held by another edit", held.lines[0])
            self.assertEqual(path.read_text(encoding="utf-8"), BOARD)
            old = time.time() - 3600
            os.utime(lock, (old, old))
            self.assertEqual(board_edit.apply(path, r, lambda t: board_edit.set_row(t, r, "s3", "x")).status, 0)
            self.assertFalse(lock.exists())


class CommandTests(ProjectCase):
    lines = BOARD.split("\n")[:-1]

    def setUp(self):
        super().setUp()
        self.write_lanes(LANES | {"board": LANES["board"] | RULES})
        today = mock.patch.object(board_check, "date", wraps=date)
        today.start().today.return_value = TODAY
        self.addCleanup(today.stop)

    def test_a_board_inside_its_limits_exits_0_and_one_past_them_exits_2_naming_each_problem(self):
        self.assertEqual(call("board", "check"), (0, "", ""))
        self.write_board(self.lines + ["## Notes", "see `fix/gone`"])
        status, out, err = call("board", "check")
        self.assertEqual((status, out), (2, ""))
        self.assertEqual(err.splitlines(), [
            "coordination.md is over its limits:",
            "- line 12: heading '## Notes' is not one of the fixed sections",
            "- fix/gone: no such branch here or on origin: drop its line"])

    def test_a_branch_the_trunk_holds_is_named_and_a_live_one_is_not(self):
        self.track()
        git(self.root, "branch", "fix/done")
        git(self.root, "checkout", "-qb", "fix/live")
        git(self.root, "commit", "-q", "--allow-empty", "-m", "live")
        git(self.root, "checkout", "-q", "-")
        git(self.root, "update-ref", "refs/remotes/origin/main", "HEAD")
        self.write_board(self.lines + ["- `fix/done@abc1234` and `fix/live`"])
        status, _, err = call("board", "check")
        self.assertEqual((status, err.splitlines()[1:]), (2, ["- fix/done: merged into origin/main: drop its line"]))

    def test_the_hook_passes_an_edit_of_another_file_and_checks_the_board(self):
        self.write_board(self.lines + ["## Notes"])
        for path, want in (("elsewhere.md", 0), (str(self.board), 2)):
            stdin = io.StringIO(json.dumps({"tool_input": {"file_path": path}}))
            with self.subTest(path), mock.patch("sys.stdin", stdin):
                self.assertEqual(call("board", "check", "--hook")[0], want)

    def test_session_sets_or_adds_a_row_and_keeps_the_line_endings(self):
        self.eol = "\r\n"
        self.write_board(self.lines)
        status, out, _ = call("board", "session", "s2", "new task")
        self.assertEqual(status, 0)
        self.assertTrue(out.startswith("ok: "))
        self.assertEqual(call("board", "session", "s9", "fresh", "--cell", "Model=m9")[0], 0)
        raw = self.board.read_bytes().decode("utf-8")
        self.assertNotIn("\n", raw.replace("\r\n", ""))
        self.assertIn("| s2 | m | new task |\r\n| s9 | m9 | fresh |\r\n", raw)

    def test_add_line_appends_under_its_section_and_prints_nothing(self):
        status, out, err = call("board", "add-line", "--section", "Owner", "- ask x")
        self.assertEqual((status, out, err), (0, "", ""))
        self.assertIn("## Owner\n- ask x\n", self.board.read_text(encoding="utf-8"))
        status, _, err = call("board", "add-line", "--section", "Nowhere", "- y")
        self.assertEqual(status, 1)
        self.assertIn("name an existing one", err)

    def test_add_line_and_board_pr_refuse_a_new_branch_board_check_would_refuse_and_keep_an_old_one(self):
        before = self.board.read_bytes()
        for args in (("add-line", "--section", "Owner", "- see `fix/gone`"),
                     ("pr", "603", "opened `fix/gone`", "--section", "Owner")):
            with self.subTest(args):
                status, _, err = call("board", *args)
                self.assertEqual(status, 1)
                self.assertIn("fix/gone: no such branch here or on origin: drop its line", err)
                self.assertEqual(self.board.read_bytes(), before)
        self.write_board(self.lines + ["- old `fix/gone`"])
        self.assertEqual(call("board", "add-line", "--section", "Owner", "- unrelated")[0], 0)
        self.assertIn("- unrelated", self.board.read_text(encoding="utf-8"))

    def test_an_edit_that_breaks_a_limit_is_refused_and_the_file_is_unchanged(self):
        before = self.board.read_bytes()
        status, _, err = call("board", "session", "s2", "x" * 450)
        self.assertEqual(status, 1)
        self.assertIn("refused, file unchanged: line over 400 chars", err)
        self.assertEqual(call("board", "replace", "| s2 |", "| s2 | a |")[0], 0)
        self.assertEqual(call("board", "replace", "zzz", "y")[:2], (1, ""))
        self.assertNotEqual(self.board.read_bytes(), before)

    def test_an_edit_over_the_byte_limit_trims_now_clauses_first(self):
        self.write_lanes(LANES | {"board": LANES["board"] | RULES | {"max_bytes": len(BOARD.encode()) + 8}})
        status, out, _ = call("board", "session", "s2", "a longer task")
        self.assertEqual(status, 0)
        self.assertEqual(out.splitlines()[0], "trimmed from ## Now: ; c")
        self.assertIn("- a; b", self.board.read_text(encoding="utf-8"))


class LiveConfigTest(unittest.TestCase):
    def test_havnes_lanes_json_rules_load(self):
        config = json.loads((REPO_ROOT / "profiles" / "havne" / "lanes.json").read_text(encoding="utf-8"))
        r = board_check.rules(config)
        self.assertEqual((r.max_lines, r.max_bytes, r.columns), (40, 6000, ("Session", "Model", "Task")))


if __name__ == "__main__":
    unittest.main()
