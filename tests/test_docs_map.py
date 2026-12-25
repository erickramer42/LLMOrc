"""Tests of scripts/docs_map.py: the path-to-doc gate, the anchors a map entry names and the gaps baseline."""
import clean_env  # noqa: F401  # isort: skip
import contextlib
import importlib.util
import io
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
_SPEC = importlib.util.spec_from_file_location("docs_map", ROOT / "scripts" / "docs_map.py")
docs_map = importlib.util.module_from_spec(_SPEC)
_SPEC.loader.exec_module(docs_map)

ENTRIES = [{"paths": ["cli/*.py", "main.py"], "docs": ["docs/usage.md#use", "docs/other.md"]}]


def run_check(entries, changed, body):
    out = io.StringIO()
    with mock.patch.object(docs_map, "load_map", return_value=entries), \
            mock.patch.object(docs_map, "git_lines", return_value=changed), contextlib.redirect_stdout(out):
        status = docs_map.check("base", "head", body)
    return status, out.getvalue()


class DocsMapTests(unittest.TestCase):
    def test_pattern_matching(self):
        cases = [
            ("star stays in a folder", "cli/*.py", "cli/a.py", True),
            ("star does not cross a slash", "cli/*.py", "cli/sub/a.py", False),
            ("double star crosses", "cli/**", "cli/sub/a.py", True),
            ("dots are literal", "a.py", "aXpy", False),
            ("whole path", "a.py", "dir/a.py", False),
        ]
        for name, pattern, path, want in cases:
            with self.subTest(name):
                self.assertEqual(docs_map.matches(path, [pattern]), want)

    def test_anchors(self):
        text = "# Title\n\n## Agent tools\n```sh\n# not a heading\n```\n## The `run` tool, v2!\n####### seven\n"
        self.assertEqual(docs_map.anchors(text), {"title", "agent-tools", "the-run-tool-v2"})

    def test_map_lint(self):
        files = {"cli/a.py", "main.py", "docs/usage.md", "docs/other.md"}
        cases = [
            ("clean", ENTRIES, []),
            ("no paths", [{"paths": [], "docs": ["docs/usage.md"]}], ["needs paths and docs"]),
            ("dead path", [{"paths": ["gone/*.py"], "docs": ["docs/usage.md"]}], ["matches no tracked file"]),
            ("dead doc", [{"paths": ["main.py"], "docs": ["docs/gone.md"]}], ["docs/gone.md is no tracked file"]),
            ("dead anchor", [{"paths": ["main.py"], "docs": ["docs/usage.md#nope"]}], ["has no heading #nope"]),
        ]
        for name, entries, want in cases:
            with self.subTest(name):
                got = docs_map.lint_entries(entries, files, lambda f: {"use"})
                self.assertEqual(len(got), len(want), got)
                for line, part in zip(got, want):
                    self.assertIn(part, line)

    def test_surfaces_must_be_mapped(self):
        texts = {"main.py": "ArgumentParser(", "cli/a.py": "sub.add_parser(", "cli/b.py": "x = 1",
                 "cli/deep/c.py": "ArgumentParser(", "util.py": "ArgumentParser("}
        found = docs_map.surface_files(sorted(texts), texts.get)
        self.assertEqual(found, ["main.py", "util.py"])
        texts_tasks = {"tasks/a.py": "sub.add_parser(", "tasks/deep/c.py": "ArgumentParser("}
        self.assertEqual(docs_map.surface_files(sorted(texts_tasks), texts_tasks.get), ["tasks/a.py"])
        got = docs_map.lint_coverage(ENTRIES, ["main.py", "util.py"])
        self.assertEqual(len(got), 1)
        self.assertIn("util.py defines a command line and is in no entry's paths", got[0])

    def test_gate_names_the_doc(self):
        cases = [
            ("no mapped path", ["other.py"], "", 0, ""),
            ("path without doc", ["cli/a.py"], "", 1, "cli/a.py changed; its doc is docs/usage.md#use or docs/other.md"),
            ("an anchored doc touched", ["cli/a.py", "docs/usage.md"], "", 0, ""),
            ("the other doc touched", ["main.py", "docs/other.md"], "", 0, ""),
            ("waived", ["cli/a.py"], "Docs: none (internal rename)", 0, "waived (internal rename)"),
            ("waiver with no reason", ["cli/a.py"], "Docs: none ()", 1, "Docs: none (<why>)"),
            ("waiver inside a sentence", ["cli/a.py"], "say Docs: none (x) later", 1, "A change without its doc"),
        ]
        for name, changed, body, status, part in cases:
            with self.subTest(name):
                got, out = run_check(ENTRIES, changed, body)
                self.assertEqual(got, status, out)
                self.assertIn(part, out)

    def test_gaps(self):
        text = "Run `python -m agent_tools ctest` and `reserve`; docs_map.py is here, mydocs_size.py too, run `python scripts/x.sh`."
        names = {"agent_tools": ["ctest", "ctest-more", "run"], "tasks": ["reserve", "list"]}
        files = ["scripts/docs_map.py", "scripts/docs_size.py", "scripts/x.sh", "orchestrator.py", "tests/t.py"]
        got = docs_map.find_gaps(files, names, text)
        self.assertEqual(got, ["command agent_tools ctest-more", "command agent_tools run", "command tasks list",
                               "script scripts/docs_size.py", "module orchestrator.py"])

    def test_baseline_judgement(self):
        new, stale = docs_map.judge(["a", "b"], ["b", "c"])
        self.assertEqual((new, stale), (["a"], ["c"]))

    def test_readme_must_name_each_subsystem(self):
        files = ["tasks/dispatch_a.py", "main.py"]
        text = "The Dispatcher runs jobs."
        cases = [
            ("named, any case", [{"subsystem": "d", "paths": ["tasks/dispatch*.py"], "words": ["dispatcher"]}], []),
            ("one of the words", [{"subsystem": "d", "paths": ["tasks/*.py"], "words": ["nope", "dispatcher"]}], []),
            ("not named", [{"subsystem": "b", "paths": ["tasks/*.py"], "words": ["board"]}], ["names none of board"]),
            ("a why instead of words", [{"subsystem": "b", "paths": ["main.py"], "why": "internal"}], []),
            ("neither", [{"subsystem": "b", "paths": ["main.py"]}], ["needs paths and words"]),
            ("dead path", [{"subsystem": "b", "paths": ["gone/*.py"], "words": ["x"]}], ["matches no tracked file"]),
        ]
        for name, entries, want in cases:
            with self.subTest(name):
                got = docs_map.lint_readme_entries(entries, files, text)
                self.assertEqual(len(got), len(want), got)
                for line, part in zip(got, want):
                    self.assertIn(part, line)

    def test_a_new_package_or_family_needs_an_entry(self):
        small = [f"tasks/dispatch_{i}.py" for i in range(5)]
        big = [f"tasks/dispatch_{i}.py" for i in range(6)]
        pkg = ["newpkg/__init__.py", "newpkg/a.py", "nested/pkg/__init__.py"]
        covered = [{"paths": ["tasks/dispatch*.py"], "words": ["x"]}, {"paths": ["newpkg/**"], "words": ["x"]}]
        cases = [
            ("five files are not a family", small, [], []),
            ("six files are", big, [], ["tasks/dispatch_*.py"]),
            ("a mapped family", big, covered, []),
            ("a top-level package", pkg, [], ["newpkg"]),
            ("a mapped package", pkg, covered, []),
        ]
        for name, files, entries, want in cases:
            with self.subTest(name):
                got = docs_map.lint_unmapped(entries, files)
                self.assertEqual(len(got), len(want), got)
                for line, part in zip(got, want):
                    self.assertTrue(line.startswith(part), line)

    def test_the_committed_map_lints(self):
        with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
            self.assertEqual(docs_map.lint(), 0)


if __name__ == "__main__":
    unittest.main()
