"""agent_tools board pr with a fake gh, a temp board and a temp roadmap: no network."""

import clean_env  # noqa: F401  # isort: skip
import contextlib
import io
import json
import os
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from agent_tools import __main__ as cli  # noqa: E402
from agent_tools import board_pr  # noqa: E402

MERGE = "9a9a9a9a" + "f" * 32
BOARD = ["# Coordination (local)", "", "## Sessions", "| Session | Model | Task |", "|---|---|---|",
         "| lane1 | Opus | #254 in a fix round; #255 next |", "", "## Open",
         "- #254 waits on CI (lane3)", "- #256 armed", "Gap: #254 is also named here", ""]
ROADMAP = "## Follow-ups\n- zero-row reads (#254)\n- something else (#300)\n"


class FakeGh:
    def __init__(self, state="MERGED", fail=False):
        self.state, self.fail, self.calls = state, fail, []

    def __call__(self, args, **_):
        self.calls.append(list(args))
        if args[:3] != ["gh", "pr", "view"]:
            raise AssertionError(f"unexpected call {args}")
        if self.fail:
            return SimpleNamespace(returncode=1, stdout=b"", stderr=b"HTTP 502")
        out = {"state": self.state, "mergeCommit": {"oid": MERGE} if self.state == "MERGED" else None}
        return SimpleNamespace(returncode=0, stdout=json.dumps(out).encode(), stderr=b"")


