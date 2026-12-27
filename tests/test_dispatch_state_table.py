"""A safety task's state table: the brief step, and the push gate that refuses the first push without the table and its tests."""

import clean_env  # noqa: F401  # isort: skip
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from tasks import dispatch_config, dispatch_env, dispatch_job, dispatch_push_guard, dispatch_state, dispatch_state_table  # noqa: E402
from tests.dispatch_fakes import completed, make_config  # noqa: E402

DIR = "tests/tables"
ON = SimpleNamespace(state_table=DIR, trunk="main")
OFF = SimpleNamespace(state_table="", trunk="main")
TABLE = f"{DIR}/x.md"
HEAD = "| State | Action | Front end | Expected |\n|---|---|---|---|\n"
ROW = "| armed | merge | CLI | refused while a safety label holds |\n"
TEST = "tests/test_x_table.py"


def safety(**kw) -> dict:
    return {**dispatch_state.new_record("x", "task", "do x", "sonnet", "low", True, None), **kw}


class Setting(unittest.TestCase):
    def test_the_config_takes_a_folder_and_is_off_without_one(self):
        proj = mock.Mock(github="o/r", coordination=None, owner=None)
        proj.name = "demo"
        base = {"client": "agent", "settings_flag": "--settings", "worktree_root": "trees"}
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            self.assertEqual(dispatch_config.parse(base, proj, root, root).state_table, "")
            for block, want in (({"dir": "tests/tables"}, "tests/tables"), ({"dir": "docs/state/"}, "docs/state")):
                with self.subTest(block=block):
                    self.assertEqual(dispatch_config.parse({**base, "state_table": block}, proj, root, root).state_table, want)
            for bad in ("docs", {}, {"dir": ""}, {"dir": "/abs"}, {"dir": "../out"}, {"dir": "C:/x"}, {"dir": "a\\b"},
                        {"dir": "a b"}, {"dir": 3}, {"dir": "d", "on": True}):
                with self.subTest(bad=bad), self.assertRaisesRegex(dispatch_config.DispatchError,
                                                                   "dispatch.state_table takes"):
                    dispatch_config.parse({**base, "state_table": bad}, proj, root, root)


class Due(unittest.TestCase):
    def test_only_a_safety_tasks_own_rounds_get_the_step(self):
        cases = (("safety task", safety(), True), ("non-safety task", safety(safety=False), False),
                 ("fix round", safety(kind="fix"), False), ("report", safety(report=True), False),
                 ("batch member", safety(batch="b"), False), ("docs job", safety(docs=True), False),
                 ("docs area", safety(area="docs"), False))
        for name, rec, want in cases:
            with self.subTest(name):
                self.assertEqual(dispatch_state_table.due(ON, rec), want)
                self.assertEqual(bool(dispatch_state_table.step(ON, rec)), want)

    def test_the_setting_off_gives_no_step_for_a_safety_task(self):
        self.assertFalse(dispatch_state_table.due(OFF, safety()))
        self.assertEqual(dispatch_state_table.step(OFF, safety()), "")
        self.assertFalse(dispatch_state_table.due(SimpleNamespace(trunk="main"), safety()))

    def test_the_step_names_the_table_in_the_given_folder_its_columns_and_the_tests_line(self):
        text = dispatch_state_table.step(ON, safety())
        for part in (TABLE, "| State | Action | Front end | Expected |", "`Tests: <path>", "before the code",
                     "first push"):
            self.assertIn(part, text)
        self.assertIn("docs/other/x.md", dispatch_state_table.step(SimpleNamespace(state_table="docs/other"), safety()))

    def test_a_safety_task_brief_carries_the_step_only_with_the_setting(self):
        with tempfile.TemporaryDirectory() as tmp:
            on, off = make_config(Path(tmp), state_table=DIR), make_config(Path(tmp))
            with mock.patch("agent_tools.brief.build",
                            side_effect=lambda proj, lane, task_file: Path(task_file).read_text(encoding="utf-8")):
                text = dispatch_job.footer(None, on, safety(), "dispatch1", Path(tmp))
                plain = dispatch_job.footer(None, on, safety(safety=False), "dispatch1", Path(tmp))
                unset = dispatch_job.footer(None, off, safety(), "dispatch1", Path(tmp))
        self.assertIn(dispatch_state_table.step(on, safety()), text)
        self.assertIn(TABLE, text)
        self.assertLess(text.index("State table first"), text.index("Land step"))
        self.assertNotIn("State table first", plain)
        self.assertNotIn("State table first", unset)

    def test_build_writes_the_gate_for_a_safety_task_only_with_the_setting(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)

            def git(*a, **k):
                return completed(str(root / "hooks") if "--git-path" in a[0] else "")
            for state_table, rec, want in ((DIR, safety(), True), (DIR, safety(safety=False), False),
                                           (DIR, safety(kind="fix"), False), ("", safety(), False)):
                with self.subTest(state_table=state_table, kind=rec["kind"], safety=rec["safety"]):
                    files = dispatch_env.build(make_config(root, state_table=state_table), rec, git)
                    gate = files.hooks / dispatch_push_guard.TABLE_GATE
                    self.assertEqual(gate.is_file(), want)
                    if want:
                        self.assertIn(TABLE, gate.read_text(encoding="utf-8"))
                    self.assertIn(dispatch_push_guard.TABLE_GATE, (files.hooks / "pre-push").read_text(encoding="utf-8"))


