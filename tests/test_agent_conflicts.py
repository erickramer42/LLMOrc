"""agent_tools conflicts on temp git repositories, and the CHANGELOG union on Havne-style changelogs."""

import clean_env  # noqa: F401  # isort: skip
import contextlib
import io
import json
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from agent_tools import __main__ as cli  # noqa: E402
from agent_tools import changelog, conflicts  # noqa: E402

TOP = "# Changelog\n\nWhat changed.\n\n## [Unreleased]\n\n"
RELEASES = "## [0.9.0] - 2026-11-01\n\n### Added\n\n- **Old:** shipped.\n"
DUMP = "- **A dump reads the identification once:** before its reads."
FLASH = "- **Flash writes every sector:** the whole region, checked after."
FLASH_HEAD = "- **Flash writes every sector:** the whole region, checked after, and logged."
CLEAR = "- **Clear one module's codes:** through UDS 14."
UNLOCK = "- **Unlock a module:** `havne-cli stream --unlock`."


def log(*bullets: str, fixed=(), releases: str = RELEASES) -> str:
    out = TOP + "### Added\n\n" + "".join(b + "\n" for b in bullets) + "\n"
    if fixed:
        out += "### Fixed\n\n" + "".join(b + "\n" for b in fixed) + "\n"
    return out + releases


def git(root: Path, *args: str) -> str:
    return subprocess.run(["git", "-C", str(root), "-c", "user.name=t", "-c",
                           "user.email=t@example.invalid", *args],
                          capture_output=True, text=True, check=True).stdout.strip()


def commit(root: Path, files: dict, message: str, gone=()) -> str:
    for path, text in files.items():
        target = root / path
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(text, encoding="utf-8", newline="")
    for path in gone:
        git(root, "rm", "-q", path)
    git(root, "add", "-A")
    git(root, "commit", "-q", "-m", message)
    return git(root, "rev-parse", "HEAD")


class ChangelogUnionTest(unittest.TestCase):
    def test_union_cases(self):
        base = log(DUMP, FLASH)
        cases = [
            ("both add; a head bullet follows its head neighbor",
             log(DUMP, CLEAR, FLASH), log(DUMP, FLASH, UNLOCK),
             log(DUMP, CLEAR, FLASH, UNLOCK), (1, 0, 0, 0)),
            ("a bullet both sides add is kept once",
             log(DUMP, FLASH, UNLOCK), log(DUMP, FLASH, UNLOCK), log(DUMP, FLASH, UNLOCK),
             (0, 1, 0, 0)),
            ("a bullet one side edits keeps only the edit, never the base beside it",
             log(DUMP, FLASH_HEAD), log(DUMP, FLASH, fixed=[CLEAR]),
             log(DUMP, FLASH_HEAD, fixed=[CLEAR]), (1, 0, 1, 0)),
            ("a bullet one side removes stays removed",
             log(FLASH), log(DUMP, FLASH, UNLOCK), log(FLASH, UNLOCK), (0, 0, 1, 0)),
        ]
        for name, head, onto, want, counts in cases:
            with self.subTest(name):
                got = changelog.merge(base, head, onto)
                self.assertEqual(got.text, want)
                self.assertEqual((got.added, got.exact, got.dropped, len(got.near)), counts)

    def test_both_sides_edit_one_bullet_puts_both_in_markers(self):
        onto_edit = "- **Flash writes every sector:** the whole region, checked after twice."
        got = changelog.merge(log(DUMP, FLASH), log(DUMP, FLASH_HEAD), log(DUMP, onto_edit),
                              labels=("#139", "main"))
        self.assertIn(f"<<<<<<< #139\n{FLASH_HEAD}\n=======\n{onto_edit}\n>>>>>>> main\n",
                      got.text)
        self.assertEqual(len(got.near), 1)

    def test_refusals_name_what_to_resolve(self):
        cases = [
            ("both change the releases", log(DUMP, releases=RELEASES + "- **Head:** x.\n"),
             log(DUMP, releases=RELEASES + "- **Onto:** y.\n"), "releases below"),
            ("no Unreleased heading", "# Changelog\n", log(DUMP), "no '## [Unreleased]'"),
        ]
        for name, head, onto, said in cases:
            with self.subTest(name), self.assertRaises(changelog.ChangelogError) as raised:
                changelog.merge(log(DUMP), head, onto)
            self.assertIn(said, str(raised.exception))

    def test_multiline_bullet_moves_as_one(self):
        wrapped = "- **Wrapped:** first line\n  second line"
        got = changelog.merge(log(DUMP), log(DUMP, wrapped), log(DUMP, UNLOCK))
        self.assertIn(f"{DUMP}\n{wrapped}\n{UNLOCK}\n", got.text)


