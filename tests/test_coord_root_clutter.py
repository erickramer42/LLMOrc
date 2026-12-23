import clean_env  # noqa: F401  # isort: skip
import subprocess
import unittest

from plugin.hooks import root_clutter
from tests.coord_support import CoordCase, run_hook


class RootClutterTests(CoordCase):
    def setUp(self):
        super().setUp()
        self.repo = self.tmp / "repo"
        (self.repo / "src").mkdir(parents=True)
        self.git("init", "-q", "-b", "main")
        (self.repo / ".gitignore").write_text("*.o\n", encoding="utf-8")
        (self.repo / "tracked.log").write_text("x", encoding="utf-8")
        self.git("add", "-A")
        self.git("-c", "user.name=t", "-c", "user.email=t@example.invalid", "commit", "-qm", "base")
        self.configure({"lane_prefix": "lane", "coordinator": "lane1", "state_dir": "state", "scratch_dir": "scratch-out"})

    def git(self, *args):
        subprocess.run(["git", "-C", str(self.repo), *args], check=True, capture_output=True)

    def hook(self, tool, **given):
        return run_hook(root_clutter, self.argv(), {"tool_name": tool, "cwd": str(self.repo), "tool_input": given})

    def test_a_new_log_draft_or_scratch_file_at_the_root_is_refused_naming_the_out_folder(self):
        for tool, given in (("Write", {"file_path": str(self.repo / "vt-1.log")}),
                            ("Write", {"file_path": str(self.repo / "pr-body.md")}),
                            ("Write", {"file_path": str(self.repo / "contributing.md")}),
                            ("Write", {"file_path": str(self.repo / "PR_BODY.md")}),
                            ("Write", {"file_path": str(self.repo / "tmp_fix.py")}),
                            ("Bash", {"command": "python run.py > build-1.log 2>&1"}),
                            ("Bash", {"command": "echo hi >> notes.txt"}),
                            ("PowerShell", {"command": "ls | tee -a list.txt"}),
                            ("Bash", {"command": 'echo hi > "draft.md"'}),
                            ("Bash", {"command": "bash -c 'echo hi > draft.md'"}),
                            ("Bash", {"command": 'git commit -m "x" && echo hi > draft.md'}),
                            ("Bash", {"command": "sh <<EOF\necho hi > draft.md\nEOF"}),
                            ("Bash", {"command": 'echo "$(echo hi > draft.md)"'}),
                            ("Bash", {"command": "cat <<'EOF' > draft.md\nbody\nEOF"})):
            with self.subTest(tool=tool, given=given):
                code, _, err = self.hook(tool, **given)
                self.assertEqual(code, 2)
                self.assertIn("denied:", err)
                self.assertIn("would be a new untracked file at the repository root", err)
                self.assertIn("write it in `scratch-out`", err)

    def test_everything_else_passes(self):
        (self.repo / "old.log").write_text("x", encoding="utf-8")
        for tool, given in (("Write", {"file_path": str(self.repo / "src" / "vt-1.log")}),
                            ("Write", {"file_path": str(self.repo / "tracked.log")}),
                            ("Write", {"file_path": str(self.repo / "old.log")}),
                            ("Write", {"file_path": str(self.repo / "build.o")}),
                            ("Write", {"file_path": str(self.repo / "module.py")}),
                            ("Write", {"file_path": str(self.repo / "CONTRIBUTING.md")}),
                            ("Write", {"file_path": str(self.repo / "CHANGELOG.md")}),
                            ("Bash", {"command": "echo x > NOTES.local.md"}),
                            ("Write", {"file_path": str(self.tmp / "elsewhere.log")}),
                            ("Write", {"file_path": str(self.repo / "nodir" / "x.log")}),
                            ("Edit", {"file_path": str(self.repo / "vt-1.log")}),
                            ("Bash", {"command": "make 2>&1 | tail -5 > /dev/null"}),
                            ("Bash", {"command": "make > $OUT/build.log"}),
                            ("Bash", {"command": "make > src/build.log"}),
                            ("Bash", {"command": "git log > /dev/null 2>&1; echo 1>&2"}),
                            ("Bash", {"command": 'git commit -m "rename draft -> notes.md"'}),
                            ("Bash", {"command": "git commit -m 'move a >> log.txt'"}),
                            ("Bash", {"command": "git commit -F - <<'EOF'\nnotes -> draft.md\nEOF"}),
                            ("Bash", {"command": "cat <<EOF > src/x.md\nsee > notes.md\nEOF"}),
                            ("PowerShell", {"command": "git commit -m 'rename draft -> notes.md'"}),
                            ("Write", {"file_path": str(self.repo / "requirements.txt")}),
                            ("Write", {"file_path": str(self.repo / "requirements-dev.txt")}),
                            ("Bash", {"command": "pip freeze > requirements.txt"}),
                            ("Bash", {"command": "echo hi > src/notes.md # then > draft.md"})):
            with self.subTest(tool=tool, given=given):
                self.assertEqual(self.hook(tool, **given)[0], 0)

    def test_a_project_with_no_out_folder_or_no_coordination_still_refuses_and_says_where_to_look(self):
        for entry in ("default", None):
            self.configure(entry)
            code, _, err = self.hook("Write", file_path=str(self.repo / "x.log"))
            self.assertEqual(code, 2)
            self.assertIn("the project's out folder (coordination.scratch_dir)", err)


if __name__ == "__main__":
    unittest.main()
