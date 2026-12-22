"""agent_tools brief and board set-row on a temp project: the start footer and the coordination table's rows."""

import clean_env  # noqa: F401  # isort: skip
import contextlib
import io
import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from agent_tools import __main__ as cli  # noqa: E402

HEAD = ("You are {lane}. SILENT TERMINAL from your first turn (owner): print nothing in your terminal: "
        "no plans, no progress, no \"waiting\" lines, no CI results, no recap, no reply to callbacks "
        "or harness nudges (end such turns with no text at all). Status goes to havne1 by "
        "SendMessage only (one line when waiting >15 min on CI or blocked). Your only terminal text "
        "ever is the last line: `Reported to havne1: <branch>@<sha>.`")
READ = "Read havne-state/coordination.md \"Now\", then do this one task: {task}"
TOOLS = ("Tools (from {tools_dir}): agent_tools where <Symbol> before grep chains; build|ctest|tests "
         "<log> for failures; affected origin/main..HEAD for what to run. Verify scripts/verify.sh "
         "--changed plus the affected suites; changelog.d fragment if <cond>; no attribution lines. "
         "land.sh pr on green, then gh pr merge N --auto --squash. Report to havne1 by SendMessage, "
         "6 lines max.")
BOARD = {"file": "state/coordination.md", "section": "## Sessions", "max_lines": 40,
         "max_line_chars": 400}
LANES = {"template": [HEAD, READ, TOOLS], "board": BOARD}

SESSIONS = [
    "# Coordination", "", "## Now", "", "Nothing parked.", "", "## Sessions", "",
    "| Session | Model | Task |", "|---|---|---|",
    "| (main) | model-a | merges |",
    "| havne1 | model-a | coordinator |",
    "| havne2 | model-a | fix/flash-journal-notice: per-VIN journals, writes.md under 300, PR (started 12-11) |",
    "| havne3 | model-b | clear-ready (#230 open) |",
    "| laptop-claude [162aa8] | model-b | waits on havne2 |", "",
    "| havne9 | stray | a row below the table |", "",
    "## Later", "", "| Session | Model | Task |", "|---|---|---|", "| havne3 | x | y |",
]


def git(root: Path, *args: str) -> str:
    return subprocess.run(["git", "-C", str(root), "-c", "user.name=t", "-c", "user.email=t@example.invalid",
                           *args], capture_output=True, check=True).stdout.decode().strip()


def call(*argv: str) -> tuple:
    out, err = io.StringIO(), io.StringIO()
    with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
        status = cli.main(list(argv))
    return status, out.getvalue(), err.getvalue()


class ProjectCase(unittest.TestCase):
    lines = SESSIONS
    eol = "\n"

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.dir = Path(self.tmp.name)
        self.root = self.dir / "proj"
        (self.root / "state").mkdir(parents=True)
        (self.dir / "profile").mkdir()
        self.write_lanes(LANES)
        self.board = self.root / "state" / "coordination.md"
        self.write_board(self.lines)
        self.write_projects({"root": "proj", "github": "o/p", "profile": "profile"})
        patch = mock.patch.dict(os.environ, {"LLMORCH_PROJECTS_FILE": str(self.dir / "projects.json")})
        patch.start()
        self.addCleanup(patch.stop)

    def write_projects(self, entry: dict):
        (self.dir / "projects.json").write_text(json.dumps({"projects": {"havne": entry}}), encoding="utf-8")

    def write_lanes(self, config: dict):
        (self.dir / "profile" / "lanes.json").write_text(json.dumps(config), encoding="utf-8")

    def write_board(self, lines):
        self.board.write_bytes((self.eol.join(lines) + self.eol).encode("utf-8"))

    def board_lines(self) -> list:
        return self.board.read_bytes().decode("utf-8").split(self.eol)[:-1]

    def track(self):
        git(self.root, "init", "-q")
        git(self.root, "add", "-A")
        git(self.root, "commit", "-qm", "c")


