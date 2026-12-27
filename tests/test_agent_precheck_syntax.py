"""precheck's clang-syntax check, with a fake clang: a pass, a failure, and a missing clang or compile database."""

import clean_env  # noqa: F401  # isort: skip
import json
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from agent_tools import precheck, precheck_syntax  # noqa: E402

BUILD = "build"


class FakeClang:
    """A runner whose clang answers from a table keyed by the source file's name."""

    def __init__(self, answers=None):
        self.answers, self.calls = answers or {}, []

    def __call__(self, argv, cwd, env):
        self.calls.append((argv, cwd))
        return self.answers.get(Path(argv[-1]).name, (0, ""))


class Tree:
    def __init__(self, database=True):
        self.dir = tempfile.TemporaryDirectory()
        self.path = Path(self.dir.name)
        (self.path / "src").mkdir()
        for name in ("a.cpp", "b.c", "new.cpp"):
            (self.path / "src" / name).write_text("int x;\n", encoding="utf-8")
        (self.path / BUILD).mkdir()
        root = self.path.resolve().as_posix()
        entries = [{"directory": f"{root}/{BUILD}", "file": f"{root}/src/{n}",
                    "command": f"clang++ -std=c++17 -DX=1 -I{root}/src -MD -MF a.d -o a.o -c {root}/src/{n}"}
                   for n in ("a.cpp", "b.c")]
        if database:
            (self.path / BUILD / "compile_commands.json").write_text(json.dumps(entries), encoding="utf-8")

    def check(self, run, files=("src/a.cpp",), env=None):
        env = {"CLANG": "clang", "PATH": ""} if env is None else env
        return precheck_syntax.check(str(self.path), list(files), precheck._databases(str(self.path), ""), run, env,
                                     precheck.Result)

    def close(self):
        self.dir.cleanup()


class Syntax(unittest.TestCase):
    def tree(self, **kw):
        tree = Tree(**kw)
        self.addCleanup(tree.close)
        return tree

    def test_a_clean_file_passes_with_the_entry_flags_and_without_its_output_options(self):
        fake = FakeClang()
        result = self.tree().check(fake)
        self.assertEqual(result.status, "pass")
        argv, cwd = fake.calls[0]
        self.assertEqual(argv[:2], ["clang", "-fsyntax-only"])
        self.assertIn("-std=c++17", argv)
        self.assertIn("-DX=1", argv)
        for dropped in ("-c", "-o", "-MD", "-MF", "a.o", "a.d"):
            self.assertNotIn(dropped, argv)
        self.assertTrue(cwd.endswith(BUILD))

    def test_a_syntax_error_fails_and_names_the_line(self):
        fake = FakeClang({"a.cpp": (1, "src/a.cpp:3:5: error: expected ';' after declaration\n1 error generated.\n")})
        result = self.tree().check(fake, ["src/a.cpp", "src/b.c"])
        self.assertEqual(result.status, "fail")
        self.assertIn("src/a.cpp:3:5: error: expected ';'", result.detail[0])
        self.assertEqual(len(fake.calls), 2)

    def test_a_crash_without_an_error_line_still_fails(self):
        result = self.tree().check(FakeClang({"a.cpp": (139, "segfault")}))
        self.assertEqual(result.status, "fail")
        self.assertIn("clang exited 139", result.detail[0])

    def test_no_clang_is_skipped_with_a_line(self):
        result = self.tree().check(FakeClang(), env={"PATH": ""})
        self.assertEqual((result.status, result.detail[0]), ("skipped", "clang is not installed (set CLANG or put it on PATH)"))

    def test_no_compile_database_is_skipped_with_a_line(self):
        result = self.tree(database=False).check(FakeClang())
        self.assertEqual(result.status, "skipped")
        self.assertIn("no usable compile_commands.json", result.detail[0])

    def test_a_file_outside_the_database_is_noted_and_headers_and_docs_are_not_run(self):
        fake = FakeClang()
        result = self.tree().check(fake, ["src/new.cpp", "src/a.cpp", "README.md", "src/a.h"])
        self.assertEqual(result.status, "pass")
        self.assertEqual(len(fake.calls), 1)
        self.assertIn("src/new.cpp: not in the compile database", result.detail[0])

    def test_a_cl_exe_entry_is_read_with_clang_cl_and_keeps_its_slash_flags(self):
        tree = self.tree()
        root = tree.path.resolve().as_posix()
        (tree.path / "src" / "c.cpp").write_text("int x;\n", encoding="utf-8")
        entry = {"directory": f"{root}/{BUILD}", "file": f"{root}/src/c.cpp",
                 "command": f'"C:/VS/bin/cl.exe" /nologo /c /DX=1 /I{root}/src /Fo:c.obj /Zi {root}/src/c.cpp'}
        (tree.path / BUILD / "compile_commands.json").write_text(json.dumps([entry]), encoding="utf-8")
        fake = FakeClang()
        result = tree.check(fake, ["src/c.cpp"], env={"CLANG": "clang", "CLANG_CL": "clang-cl", "PATH": ""})
        self.assertEqual(result.status, "pass")
        argv = fake.calls[0][0]
        self.assertEqual(argv[:2], ["clang-cl", "/Zs"])
        self.assertIn("/DX=1", argv)
        self.assertIn(f"/I{root}/src", argv)
        for dropped in ("/c", "/nologo", "/Zi", "/Fo:c.obj"):
            self.assertNotIn(dropped, argv)

    def test_a_driver_error_about_the_command_line_is_a_skip_with_the_line(self):
        fake = FakeClang({"a.cpp": (1, "clang: error: unknown argument: '-fno-gnu-thing'\n")})
        result = self.tree().check(fake)
        self.assertEqual(result.status, "skipped")
        self.assertIn("clang: error: unknown argument", result.detail[0])

    def test_a_located_error_still_fails_beside_a_skipped_file(self):
        fake = FakeClang({"a.cpp": (1, "clang: error: unsupported option '-mfoo'\n"),
                          "b.c": (1, "src/b.c:2:1: error: unknown type name 'x'\n")})
        result = self.tree().check(fake, ["src/a.cpp", "src/b.c"])
        self.assertEqual(result.status, "fail")
        self.assertIn("src/b.c:2:1: error:", result.detail[0])

    def test_the_source_is_dropped_by_its_full_path_not_its_name(self):
        root = "/r"
        entry = {"directory": f"{root}/build", "file": f"{root}/src/a.cpp",
                 "command": f"clang++ -I{root}/other/a.cpp {root}/other/a.cpp {root}/src/a.cpp"}
        self.assertEqual(precheck_syntax.flags(entry), [f"-I{root}/other/a.cpp", f"{root}/other/a.cpp"])

    def test_no_changed_source_gives_no_result(self):
        self.assertIsNone(self.tree().check(FakeClang(), ["README.md"]))


if __name__ == "__main__":
    unittest.main()
