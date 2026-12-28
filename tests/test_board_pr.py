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

    def test_merged_drops_the_board_line_and_settles_the_roadmap_line(self):
        status, out, err = self.run_board("254", "--merged")
        self.assertEqual((status, err), (0, ""))
        self.assertNotIn(BOARD[8], self.lines())
        roadmap = self.roadmap.read_text(encoding="utf-8")
        self.assertIn("- zero-row reads (#254) [done as #254]", roadmap)
        self.assertIn("- something else (#300)\n", roadmap)
        self.assertIn("line 2 marked [done as #254]", out)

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

    def test_a_line_with_no_bullet_is_set_and_dropped(self):
        status, _, _ = self.run_board("260", "opened, draft", "--section", "Open")
        self.assertEqual(status, 0)
        self.assertIn("#260 opened, draft", self.lines())
        status, _, _ = self.run_board("260", "green")
        self.assertEqual(status, 0)
        lines = self.lines()
        self.assertIn("#260 green", lines)
        self.assertNotIn("#260 opened, draft", lines)
        self.run_board("260", "--drop")
        self.assertFalse([x for x in self.lines() if x.startswith("#260")])
        self.assertEqual(board_pr.owned(["## #260 heading", "#260 line"], 260), [1])


if __name__ == "__main__":
    unittest.main()