class ConflictsRepoTest(unittest.TestCase):
    def setUp(self):
        self.root = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.root, ignore_errors=True)
        git(self.root, "init", "-q", "-b", "main")
        commit(self.root, {"CHANGELOG.md": log(DUMP, FLASH), "core/a.cpp": "a\nb\nc\n",
                           "core/k.cpp": "k\n", "docs/n.md": "n\n"}, "base")
        git(self.root, "checkout", "-q", "-b", "topic")

    def run_cli(self, *args: str) -> tuple:
        out = io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(io.StringIO()):
            status = cli.main(["conflicts", *args, "--repo", str(self.root)])
        return status, out.getvalue()

    def test_kinds_hunks_and_sides(self):
        commit(self.root, {"core/a.cpp": "a\nB1\nc\n", "core/k.cpp": "kk\n",
                           "CHANGELOG.md": log(DUMP, FLASH, CLEAR)}, "feat: topic side")
        git(self.root, "checkout", "-q", "main")
        commit(self.root, {"core/a.cpp": "a\nB2\nc\n", "CHANGELOG.md": log(DUMP, FLASH, UNLOCK)},
               "fix: main side", gone=["core/k.cpp"])
        status, out = self.run_cli("topic", "--onto", "main", "--resolve-changelog",
                                   "--out-dir", str(self.root / "out"))
        self.assertEqual(status, 1)
        self.assertIn("3 files conflict, not only Markdown", out)
        self.assertIn('content core/a.cpp, 1 hunks; topic ', out)
        self.assertIn('"feat: topic side"', out)
        self.assertIn('"fix: main side"', out)
        self.assertIn("modify/delete core/k.cpp, deleted on main", out)
        self.assertIn("1 new head bullets, 0 exact duplicates dropped", out)
        written = next((self.root / "out").iterdir()).read_text(encoding="utf-8")
        self.assertEqual(written, log(DUMP, FLASH, CLEAR, UNLOCK))

    def test_clean_markdown_only_and_unreadable(self):
        commit(self.root, {"docs/n.md": "topic\n"}, "docs: topic")
        self.assertEqual(self.run_cli("topic", "--onto", "main")[0], 0)
        git(self.root, "checkout", "-q", "main")
        commit(self.root, {"docs/n.md": "main\n"}, "docs: main")
        status, out = self.run_cli("topic", "--onto", "main", "--json")
        self.assertEqual(status, 1)
        self.assertTrue(json.loads(out)["markdown_only"])
        self.assertEqual(self.run_cli("nope")[0], 2)

    def test_pull_request_fetched_without_refs_or_fetch_head(self):
        head = commit(self.root, {"docs/n.md": "topic\n"}, "docs: topic")
        remote = self.root / "remote.git"
        git(self.root, "clone", "-q", "--bare", str(self.root), str(remote))
        git(remote, "update-ref", "refs/pull/7/head", head)
        clone = self.root / "clone"
        git(self.root, "clone", "-q", "--single-branch", "-b", "main", str(remote), str(clone))
        refs = git(clone, "for-each-ref")
        got_head, got_onto = conflicts.sides(str(clone), "7", "main")
        self.assertEqual((got_head.label, got_head.commit), ("#7", head))
        self.assertEqual(got_onto.commit, git(self.root, "rev-parse", "main"))
        self.assertEqual(git(clone, "for-each-ref"), refs)
        self.assertFalse((clone / ".git" / "FETCH_HEAD").exists())


if __name__ == "__main__":
    unittest.main()
