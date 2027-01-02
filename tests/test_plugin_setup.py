"""`plugin setup`: what it detects in a repository, the files it writes asking per file, and the uninstall that removes them."""

import clean_env  # noqa: F401  # isort: skip
import io
import json
import os
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from plugin import exclude, install, setup_repo
from tasks import projects

PY_UNITTEST = ["python", "-m", "unittest", "discover"]
SKILLS = install.manifest()["clients"]["mcp-json"]["skills_dirs"][0]
FIRST = [".llmorch/projects.json", ".llmorch/profile/lanes.json",
         *(f"{SKILLS}/{name}/SKILL.md" for name in install.manifest()["setup"]["skills"])]


def git(root, *args):
    return subprocess.run(["git", "-C", str(root), "-c", "user.name=t", "-c", "user.email=t@t", *args],
                          capture_output=True, text=True, check=True).stdout


def write(root: Path, files: dict) -> list:
    for rel, text in files.items():
        (root / rel).parent.mkdir(parents=True, exist_ok=True)
        (root / rel).write_text(text, encoding="utf-8")
    return sorted(files)


class DetectTests(unittest.TestCase):
    def test_language_and_test_command_from_the_files(self):
        cases = [
            ({"calc.py": "", "tests/test_calc.py": ""}, "python", [*PY_UNITTEST, "-s", "tests"]),
            ({"calc.py": "", "test_calc.py": ""}, "python", PY_UNITTEST),
            ({"a/calc_test.py": "", "b/x_test.py": ""}, "python", [*PY_UNITTEST, "-p", "*_test.py"]),
            ({"pyproject.toml": "[tool.pytest.ini_options]\n", "calc.py": ""}, "python", ["python", "-m", "pytest", "-q"]),
            ({"calc.py": "", "tests/conftest.py": ""}, "python", ["python", "-m", "pytest", "-q"]),
            ({"calc.py": ""}, "python", None),
            ({"Cargo.toml": "", "src/main.rs": ""}, "rust", ["cargo", "test"]),
            ({"go.mod": "", "main.go": ""}, "go", ["go", "test", "./..."]),
            ({"package.json": '{"scripts": {"test": "jest"}}'}, "javascript", ["npm", "test"]),
            ({"package.json": '{"scripts": {"test": "echo \\"Error: no test specified\\" && exit 1"}}'}, "javascript", None),
            ({"package.json": "not json", "Makefile": "test:\n\tnode t.js\n"}, "javascript", ["make", "test"]),
            ({"a.c": "", "b.c": "", "c.py": "", "Makefile": "all:\n"}, "c", None),
            ({"README.md": ""}, None, None),
        ]
        for files, lang, test in cases:
            with self.subTest(files=files), tempfile.TemporaryDirectory() as tmp:
                names = write(Path(tmp), files)
                self.assertEqual(setup_repo.language(Path(tmp), names), lang)
                self.assertEqual(setup_repo.test_command(Path(tmp), names, lang), test)


class SetupTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.repo = Path(tmp.name) / "fixture"
        self.repo.mkdir()
        write(self.repo, {"calc.py": "def add(a, b):\n    return a + b\n", "test_calc.py": "import calc\n"})
        git(self.repo, "init", "-q", "-b", "main")
        git(self.repo, "add", "-A")
        git(self.repo, "commit", "-qm", "fixture")
        self.exclude = exclude.exclude_file(self.repo)
        self.exclude_before = self.exclude.read_bytes() if self.exclude.is_file() else None
        self.asked = []

    def ask(self, answer=True, no=()):
        def inner(question):
            self.asked.append(question)
            return answer and not any(f" {n} " in question for n in no)
        return inner

    def status(self, *flags):
        return git(self.repo, "status", "--porcelain", *flags)

    def test_setup_asks_per_file_hides_them_reruns_clean_and_uninstall_leaves_nothing(self):
        dry = setup_repo.setup(str(self.repo), self.ask(False), dry_run=True)
        self.assertEqual((dry["result"], dry["planned"], self.asked, self.status("--ignored")), ("dry run", FIRST, [], ""))
        self.assertEqual((dry["project"], dry["language"], dry["test"], dry["trunk"]),
                         ("fixture", "python", "python -m unittest discover", "main"))
        self.assertEqual(dry["next"], "")

        done = setup_repo.setup(str(self.repo), self.ask())
        self.assertEqual((done["result"], done["written"]), ("written", FIRST))
        self.assertEqual(len(self.asked), len(FIRST))
        self.assertEqual(done["next"], "llmorch-tools precheck --project fixture --repo .")
        self.assertEqual(self.status(), "")
        entry = json.loads((self.repo / FIRST[0]).read_text(encoding="utf-8"))["projects"]["fixture"]
        self.assertEqual(entry, {"root": "..", "profile": "profile"})
        lanes = json.loads((self.repo / FIRST[1]).read_text(encoding="utf-8"))
        self.assertEqual(lanes, {"precheck": {"checks": [{"name": "tests", "argv": PY_UNITTEST}]}})
        self.assertEqual([o["name"] for o in done["off"]],
                         [o["name"] for o in install.manifest()["setup"]["off"]])
        self.assertIn("llmorch-tasks dispatch fill --project fixture", [o["on"] for o in done["off"]])

        again = setup_repo.setup(str(self.repo), self.ask())
        self.assertEqual((again["result"], again["written"], len(self.asked)), ("nothing to change", [], len(FIRST)))

        sub = self.repo / "sub"
        sub.mkdir()
        cwd = os.getcwd()
        os.chdir(sub)
        self.addCleanup(os.chdir, cwd)
        with mock.patch.object(projects, "REPO_ROOT", self.repo):
            self.assertEqual(projects.projects_path().resolve(), (self.repo / FIRST[0]).resolve())
        os.chdir(cwd)
        sub.rmdir()

        gone = setup_repo.uninstall(str(self.repo), self.ask())
        self.assertEqual((gone["result"], gone["removed"]), ("removed", FIRST))
        self.assertEqual(self.status("--ignored"), "")
        self.assertEqual(self.exclude.read_bytes() if self.exclude.is_file() else None, self.exclude_before)
        with self.assertRaises(install.UsageError):
            setup_repo.uninstall(str(self.repo), self.ask())

    def test_a_file_there_before_setup_is_the_same_after_uninstall(self):
        before = {FIRST[0]: '{"projects": {"other": {"root": "../../other"}}}\r\n',
                  FIRST[2]: f"{install.SKILL_MARKER}\nan older skill\n"}
        for rel, text in before.items():
            (self.repo / rel).parent.mkdir(parents=True, exist_ok=True)
            (self.repo / rel).write_bytes(text.encode("utf-8"))
        status = self.status("--ignored")
        self.assertEqual(setup_repo.setup(str(self.repo), self.ask())["written"], FIRST)
        self.assertEqual(set(json.loads((self.repo / FIRST[0]).read_text(encoding="utf-8"))["projects"]),
                         {"other", "fixture"})
        gone = setup_repo.uninstall(str(self.repo), self.ask())
        self.assertEqual({rel: (self.repo / rel).read_bytes().decode("utf-8") if (self.repo / rel).is_file() else None
                          for rel in before}, before)
        self.assertEqual((gone["result"], gone["removed"], gone["restored"]),
                         ("removed", [f for f in FIRST if f not in before], list(before)))
        self.assertEqual((self.status("--ignored"), self.exclude.read_bytes() if self.exclude.is_file() else None),
                         (status, self.exclude_before))

    def test_a_declined_file_is_not_written_or_recorded_and_a_rerun_offers_it_again(self):
        answer = setup_repo.setup(str(self.repo), self.ask(no=[FIRST[1]]))
        self.assertEqual((answer["written"], answer["declined"]), ([f for f in FIRST if f != FIRST[1]], [FIRST[1]]))
        self.assertFalse((self.repo / FIRST[1]).exists())
        self.assertNotIn(FIRST[1], setup_repo.read_record(self.repo)["files"])
        self.assertEqual(setup_repo.setup(str(self.repo), self.ask())["written"], [FIRST[1]])

    def test_a_file_changed_since_setup_is_kept_with_the_record_until_it_is_gone(self):
        setup_repo.setup(str(self.repo), self.ask(), test="python -m pytest tests")
        lanes = json.loads((self.repo / FIRST[1]).read_text(encoding="utf-8"))
        self.assertEqual(lanes["precheck"]["checks"][0]["argv"], ["python", "-m", "pytest", "tests"])
        (self.repo / FIRST[1]).write_text("{}\n", encoding="utf-8")
        for _ in range(2):
            kept = setup_repo.uninstall(str(self.repo), self.ask())
            self.assertEqual((kept["result"], kept["kept"]), ("partly removed", [FIRST[1]]))
        self.assertIn(f"/{setup_repo.LOCAL_DIR}/", self.exclude.read_text(encoding="utf-8").splitlines())
        (self.repo / FIRST[1]).unlink()
        self.assertEqual(setup_repo.uninstall(str(self.repo), self.ask())["result"], "removed")
        self.assertEqual(self.status("--ignored"), "")

    def test_commit_leaves_the_files_for_git_and_adds_no_exclude_line(self):
        setup_repo.setup(str(self.repo), self.ask(), commit=True)
        self.assertIn("?? .llmorch/", self.status())
        self.assertEqual(self.exclude.read_bytes() if self.exclude.is_file() else None, self.exclude_before)

    def test_enable_writes_an_off_skill_and_refuses_what_setup_cannot_turn_on(self):
        docs = f"{SKILLS}/llmorch-docs/SKILL.md"
        answer = setup_repo.setup(str(self.repo), self.ask(), enable=["llmorch-docs"])
        self.assertIn(docs, answer["written"])
        self.assertNotIn("llmorch-docs", [o["name"] for o in answer["off"]])
        self.assertIn("llmorch-docs", answer["on"])
        self.assertIn("llmorch-docs", setup_repo.setup(str(self.repo), self.ask())["on"])
        for name, says in (("nothing", "names nothing setup leaves off"),
                           ("dispatcher", "run: llmorch-tasks dispatch fill --project fixture")):
            with self.subTest(name=name), self.assertRaises(install.UsageError) as err:
                setup_repo.setup(str(self.repo), self.ask(), enable=[name])
            self.assertIn(says, str(err.exception))

    def test_a_question_needs_a_terminal_or_yes(self):
        self.assertTrue(setup_repo.terminal_ask(True, stdin=io.StringIO())("q"))
        with self.assertRaises(install.UsageError):
            setup_repo.terminal_ask(False, stdin=io.StringIO())
        tty = io.StringIO("y\nno\n")
        tty.isatty = lambda: True
        out = io.StringIO()
        ask = setup_repo.terminal_ask(False, stdin=tty, out=out)
        self.assertEqual((ask("write a?"), ask("write b?")), (True, False))
        self.assertEqual(out.getvalue(), "write a? [y/N] write b? [y/N] ")


if __name__ == "__main__":
    unittest.main()
