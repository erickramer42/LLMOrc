"""Tests of a read's index context and its split by connection (the Fortieth Measurement's F1 and F4), on and off by the project's index_reads switch."""

import clean_env  # noqa: F401  # isort: skip
import json
import sys
import unittest
from pathlib import Path
from unittest import mock

TESTS = Path(__file__).resolve().parent
for p in (TESTS.parent, TESTS):
    if str(p) not in sys.path:
        sys.path.insert(0, str(p))

from llmorch import index_symbols  # noqa: E402
from llmorch.data_fence import fence  # noqa: E402
from tasks import board_context, kinds, worker_pool  # noqa: E402
from tasks.board import TaskError  # noqa: E402
from tasks.board_context import Hunk  # noqa: E402
from tasks.projects import ProjectError  # noqa: E402
from test_tasks import BoardTestCase, _git  # noqa: E402

LD = kinds.LARGE_DIFF_READ
UTIL_H = "int clamp_ticks(int n);\n"
UTIL_CPP = '#include "util.h"\nint clamp_ticks(int n) { return n < 10 ? n : 10; }\n'
USER_CPP = '#include "util.h"\nint shown() { return clamp_ticks(3); }\n'
FAR_CPP = "int far_away() { return 4; }\n"
A_CPP = ('#include "util.h"\nint count = 0;\n'
         "void tick() { count = clamp_ticks(count + 1); }\n")
B_CPP = "int b_step() {\n  return 2;\n}\n"
C_CPP = "int c_limit = b_step();\n"
D_CPP = "int d_one = 1;\nint d_two = 2;\nint d_three = 3;\n"
TWO_HUNKS = """diff --git a/core/x.cpp b/core/x.cpp
index 1111111..2222222 100644
--- a/core/x.cpp
+++ b/core/x.cpp
@@ -1,3 +1,3 @@
-int a = 1;
+int a = 2;
 int b = 1;
 int c = 1;
@@ -20,2 +20,2 @@ int c = 1;
 int y = 1;
-int z = 1;
+int z = 2;
diff --git a/core/gone.cpp b/core/gone.cpp
deleted file mode 100644
index 3333333..0000000
--- a/core/gone.cpp
+++ /dev/null
@@ -1 +0,0 @@
-int gone = old_call();
"""


def hunk(name, lines, calls=(), defines=()):
    return Hunk(f"core/{name}.cpp", name, lines, frozenset(calls), frozenset(defines))


class DiffTests(unittest.TestCase):

    def test_a_diff_reads_as_files_and_hunks_and_keeps_the_named_hunks_alone(self):
        files = board_context.file_diffs(TWO_HUNKS)
        self.assertEqual([(f.path, f.deleted, [k for k, _ in f.hunks]) for f in files],
                         [("core/x.cpp", False, ["-1,3 +1,3", "-20,2 +20,2"]),
                          ("core/gone.cpp", True, ["-1,1 +0,0"])])
        kept = board_context.keep_hunks(TWO_HUNKS, {"core/x.cpp": ["-20,2 +20,2"]})
        self.assertNotIn("+int a = 2;", kept)
        self.assertIn("+int z = 2;", kept)
        self.assertIn("-int gone = old_call();", kept)
        for keep, why in (({"core/x.cpp": ["-5,1 +5,1"]}, "does not have"),
                          ({"core/y.cpp": ["-1,3 +1,3"]}, "files the diff does not have")):
            with self.subTest(why), self.assertRaisesRegex(ProjectError, why):
                board_context.keep_hunks(TWO_HUNKS, keep)

    def test_a_hunk_defines_the_function_it_changes_and_calls_what_its_lines_call(self):
        head = "int a = 2;\nint step() {\n  return grow(1);\n}\n"
        diff = ("--- a/core/s.cpp\n+++ b/core/s.cpp\n@@ -1,4 +1,4 @@\n int a = 2;\n"
                " int step() {\n-  return 1;\n+  return grow(1);\n }\n")
        found = board_context.hunks(diff, lambda path: head)
        self.assertEqual([(h.lines, set(h.calls), set(h.defines)) for h in found],
                         [(2, {"grow"}, {"step"})])

    def test_hunks_that_call_each_other_share_a_part_of_at_most_the_line_limit(self):
        cases = {
            "connected pair kept whole": (
                [hunk("a", 2), hunk("b", 3, defines={"b_step"}), hunk("c", 1, calls={"b_step"}),
                 hunk("d", 3)], 4, [["a"], ["b", "c"], ["d"]]),
            "unconnected ones fill the first part with room": (
                [hunk("a", 2), hunk("b", 3), hunk("c", 1), hunk("d", 3)], 4,
                [["a", "c"], ["b"], ["d"]]),
            "a group over the limit is cut in diff order": (
                [hunk("a", 3, calls={"f"}), hunk("b", 3, defines={"f"}),
                 hunk("c", 3, calls={"f"})], 6, [["a", "b"], ["c"]]),
            "a hunk over the limit is a part alone": (
                [hunk("a", 9), hunk("b", 1)], 4, [["a"], ["b"]]),
        }
        for name, (found, limit, want) in cases.items():
            with self.subTest(name):
                got = board_context.connected_parts(found, limit)
                self.assertEqual([[h.key for h in part] for part in got], want)

    def test_function_spans_cover_each_function_with_its_header(self):
        c = "#include <x>\nint\nstep(int n)\n{\n  return n;\n}\nstruct S { void go() { } };\n"
        py = "import x\n\n@wrap\ndef step(n):\n    return n\n"
        self.assertEqual(index_symbols.function_spans(c, "core/s.cpp"),
                         [("step", 2, 6), ("go", 7, 7)])
        self.assertEqual(index_symbols.function_spans(py, "tool/s.py"), [("step", 3, 5)])
        self.assertEqual(index_symbols.function_spans("def (:\n", "tool/s.py"), [])