class Case(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.dir = Path(tmp.name)
        (self.dir / "proj" / "state").mkdir(parents=True)
        (self.dir / "profile").mkdir()
        self.board = self.dir / "proj" / "state" / "coordination.md"
        self.board.write_text("\n".join(BOARD), encoding="utf-8")
        self.roadmap = self.dir / "roadmap.md"
        self.roadmap.write_text(ROADMAP, encoding="utf-8")
        (self.dir / "profile" / "lanes.json").write_text(json.dumps({"template": ["lane {lane}", "task {task}"], "board": {
            "file": "state/coordination.md", "section": "## Sessions", "max_lines": 40, "max_line_chars": 400,
            "max_bytes": 6000}}), encoding="utf-8")
        (self.dir / "projects.json").write_text(json.dumps({"projects": {"havne": {
            "root": "proj", "github": "o/p", "profile": "profile"}}}), encoding="utf-8")
        cfg = {"roadmap": str(self.roadmap), "section": "^## Follow-ups"}
        for target in (mock.patch.dict(os.environ, {"LLMORCH_PROJECTS_FILE": str(self.dir / "projects.json"),
                                                    "LLMORCH_RECORDS_DIR": str(self.dir / "records")}),
                       mock.patch.object(board_pr.followups, "load_config", return_value=cfg),
                       mock.patch.object(board_pr.roadmap_stale, "records_of", return_value=[]),
                       mock.patch.object(board_pr.roadmap_stale, "other_projects", return_value=None)):
            target.start()
            self.addCleanup(target.stop)

    def run_board(self, *argv, gh=None):
        gh = gh or FakeGh()
        out, err = io.StringIO(), io.StringIO()
        with mock.patch("subprocess.run", gh), mock.patch("agent_tools.bounded.run", gh), \
                contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            try:
                status = cli.main(["board", "pr", *argv, "--project", "havne"])
            except SystemExit as exc:
                status = exc.code
        return status, out.getvalue(), err.getvalue()

    def lines(self) -> list[str]:
        return self.board.read_text(encoding="utf-8").split("\n")


class SetTest(Case):
    def test_set_replaces_the_line_that_starts_with_the_number_only(self):
        status, out, err = self.run_board("254", "- #254 green, hand-checked at d23b83eb")
        self.assertEqual((status, err), (0, ""))
        self.assertIn("board: ", out)
        lines = self.lines()
        self.assertEqual(lines[8], "- #254 green, hand-checked at d23b83eb")
        self.assertEqual(lines[5], BOARD[5])
        self.assertEqual(lines[10], BOARD[10])

    def test_a_text_without_the_number_gets_it_after_the_bullet(self):
        self.run_board("256", "- armed, CI running")
        self.assertEqual(self.lines()[9], "- #256 armed, CI running")
        status, _, err = self.run_board("256", "- #257 armed")
        self.assertEqual(status, 1)
        self.assertIn("starts with another number, not #256", err)

    def test_add_needs_a_section(self):
        status, _, err = self.run_board("260", "opened, draft")
        self.assertEqual(status, 1)
        self.assertIn("no line for #260: name --section", err)
        status, _, _ = self.run_board("260", "- opened, draft", "--section", "Open")
        self.assertEqual(status, 0)
        self.assertEqual(self.lines()[11], "- #260 opened, draft")

    def test_one_of_text_drop_or_merged(self):
        self.assertEqual(self.run_board("254")[0], 2)
        self.assertEqual(self.run_board("254", "x", "--drop")[0], 2)


HEADINGS = ["# Coordination (local)", "## Sessions", "## Open"]


class ShapeTest(Case):
    """A line board pr writes never makes a board that board check refuses."""

    def setUp(self):
        super().setUp()
        lanes = self.dir / "profile" / "lanes.json"
        data = json.loads(lanes.read_text(encoding="utf-8"))
        data["board"]["headings"] = HEADINGS
        lanes.write_text(json.dumps(data), encoding="utf-8")
        self.rules = board_pr.board_check.rules(data)

    def test_a_text_starting_with_the_number_gets_a_bullet(self):
        for number, text, want in ((603, "#603 opened", "- #603 opened"), (603, "PR #603 opened", "- PR #603 opened"),
                                   (603, "  #603 opened", "  - #603 opened"), (603, "- #603 opened", "- #603 opened"),
                                   (603, "opened", "- #603 opened"), (603, "  opened", "  - #603 opened")):
            with self.subTest(text):
                self.assertEqual(board_pr.line_for(number, text), want)

    def test_a_replaced_line_keeps_the_bullet_and_indent_it_had(self):
        for old, text, want in (("- #603 a", "#603 b", "- #603 b"), ("  - #603 a", "#603 b", "  - #603 b"),
                                ("  * #603 a", "b", "  * #603 b"), ("#603 a", "b", "- #603 b"),
                                ("  #603 a", "#603 b", "  - #603 b"),
                                ("  - #603 a", "- #603 b", "- #603 b")):
            with self.subTest(old, text=text):
                self.assertEqual(board_pr.line_for(603, text, old), want)

    def test_the_board_check_passes_after_a_set_or_an_add_of_a_text_with_the_number_and_no_bullet(self):
        self.assertEqual(self.run_board("254", "#254 green")[0], 0)
        self.assertEqual(self.run_board("260", "#260 opened", "--section", "Open")[0], 0)
        self.assertEqual(self.run_board("261", "opened", "--section", "Open")[0], 0)
        lines = self.lines()
        self.assertEqual((lines[8], lines[11], lines[12]), ("- #254 green", "- #260 opened", "- #261 opened"))
        text = "\n".join(lines)
        self.assertEqual(board_pr.board_check.shape_problems(text, self.rules, board_pr.board_check.date.today()), [])

    def test_a_new_shape_problem_is_refused_and_nothing_is_written(self):
        before = self.board.read_text(encoding="utf-8")
        for text in ("\n".join(BOARD) + "\n#603 x", "\n".join(BOARD) + "\n## Notes"):
            done = board_pr.apply(self.board, self.rules, lambda _, t=text: t)
            self.assertEqual(done.status, 1)
            self.assertFalse(done.written)
            self.assertIn("board check would refuse it", done.lines[0])
            self.assertEqual(self.board.read_text(encoding="utf-8"), before)

    def test_an_old_shape_problem_does_not_block_an_unrelated_line(self):
        self.board.write_text("\n".join(BOARD) + "\n## Notes\n", encoding="utf-8")
        status, _, err = self.run_board("256", "- armed, CI green")
        self.assertEqual((status, err), (0, ""))
        self.assertIn("- #256 armed, CI green", self.lines())
        self.assertEqual(self.run_board("260", "- opened", "--section", "Open")[0], 0)
        self.assertEqual(self.lines().count("## Notes"), 1)

    def test_a_second_bad_heading_is_new_even_when_the_same_one_is_already_there(self):
        self.board.write_text("\n".join(BOARD) + "\n## Notes\n", encoding="utf-8")
        done = board_pr.apply(self.board, self.rules, lambda t: t + "## Notes\n")
        self.assertEqual(done.status, 1)


TWO = ["# Coordination (local)", "## Open", "- plain", "## Open (havne1)", "- one", "## Open (havne2)", "- two", ""]


class SectionTest(Case):
    def added_under(self, section: str, board: list[str] = TWO) -> str:
        self.board.write_text("\n".join(board), encoding="utf-8")
        status, _, err = self.run_board("260", "- opened", "--section", section)
        self.assertEqual((status, err), (0, ""))
        lines = self.lines()
        return lines[lines.index("- #260 opened") - 1]

    def test_the_heading_as_written_picks_its_own_section(self):
        for section, above in (("Open (havne1)", "- one"), ("## Open (havne1)", "- one"),
                               ("Open (havne2)", "- two"), ("## Open (havne2)", "- two")):
            with self.subTest(section):
                self.assertEqual(self.added_under(section), above)

    def test_the_short_name_picks_the_bare_heading_and_a_missing_one_is_refused(self):
        self.assertEqual(self.added_under("Open"), "- plain")
        self.assertEqual(self.added_under("## Open", TWO[:1] + TWO[3:5] + TWO[1:3] + TWO[5:]), "- plain")
        status, _, err = self.run_board("261", "- opened", "--section", "Open (havne3)")
        self.assertEqual(status, 1)
        self.assertIn("no '## Open (havne3)' section", err)

    def test_the_short_name_finds_a_suffixed_heading_when_no_bare_one_exists(self):
        self.assertEqual(self.added_under("Open", ["# Coordination (local)", "## Open (havne1)", "- one", ""]), "- one")


class LimitTest(Case):
    def test_a_board_over_its_line_count_is_refused_and_unchanged(self):
        self.board.write_text("\n".join(BOARD[:-1] + [f"- note {i}" for i in range(29)]), encoding="utf-8")
        before = self.board.read_text(encoding="utf-8")
        status, _, err = self.run_board("260", "- new", "--section", "Open")
        self.assertEqual(status, 1)
        self.assertIn("41 lines (max 40)", err)
        self.assertEqual(self.board.read_text(encoding="utf-8"), before)

    def test_a_long_line_and_a_heavy_board_are_refused(self):
        status, _, err = self.run_board("254", "- " + "x" * 400)
        self.assertEqual(status, 1)
        self.assertIn("line 9: 407 chars (max 400)", err)
        self.board.write_text("\n".join(BOARD[:-1] + ["- " + "y" * 390] * 15), encoding="utf-8")
        status, _, err = self.run_board("254", "- #254 short")
        self.assertEqual(status, 1)
        self.assertRegex(err, r"\d+ bytes \(max 6000\)")

    def test_a_drop_is_never_refused_for_size(self):
        self.board.write_text("\n".join(BOARD[:-1] + [f"- note {i}" for i in range(35)]), encoding="utf-8")
        status, _, _ = self.run_board("254", "--drop")
        self.assertEqual(status, 0)
        self.assertNotIn(BOARD[8], self.lines())


class DropTest(Case):
    def test_drop_takes_the_line_out_and_leaves_rows_and_mentions(self):
        status, _, _ = self.run_board("254", "--drop")
        self.assertEqual(status, 0)
        lines = self.lines()
        self.assertNotIn(BOARD[8], lines)
        self.assertIn(BOARD[5], lines)
        self.assertIn(BOARD[10], lines)
        self.assertIn("board: no change", self.run_board("254", "--drop")[1])

    def test_merged_drops_the_board_line_and_marks_the_roadmap_line_by_its_ready_slug_only(self):
        self.roadmap.write_text("## Follow-ups\n- zero-row reads [ready: sonnet medium slug=zero-rows]\n"
                                "- zero-row tests (#254)\n- something else (#300)\n", encoding="utf-8")
        records = [{"item": "zero-rows", "pr": 254}]
        with mock.patch.object(board_pr.roadmap_stale, "records_of", return_value=records):
            status, out, err = self.run_board("254", "--merged")
        self.assertEqual((status, err), (0, ""))
        self.assertNotIn(BOARD[8], self.lines())
        roadmap = self.roadmap.read_text(encoding="utf-8")
        self.assertIn("- zero-row reads (ready: sonnet medium slug=zero-rows) [done as #254]\n", roadmap)
        self.assertIn("- zero-row tests (#254)\n", roadmap)
        self.assertIn("- something else (#300)\n", roadmap)
        self.assertIn("line 2 marked [done as #254]", out)
        self.assertIn("line 3 cites #254, not marked", out)

    def test_merged_refuses_an_open_or_unread_pull_request_and_changes_nothing(self):
        for gh, said in ((FakeGh("OPEN"), "is open on GitHub, not merged"), (FakeGh(fail=True), "the merge is not known")):
            status, _, err = self.run_board("254", "--merged", gh=gh)
            self.assertEqual(status, 1)
            self.assertIn(said, err)
            self.assertEqual(self.lines(), BOARD)
            self.assertEqual(self.roadmap.read_text(encoding="utf-8"), ROADMAP)

    def test_an_unread_roadmap_leaves_the_board_as_it_was(self):
        self.roadmap.unlink()
        status, _, err = self.run_board("254", "--merged")
        self.assertEqual(status, 1)
        self.assertIn("refused, board unchanged: cannot read the roadmap", err)
        self.assertEqual(self.lines(), BOARD)

    def test_a_roadmap_file_item_doing_is_done_at_the_merge_commit(self):
        rows = [{"id": "zero-rows", "state": "doing", "title": "zero-row reads (#254)"},
                {"id": "other", "state": "open", "title": "zero-row tests (#254)"},
                {"id": "far", "state": "doing", "title": "unrelated (#300)"}]
        done = mock.Mock(return_value={})
        with mock.patch.object(board_pr.followups, "load_config", return_value={"source": "roadmap"}), \
                mock.patch.object(board_pr.followups, "roadmap_rows", return_value=rows), \
                mock.patch.object(board_pr.roadmap, "config", return_value="cfg"), \
                mock.patch.object(board_pr.roadmap, "on_trunk", return_value=MERGE), \
                mock.patch.object(board_pr.roadmap, "done", done):
            status, out, _ = self.run_board("254", "--merged")
        self.assertEqual(status, 0)
        done.assert_called_once()
        self.assertEqual(done.call_args.args[:3], ("cfg", "zero-rows", MERGE))
        self.assertIn("roadmap: zero-rows done at 9a9a9a9a", out)
        self.assertIn("roadmap: other is open, not doing: settle it by hand", out)

    def roadmap_file(self, rows):
        return (mock.patch.object(board_pr.followups, "load_config", return_value={"source": "roadmap"}),
                mock.patch.object(board_pr.followups, "roadmap_rows", return_value=rows),
                mock.patch.object(board_pr.roadmap, "config", return_value="cfg"))

    def test_a_merge_commit_off_the_trunk_changes_no_item_and_no_board(self):
        rows = [{"id": "a", "state": "doing", "title": "first (#254)"},
                {"id": "b", "state": "doing", "title": "second (#254)"}]
        done = mock.Mock(return_value={})
        off = board_pr.roadmap.RoadmapError(f"{MERGE} is not on origin/dev: land it first, then mark it done")
        with contextlib.ExitStack() as stack:
            for p in self.roadmap_file(rows):
                stack.enter_context(p)
            stack.enter_context(mock.patch.object(board_pr.roadmap, "on_trunk", side_effect=off))
            stack.enter_context(mock.patch.object(board_pr.roadmap, "done", done))
            status, _, err = self.run_board("254", "--merged")
        self.assertEqual(status, 1)
        self.assertIn("refused, board unchanged: ", err)
        self.assertIn("is not on origin/dev", err)
        done.assert_not_called()
        self.assertEqual(self.lines(), BOARD)

    def test_a_failed_board_write_after_the_settle_is_a_refusal_that_names_it(self):
        rows = [{"id": "zero-rows", "state": "doing", "title": "zero-row reads (#254)"}]
        with contextlib.ExitStack() as stack:
            for p in self.roadmap_file(rows):
                stack.enter_context(p)
            stack.enter_context(mock.patch.object(board_pr.roadmap, "on_trunk", return_value=MERGE))
            stack.enter_context(mock.patch.object(board_pr.roadmap, "done", return_value={}))
            stack.enter_context(mock.patch.object(board_pr.board_edit, "write", side_effect=PermissionError("locked")))
            status, _, err = self.run_board("254", "--merged")
        self.assertEqual(status, 1)
        self.assertIn("roadmap: zero-rows done at 9a9a9a9a", err)
        self.assertIn("refused: the board write failed (locked), so the line is still there, the roadmap lines above "
                      "stay settled: rerun to drop it", err)
        self.assertEqual(self.lines(), BOARD)

    def test_a_text_with_no_bullet_is_set_and_dropped_as_a_bullet_line(self):
        status, _, _ = self.run_board("260", "opened, draft", "--section", "Open")
        self.assertEqual(status, 0)
        self.assertIn("- #260 opened, draft", self.lines())
        status, _, _ = self.run_board("260", "green")
        self.assertEqual(status, 0)
        lines = self.lines()
        self.assertIn("- #260 green", lines)
        self.assertNotIn("- #260 opened, draft", lines)
        self.run_board("260", "--drop")
        self.assertFalse([x for x in self.lines() if x.lstrip("- ").startswith("#260")])
        self.board.write_text("\n".join(BOARD[:-1] + ["#260 old"]), encoding="utf-8")
        self.run_board("260", "new")
        self.assertIn("- #260 new", self.lines())
        self.assertEqual(board_pr.owned(["## #260 heading", "#260 line"], 260), [1])


if __name__ == "__main__":
    unittest.main()