class Gate(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        root = Path(self.tmp.name)
        self.repo, remote, self.folder = root / "repo", root / "remote.git", root / "guard"
        self.git(root, "init", "-q", "--bare", str(remote))
        self.git(root, "init", "-q", "-b", "main", str(self.repo))
        self.put("tests/test_old.py", "old\n")
        self.commit("one")
        self.git(self.repo, "remote", "add", "origin", str(remote))
        self.assertEqual(self.git(self.repo, "push", "-q", "origin", "main").returncode, 0)
        dispatch_push_guard.write(self.folder, "dispatch/x", self.repo / ".git" / "hooks")
        self.assertEqual(dispatch_state_table.write(ON, safety(), self.folder),
                         f"state-table gate: the first push needs {TABLE} and its tests")
        self.git(self.repo, "config", "core.hooksPath", self.folder.as_posix())

    def tearDown(self):
        self.tmp.cleanup()

    def git(self, cwd, *args):
        return subprocess.run(["git", "-C", str(cwd), *args], capture_output=True, text=True, encoding="utf-8", timeout=60)

    def put(self, name, text):
        path = self.repo / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8", newline="\n")

    def commit(self, message):
        self.git(self.repo, "add", "-A")
        out = self.git(self.repo, "-c", "user.name=t", "-c", "user.email=t@example.invalid", "commit", "-q",
                       "--allow-empty", "-m", message)
        self.assertEqual(out.returncode, 0, out.stderr)

    def push(self):
        return self.git(self.repo, "push", "-q", "origin", "HEAD:refs/heads/dispatch/x")

    def refused(self, why):
        out = self.push()
        self.assertNotEqual(out.returncode, 0, out.stderr)
        self.assertIn(f"dispatch state-table gate: refused: {why}", out.stderr)
        self.assertNotEqual(self.git(self.repo, "ls-remote", "--exit-code", "origin", "dispatch/x").returncode, 0)

    def test_a_first_push_without_the_table_is_refused(self):
        self.commit("code first")
        self.refused(f"{TABLE} is not in the pushed commit")

    def test_a_table_with_no_header_or_no_row_is_refused(self):
        self.put(TABLE, f"| a | b |\n|---|---|\n| 1 | 2 |\nTests: {TEST}\n")
        self.commit("no header")
        self.refused(f"{TABLE} has no header row")
        self.put(TABLE, f"{HEAD}\nTests: {TEST}\n")
        self.commit("no row")
        self.refused(f"{TABLE} has no row under its header")

    def test_a_table_with_no_tests_line_is_refused(self):
        self.put(TABLE, HEAD + ROW)
        self.commit("no tests line")
        self.refused(f"{TABLE} has no line Tests: <path>")

    def test_a_named_test_file_missing_or_unchanged_on_the_branch_is_refused(self):
        self.put(TABLE, f"{HEAD}{ROW}\nTests: `{TEST}`\n")
        self.commit("tests not written")
        self.refused(f"{TABLE} names the test file {TEST}, which is not in the pushed commit")
        self.put(TABLE, f"{HEAD}{ROW}\nTests: tests/test_old.py\n")
        self.commit("an old test file")
        self.refused(f"{TABLE} names the test file tests/test_old.py, which this branch does not change")

    def test_the_table_and_its_new_tests_pass_and_a_later_push_is_not_checked(self):
        self.put(TABLE, f"{HEAD}{ROW}{ROW}\nTests: {TEST}, tests/test_old.py\n")
        self.put(TEST, "new\n")
        self.put("tests/test_old.py", "old, with a row's test\n")
        self.commit("table and tests")
        out = self.push()
        self.assertEqual(out.returncode, 0, out.stderr)
        self.assertIn(f"dispatch state-table gate: {TABLE}, 2 rows, and its tests are in the pushed commit", out.stderr)
        self.git(self.repo, "rm", "-q", TABLE)
        self.commit("the code, table gone")
        out = self.push()
        self.assertEqual(out.returncode, 0, out.stderr)
        self.assertNotIn("state-table gate", out.stderr)

    def test_an_unread_trunk_checks_the_tests_exist_and_says_so(self):
        dispatch_state_table.write(SimpleNamespace(state_table=DIR, trunk="no-such-trunk"), safety(), self.folder)
        self.put(TABLE, f"{HEAD}{ROW}\nTests: tests/test_old.py\n")
        self.commit("table")
        out = self.push()
        self.assertEqual(out.returncode, 0, out.stderr)
        self.assertIn("origin/no-such-trunk cannot be read here", out.stderr)

    def test_no_gate_file_pushes_as_before(self):
        (self.folder / dispatch_push_guard.TABLE_GATE).unlink()
        self.commit("code")
        self.assertEqual(self.push().returncode, 0)


if __name__ == "__main__":
    unittest.main()