class BriefTests(ProjectCase):
    def setUp(self):
        super().setUp()
        self.task = self.dir / "task.txt"
        self.task.write_text("fix/elm327-dump-wait-leftovers: #217 leftovers + include-block header\n",
                             encoding="utf-8")

    def brief(self, *extra: str) -> tuple:
        return call("brief", "--project", "havne", "--lane", "havne3", "--task-file", str(self.task), *extra)

    def test_the_footer_is_the_templates_parts_with_the_lane_the_task_and_the_tools_checkout(self):
        status, out, err = self.brief()
        tools = REPO_ROOT.as_posix()
        self.assertEqual((status, err), (0, ""))
        self.assertEqual(out.splitlines(), [
            HEAD.replace("{lane}", "havne3"),
            READ.replace("{task}", "fix/elm327-dump-wait-leftovers: #217 leftovers + include-block header"),
            TOOLS.replace("{tools_dir}", tools)])

    def test_a_placeholder_inside_the_task_is_text_not_expanded(self):
        self.task.write_text("explain {lane} and {tools_dir}", encoding="utf-8")
        self.assertIn("do this one task: explain {lane} and {tools_dir}", self.brief()[1])

    def test_json_answers_the_footer(self):
        status, out, _ = self.brief("--json")
        answer = json.loads(out)
        self.assertEqual((status, answer["lane"]), (0, "havne3"))
        self.assertEqual(answer["footer"].splitlines()[0], HEAD.replace("{lane}", "havne3"))

    def test_each_refusal_names_the_fix(self):
        def lanes(**change):
            self.write_lanes(LANES | change)

        def no_lanes():
            (self.dir / "profile" / "lanes.json").unlink()

        def no_profile():
            self.write_projects({"root": "proj", "github": "o/p"})

        def empty_task():
            self.task.write_text("  \n", encoding="utf-8")

        def gone_task():
            self.task.unlink()

        cases = [
            (no_lanes, "lanes.json", "create"),
            (no_profile, "profile", "projects.json"),
            (lambda: lanes(template=[HEAD, "no task here"]), "{task}", "template"),
            (lambda: lanes(template=["{lane} {task} {nope}"]), "{nope}", "template"),
            (lambda: lanes(template=[]), "template", "lines"),
            (empty_task, "task file", "empty"),
            (gone_task, "task file", "no such"),
        ]
        for setup, *words in cases:
            with self.subTest(words=words):
                setup()
                status, out, err = self.brief()
                self.assertEqual((status, out), (2, ""))
                for word in words:
                    self.assertIn(word, err)
                self.setUp()

    def test_a_lane_name_with_a_space_is_refused(self):
        status, _, err = call("brief", "--project", "havne", "--lane", "havne 3", "--task-file", str(self.task))
        self.assertEqual(status, 2)
        self.assertIn("lane", err)


