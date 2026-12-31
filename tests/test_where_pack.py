"""agent_tools.where_pack: the files and symbols an item's text names, resolved at a commit with `where`'s index, as a capped list."""

import clean_env  # noqa: F401  # isort: skip
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from agent_tools import where, where_pack  # noqa: E402
from agent_tools.where_pack import Name  # noqa: E402

LONG = "def long_func(x):\n" + "".join(f"    x += {n}\n" for n in range(20)) + "    return x\n"
STATS = "class Stats:\n    def mean(self, xs):\n        return sum(xs) / len(xs)\n\n\n" + LONG
RUNNER = "from pkg import stats\n\n\ndef go(xs):\n    return stats.Stats().mean(xs) + stats.long_func(1)\n"
TESTS = "from pkg import stats\n\n\ndef test_mean():\n    assert stats.Stats().mean([2]) == 2\n"
ITEM = ("Change `Stats.mean` in pkg/stats.py:2-3 and see long_func, the run-stats command, missing_thing and docs/nowhere.md; "
        "the runner's go() stays as it is.")


class Names(unittest.TestCase):
    def test_paths_dotted_names_ticked_names_code_words_and_hyphened_words_each_once_in_the_texts_order(self):
        cases = (
            ("a path with a range, then the same path again", "edit tasks/a.py:3-9, then tasks/a.py",
             [Name("path", "tasks/a.py", 3, 9)]),
            ("a path with one line", "see a.json:4.", [Name("path", "a.json", 4, 4)]),
            ("dotted and ticked names, a call's parens dropped", "call `carry()` from dispatch_state.carry and Class::run",
             [Name("symbol", "carry"), Name("symbol", "dispatch_state.carry"), Name("symbol", "Class::run")]),
            ("snake and Camel words, a hyphened word", "one_in and MultiRead under gh-webhook-service",
             [Name("symbol", "one_in"), Name("symbol", "MultiRead"), Name("word", "gh-webhook-service")]),
            ("prose that names nothing", "e.g. a job, i.e. one; --install the 10-minute plan and Plain words",
             []),
            ("a ticked phrase is not a name", "run `where <symbol>` first", []),
        )
        for label, text, want in cases:
            with self.subTest(label):
                self.assertEqual(where_pack.names(text), want)


class Repo(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.git = ["git", "-C", str(self.root), "-c", "user.name=t", "-c", "user.email=t@example.com"]
        self.base = self.commit({"pkg/__init__.py": "", "pkg/stats.py": STATS, "pkg/runner.py": RUNNER,
                                 "tests/test_stats.py": TESTS, "docs/notes.md": "notes\n"}, init=True)

    def commit(self, files: dict, init: bool = False) -> str:
        for name, text in files.items():
            (self.root / name).parent.mkdir(parents=True, exist_ok=True)
            (self.root / name).write_text(text, encoding="utf-8")
        for args in ([["init", "-q"]] if init else []) + [["add", "."], ["commit", "-q", "-m", "c"]]:
            subprocess.run(self.git + args, check=True, capture_output=True)
        return where.resolve(str(self.root), "HEAD")


class Build(Repo):
    def test_each_name_that_resolves_is_an_entry_and_the_rest_are_counted(self):
        pack = where_pack.build(str(self.root), ITEM, self.base)
        self.assertEqual((pack.commit, pack.found, pack.unresolved, pack.cut), (self.base, 3, 2, 0))
        self.assertEqual(pack.lines[1:], [
            "- Stats.mean (method in Stats): pkg/stats.py:2-3",
            "        def mean(self, xs):",
            "            return sum(xs) / len(xs)",
            "  callers: pkg/runner.py:5",
            "  tests: tests/test_stats.py:5",
            "- pkg/stats.py:2-3 (of 27 lines)",
            "  used in: pkg/runner.py",
            "  tests: tests/test_stats.py",
            "- long_func (function): pkg/stats.py:6-27",
            "  callers: pkg/runner.py:5",
        ])
        self.assertIn(f"at {self.base[:12]}", pack.lines[0])
        self.assertIn("3 entries, 2 names that resolved to nothing left out", pack.lines[0])
        self.assertEqual(pack.stats(), {"commit": self.base, "found": 3, "unresolved": 2, "cut": 0, "lines": 11,
                                        "chars": len(pack.text())})

    def test_the_pack_is_read_at_the_named_commit_not_the_working_tree_or_a_later_commit(self):
        later = self.commit({"pkg/stats.py": "\n\n\n" + STATS + "\ndef missing_thing():\n    pass\n"})
        (self.root / "pkg" / "stats.py").write_text("gone\n", encoding="utf-8")
        at_base, at_later = (where_pack.build(str(self.root), ITEM, c) for c in (self.base, later))
        self.assertIn("- Stats.mean (method in Stats): pkg/stats.py:2-3", at_base.lines)
        self.assertIn("- Stats.mean (method in Stats): pkg/stats.py:5-6", at_later.lines)
        self.assertEqual((at_base.unresolved, at_later.unresolved), (2, 1))
        self.assertIn("- missing_thing (function): pkg/stats.py:32-33", at_later.lines)

    def test_a_word_or_snake_name_that_is_a_files_stem_is_that_file_and_a_word_that_is_none_is_not_counted(self):
        pack = where_pack.build(str(self.root), "the runner and stats modules: pkg-runner, runner_x, and stats_y", self.base)
        self.assertEqual((pack.found, pack.unresolved), (0, 2))
        pack = where_pack.build(str(self.root), "fix the stats module's runner: `runner`, then plain-words", self.base)
        self.assertEqual((pack.found, pack.unresolved, pack.lines[1]), (1, 0, "- pkg/runner.py:1-5 (of 5 lines)"))

    def test_the_cap_keeps_whole_entries_in_order_and_counts_the_cut(self):
        full = where_pack.build(str(self.root), ITEM, self.base)
        widest_head_extra = len(", 3 entries cut to fit")
        chars = len(full.text()) + widest_head_extra
        for max_lines, max_chars, found in ((len(full.lines), 10_000, 3), (len(full.lines) - 1, 10_000, 2), (7, 10_000, 1),
                                            (5, 10_000, 1), (100, chars, 3), (100, chars - 1, 2), (2, 10_000, 0)):
            with self.subTest(max_lines=max_lines, max_chars=max_chars):
                pack = where_pack.build(str(self.root), ITEM, self.base, max_lines, max_chars)
                self.assertEqual((pack.found, pack.cut), (found, 3 - found))
                self.assertLessEqual(len(pack.lines), max_lines)
                self.assertLessEqual(len(pack.text()), max_chars)
                if found:
                    self.assertIn(f"{3 - found} entries cut to fit" if found < 3 else "3 entries,", pack.lines[0])
        self.assertEqual(where_pack.build(str(self.root), ITEM, self.base, 2, 10_000).text(), "")

    def test_names_past_the_limit_are_not_looked_up_and_say_so(self):
        text = " ".join(f"name_{n}" for n in range(where_pack.MAX_NAMES + 3)) + " `Stats`"
        pack = where_pack.build(str(self.root), "`Stats` " + text, self.base)
        self.assertEqual((pack.found, pack.unresolved), (1, where_pack.MAX_NAMES - 1))
        self.assertIn(f"4 names past the first {where_pack.MAX_NAMES} not looked up", pack.lines[0])

    def test_a_commit_that_does_not_exist_is_refused(self):
        with self.assertRaises(where.WhereError):
            where_pack.build(str(self.root), ITEM, "0" * 40)


if __name__ == "__main__":
    unittest.main()