class IndexReadTests(BoardTestCase):

    def setUp(self):
        super().setUp()
        work = self.work
        for name, text in (("util.h", UTIL_H), ("util.cpp", UTIL_CPP), ("user.cpp", USER_CPP),
                           ("far.cpp", FAR_CPP)):
            (work / "core" / name).write_text(text, encoding="utf-8")
        _git(work, "add", "core")
        _git(work, "commit", "-q", "-m", "pre")
        self.base = _git(work, "rev-parse", "HEAD")
        for name, text in (("a.cpp", A_CPP), ("b.cpp", B_CPP), ("c.cpp", C_CPP),
                           ("d.cpp", D_CPP)):
            (work / "core" / name).write_text(text, encoding="utf-8")
        _git(work, "add", "core")
        _git(work, "commit", "-q", "-m", "grow")
        self.head = _git(work, "rev-parse", "HEAD")
        board_context._INDEXES.clear()

    def configure(self, **fields):
        data = json.loads(self.projects.read_text(encoding="utf-8"))
        data["projects"]["demo"].update(fields)
        self.projects.write_text(json.dumps(data), encoding="utf-8")

    def post_read(self, **payload):
        return self.board.submit(LD, "demo", self.head, {"base": self.base, **payload},
                                 caller="pr-5")["task_id"]

    def test_with_the_switch_on_a_read_gets_definitions_and_callers_and_off_it_does_not(self):
        off = self.record(self.post_read())
        self.assertNotIn("context", off)
        self.assertEqual(off["files"], ["core/a.cpp", "core/b.cpp", "core/c.cpp", "core/d.cpp",
                                        "README.md", "rules/core.md"])
        self.configure(index_reads=True)
        read = self.post_read()
        task = self.record(read)
        self.assertEqual(task["files"][6:], ["core/util.cpp", "core/util.h", "core/user.cpp"])
        bundle = self.board.claim(read, "pool-1")
        self.assertEqual(bundle["index_context"]["clamp_ticks"],
                         {"defined": ["core/util.cpp:2", "core/util.h:1"],
                          "called_from": ["core/user.cpp:2"]})
        self.assertIn("core/user.cpp", [f["path"] for f in bundle["files"]])
        with mock.patch.object(board_context, "MAX_CONTEXT_FILES", 2):
            board_context._INDEXES.clear()
            self.assertEqual(self.record(self.post_read())["context"]["files"],
                             ["core/util.cpp", "core/util.h"])

    def test_with_the_switch_on_a_split_read_parts_by_connection_with_its_own_context(self):
        self.configure(index_reads=True, split={"workers": ["stdio"], "files": 2})
        read = self.post_read()
        with mock.patch.object(board_context, "PART_LINES", 4):
            first = self.board.claim(read, "stdio")
        parts = [self.record(p) for p in self.record(read)["split"]["parts"]]
        self.assertEqual(self.record(read)["split"]["by"], "connection")
        self.assertEqual([p["payload"]["whole"] for p in parts],
                         [["core/a.cpp"], ["core/b.cpp", "core/c.cpp"], ["core/d.cpp"]])
        self.assertEqual([p["payload"]["elsewhere"] for p in parts],
                         [["core/b.cpp", "core/c.cpp", "core/d.cpp"], ["core/a.cpp", "core/d.cpp"],
                          ["core/a.cpp", "core/b.cpp", "core/c.cpp"]])
        self.assertEqual(first["index_context"]["clamp_ticks"]["called_from"],
                         ["core/user.cpp:2"])
        self.assertNotIn("clamp_ticks", parts[1]["context"]["names"])

    def test_a_part_with_hunks_reads_only_those_hunks_of_the_file(self):
        for k, end in enumerate((1, 9)):
            (self.work / "core" / "d.cpp").write_text(
                f"int d_one = {end};\n" + "".join(f"int pad_{i} = 0;\n" for i in range(9))
                + f"int d_three = {end};\n", encoding="utf-8")
            _git(self.work, "commit", "-q", "-am", f"pad {k}")
            self.base, self.head = self.head, _git(self.work, "rev-parse", "HEAD")
        keys = [k for k, _ in board_context.file_diffs(
            _git(self.work, "diff", self.base, self.head))[0].hunks]
        self.assertEqual(len(keys), 2)
        read = self.post_read(whole=["core/d.cpp"], hunks={"core/d.cpp": keys[1:]})
        diff = (self.board.dir / self.record(read)["diff"]["path"]).read_text(encoding="utf-8")
        self.assertIn("+int d_three = 9;", diff)
        self.assertNotIn("d_one", diff)
        self.assertEqual(self.record(read)["diff"]["changed_lines"], 2)
        for payload, why in (({"whole": ["core/d.cpp"], "hunks": {"core/a.cpp": keys}},
                              "hunks maps whole files"),
                             ({"whole": ["core/d.cpp"], "hunks": {"core/d.cpp": ["-9,1 +9,1"]}},
                              "does not have")):
            with self.subTest(why), self.assertRaisesRegex(TaskError, why):
                self.post_read(**payload)

    def test_the_pool_prompt_marks_context_files_and_lists_names_capped_and_off_it_adds_nothing(
            self):
        off = self.board.claim(self.post_read(), "pool-1")
        self.assertTrue(all("context" not in f for f in off["files"]))
        path = self.work / "core" / "a.cpp"
        plain = {"task_id": "t", "commit": "c", "instructions": "I", "question": "Q",
                 "files": [{"path": "core/a.cpp", "read_from": str(path)}]}
        self.assertEqual(
            worker_pool.prompt(plain, "D"),
            "\n".join(["I", worker_pool.NO_TOOLS, "Task t, commit c.", "Question: Q", "",
                       "=== DIFF ===", fence("D"), "=== FILE core/a.cpp ===",
                       fence(path.read_text(encoding="utf-8"))]) + "\n")
        self.configure(index_reads=True)
        bundle = self.board.claim(self.post_read(), "pool-2")
        self.assertEqual([f["path"] for f in bundle["files"] if f.get("context")],
                         ["core/util.cpp", "core/util.h", "core/user.cpp"])
        text = worker_pool.prompt(bundle, "D")
        self.assertIn("=== INDEX CONTEXT (not part of the change) ===\ntick: defined at "
                      "core/a.cpp:3; called from none\nclamp_ticks: defined at core/util.cpp:2, "
                      "core/util.h:1; called from core/user.cpp:2\nb_step: defined at "
                      "core/b.cpp:1; called from none\n=== FILE core/a.cpp ===", text)
        self.assertIn("=== FILE core/util.h (context: defines or calls a changed name, not "
                      "changed here) ===", text)
        self.assertIn("=== FILE core/a.cpp ===", text)
        names = {f"n{i}": {"defined": [f"f{i}.c:1"], "called_from": []} for i in range(3)}
        with mock.patch.object(worker_pool, "MAX_CONTEXT_NAMES", 2):
            lines = worker_pool._index_lines(names)
        self.assertEqual(lines[1:], ["n0: defined at f0.c:1; called from none",
                                     "n1: defined at f1.c:1; called from none",
                                     "... 1 more names"])

    def test_the_switch_takes_true_or_false(self):
        self.configure(index_reads="yes")
        with self.assertRaisesRegex(TaskError, "index_reads takes true or false"):
            self.post_read()


if __name__ == "__main__":
    unittest.main()