class SetRowTests(ProjectCase):
    def set_row(self, key: str, text: str, *extra: str) -> tuple:
        return call("board", "set-row", key, text, "--project", "havne", *extra)

    def test_a_cell_text_replaces_the_task_cell_and_no_other_line_moves(self):
        status, out, err = self.set_row("havne3", "cleared")
        expected = [line.replace("| clear-ready (#230 open) |", "| cleared |") for line in SESSIONS]
        self.assertEqual((status, out, err), (0, "", ""))
        self.assertEqual(self.board_lines(), expected)

    def test_a_whole_row_replaces_the_row_when_its_first_cell_is_the_key(self):
        row = "| havne2 | model-a | clear-ready (#229 open) |"
        self.assertEqual(self.set_row("havne2", row)[0], 0)
        expected = list(SESSIONS)
        expected[SESSIONS.index(next(x for x in SESSIONS if x.startswith("| havne2 |")))] = row
        self.assertEqual(self.board_lines(), expected)

    def test_a_key_is_a_first_cell_in_the_sessions_table_only(self):
        self.assertEqual(self.set_row("laptop-claude [162aa8]", "cleared")[0], 0)
        self.assertEqual(self.set_row("(main)", "cleared")[0], 0)
        lines = self.board_lines()
        self.assertEqual(lines[-1], "| havne3 | x | y |")
        self.assertEqual([x for x in lines if x.endswith("| cleared |")],
                         ["| (main) | model-a | cleared |",
                          "| laptop-claude [162aa8] | model-b | cleared |"])

    def test_each_refusal_names_the_fix_and_leaves_the_file_alone(self):
        long_row = "| havne3 | m | " + "x" * 400 + " |"
        cases = [
            ("havne9", "cleared", [], "havne9", "havne1"),
            ("Task", "cleared", [], "Task", "havne1"),
            ("havne3", "a | b", [], "|", "/"),
            ("havne3", "a\nb", [], "line", "one"),
            ("havne3", "| havne2 | m | t |", [], "first cell", "havne3"),
            ("havne3", long_row, [], "400", "shorten"),
        ]
        before = self.board.read_bytes()
        for key, text, extra, *words in cases:
            with self.subTest(key=key, text=text[:12]):
                status, out, err = self.set_row(key, text, *extra)
                self.assertEqual((status, out), (2, ""))
                for word in words:
                    self.assertIn(word, err)
                if key == "Task":
                    self.assertNotIn("---", err)
                    self.assertNotIn("Session,", err)
                self.assertEqual(self.board.read_bytes(), before)

    def test_a_text_past_the_line_cap_is_cut_at_a_clause_to_fit(self):
        text = "; ".join(f"clause number {n}" for n in range(40))
        self.assertEqual(self.set_row("havne3", text)[0], 0)
        row = next(x for x in self.board_lines() if x.startswith("| havne3 |"))
        self.assertLessEqual(len(row), 400)
        self.assertTrue(row.endswith("...|".replace("|", " |")))
        self.assertIn("clause number 0;", row)
        status, out, _ = self.set_row("havne3", text)
        dropped = out.split(": ", 1)[1].strip()
        self.assertRegex(out, rf"^cut {len(dropped)} characters to fit the line cap: clause number \d+")
        self.assertTrue(text.endswith(dropped))

    def test_a_field_names_the_column_to_set(self):
        self.assertEqual(self.set_row("havne2", "model-z", "--field", "Model")[0], 0)
        row = next(x for x in self.board_lines() if x.startswith("| havne2 |"))
        self.assertTrue(row.startswith("| havne2 | model-z | fix/flash-journal-notice"))
        status, _, err = self.set_row("havne2", "x", "--field", "Nope")
        self.assertEqual(status, 2)
        self.assertIn("Model", err)

    def test_a_file_past_the_line_limit_is_refused_with_its_count(self):
        self.write_board(SESSIONS + ["pad"] * (41 - len(SESSIONS)))
        before = self.board.read_bytes()
        status, _, err = self.set_row("havne3", "cleared")
        self.assertEqual(status, 2)
        self.assertIn("41 lines", err)
        self.assertIn("40", err)
        self.assertIn("trim", err)
        self.assertEqual(self.board.read_bytes(), before)

    def test_a_file_at_the_limit_is_edited(self):
        self.write_board(SESSIONS + ["pad"] * (40 - len(SESSIONS)))
        self.assertEqual(self.set_row("havne3", "cleared")[0], 0)

    def test_a_key_twice_in_the_table_is_refused_with_its_lines(self):
        lines = list(SESSIONS)
        lines.insert(12, "| havne1 | model-a | again |")
        self.write_board(lines)
        status, _, err = self.set_row("havne1", "cleared")
        self.assertEqual(status, 2)
        self.assertIn("lines 12, 13", err)

    def test_a_missing_section_is_refused(self):
        self.write_board(["# Coordination", "", "| havne3 | m | t |"])
        status, _, err = self.set_row("havne3", "cleared")
        self.assertEqual(status, 2)
        self.assertIn("## Sessions", err)

    def test_the_rows_line_ending_stays(self):
        self.eol = "\r\n"
        self.write_board(SESSIONS)
        self.assertEqual(self.set_row("havne3", "cleared")[0], 0)
        raw = self.board.read_bytes()
        self.assertEqual(raw.count(b"\r\n"), len(SESSIONS))
        self.assertEqual(raw.count(b"\n"), len(SESSIONS))
        self.assertIn(b"| havne3 | model-b | cleared |\r\n", raw)

    def test_a_tracked_file_is_a_dry_run_until_apply(self):
        self.track()
        before = self.board.read_bytes()
        status, out, _ = self.set_row("havne3", "cleared")
        self.assertEqual(status, 0)
        self.assertEqual(self.board.read_bytes(), before)
        self.assertIn("+| havne3 | model-b | cleared |", out)
        self.assertIn("--apply", out)
        self.assertEqual(self.set_row("havne3", "cleared", "--apply")[0], 0)
        self.assertIn("| havne3 | model-b | cleared |", self.board_lines())

    def test_an_untracked_file_is_written_and_dry_run_writes_nothing(self):
        before = self.board.read_bytes()
        status, out, _ = self.set_row("havne3", "cleared", "--dry-run")
        self.assertEqual((status, self.board.read_bytes()), (0, before))
        self.assertIn("+| havne3 | model-b | cleared |", out)
        self.assertEqual(self.set_row("havne3", "cleared")[0], 0)
        self.assertIn("| havne3 | model-b | cleared |", self.board_lines())

    def test_json_answers_the_old_and_new_row(self):
        status, out, _ = self.set_row("havne3", "cleared", "--json")
        answer = json.loads(out)
        self.assertEqual(status, 0)
        self.assertEqual((answer["old"], answer["new"], answer["written"]),
                         ("| havne3 | model-b | clear-ready (#230 open) |",
                          "| havne3 | model-b | cleared |", True))

    def test_board_alone_names_its_subcommand(self):
        status, _, err = call("board")
        self.assertEqual(status, 2)
        self.assertIn("set-row", err)


if __name__ == "__main__":
    unittest.main()
