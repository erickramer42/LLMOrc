"""Tests of agent_tools/where_clangd.py: clangd's references in place of the index's C and C++ hits, else the index's."""
import clean_env  # noqa: F401  # isort: skip
import json
import os
import shutil
import subprocess
import tempfile
import threading
import unittest
from collections import Counter
from pathlib import Path
from unittest import mock

from agent_tools import cli_parser, where, where_clangd

SHA = "a" * 40
DEF = where.Hit("src/calc.cpp", 3, "function", None, "int twice(int x) {")


def answer(callers=(), tests=(), definitions=(DEF,)):
    return where.Answer(SHA, "twice", "twice", None, list(definitions), list(callers), list(tests), Counter(), [])


def hit(path, line, scope="main", text="twice(1);"):
    return where.Hit(path, line, "call", scope, text)


class Merge(unittest.TestCase):
    def test_clangds_references_replace_the_index_lines_in_the_files_it_parsed(self):
        kept = hit("src/use.cpp", 7)
        field = hit("src/use.cpp", 9, text="s.twice = 1;")
        elsewhere = hit("app/qt.cpp", 4)
        old_test = hit("tests/test_calc.cpp", 5, scope="TEST")
        got = where_clangd.merge(answer([kept, field, elsewhere], [old_test]),
                                 {("src/use.cpp", 7), ("src/calc.cpp", 3), ("src/calc.cpp", 8), ("tests/test_calc.cpp", 6),
                                  ("app/qt.cpp", 4)},
                                 {"src/use.cpp", "src/calc.cpp", "tests/test_calc.cpp"},
                                 lambda p: "\n" * 7 + "    return twice(x);\n" if p == "src/calc.cpp" else "a\n" * 5 + "  twice(2);\n")
        self.assertEqual(got.callers, [elsewhere, where.Hit("src/calc.cpp", 8, "use", None, "return twice(x);"), kept],
                         "an unopened file keeps the index's hit, once though clangd also gave its line; a line both "
                         "found keeps the index's scope; the definition's own line is no reference")
        self.assertEqual(got.tests, [where.Hit("tests/test_calc.cpp", 6, "use", None, "twice(2);")])
        self.assertEqual(got.left_out, Counter({where_clangd.UNCONFIRMED: 2, where_clangd.ADDED: 2}))

    def test_the_database_is_the_one_named_else_the_checkouts_else_the_newest_build_folders(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            self.assertIsNone(where_clangd.database(tmp))
            for folder in ("build-a", "build-b"):
                (root / folder).mkdir()
                (root / folder / where_clangd.DATABASE).write_text("[]", encoding="utf-8")
            os.utime(root / "build-a" / where_clangd.DATABASE, (1, 1))
            self.assertEqual(where_clangd.database(tmp), root / "build-b" / where_clangd.DATABASE)
            self.assertEqual(where_clangd.database(tmp, "build-a"), root / "build-a" / where_clangd.DATABASE)
            self.assertIsNone(where_clangd.database(tmp, "nowhere"))
            (root / where_clangd.DATABASE).write_text("[]", encoding="utf-8")
            self.assertEqual(where_clangd.database(tmp), root / where_clangd.DATABASE)

    def test_the_column_is_the_name_after_its_qualifier_else_its_first_whole_word(self):
        for text, name, qualifier, want in (("void Calc::twice(int twice_of)", "twice", "Calc", 11),
                                            ("int twice(int)", "twice", None, 4),
                                            ("int twice_of(int)", "twice", None, None),
                                            ("Calc Calc::Calc()", "Calc", "Calc", 11),
                                            ("int twice(Calc::x)", "twice", "Other", 4)):
            with self.subTest(text):
                self.assertEqual(where_clangd.column(text, name, qualifier), want)


class FakeClangd:
    """A language server over in-memory pipes: it answers initialize, publishes each opened file's diagnostics (a
    missing include for a file named in `broken`) and gives `refs` for every references request."""

    def __init__(self, root, refs, broken=()):
        self.root, self.refs, self.broken = root, refs, set(broken)
        read, write = os.pipe()
        self.stdout, self._out = os.fdopen(read, "rb"), os.fdopen(write, "wb")
        self.stdin = self
        self.buf = b""
        self.asked = []
        self.lock = threading.Lock()

    def __call__(self, argv, **kwargs):
        self.argv = argv
        return self

    def _send(self, message):
        body = json.dumps(message).encode()
        self._out.write(b"Content-Length: %d\r\n\r\n" % len(body) + body)
        self._out.flush()

    def write(self, data):
        with self.lock:
            self.buf += data
            while b"\r\n\r\n" in self.buf:
                head, rest = self.buf.split(b"\r\n\r\n", 1)
                size = int(head.split(b":")[1])
                if len(rest) < size:
                    return
                self.buf = rest[size:]
                self._answer(json.loads(rest[:size]))

    def _answer(self, message):
        method = message.get("method")
        if method == "textDocument/didOpen":
            address = message["params"]["textDocument"]["uri"]
            bad = any(address.endswith(b) for b in self.broken)
            diagnostics = [{"code": "pp_file_not_found", "message": "'x.h' file not found"}] if bad else []
            self._send({"method": "textDocument/publishDiagnostics", "params": {"uri": address, "diagnostics": diagnostics}})
        elif method == "textDocument/references":
            self.asked.append(message["params"]["position"])
            self._send({"id": message["id"], "result": [
                {"uri": (self.root / p).resolve().as_uri(), "range": {"start": {"line": n - 1, "character": 0}}}
                for p, n in self.refs]})
        elif method == "exit":
            self._out.close()
        elif "id" in message:
            self._send({"id": message["id"], "result": {}})

    def flush(self):
        pass

    def close(self):
        pass

    def wait(self, timeout=None):
        return 0

    def kill(self):
        pass


class Refine(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        for path, text in (("src/calc.cpp", "#include <x.h>\n\nint twice(int x) {\n  return 2 * x;\n}\n"),
                           ("src/use.cpp", "int main() {\n\n\n\n\n\n  twice(1);\n\n  s.twice = 1;\n}\n"),
                           ("src/other.cpp", "int f() {\n  twice(3);\n}\n"),
                           (where_clangd.DATABASE, "[]")):
            (self.root / path).parent.mkdir(parents=True, exist_ok=True)
            (self.root / path).write_text(text, encoding="utf-8")

    def tearDown(self):
        self.tmp.cleanup()

    def refine(self, a, **kwargs):
        kwargs.setdefault("head", lambda repo: SHA)
        return where_clangd.refine(self.tmp.name, a, exe=kwargs.pop("exe", "clangd"), **kwargs)

    def test_the_references_of_the_files_clangd_parsed_replace_the_index_lines_and_a_broken_file_keeps_its_own(self):
        lsp = FakeClangd(self.root, [("src/use.cpp", 7), ("src/other.cpp", 2)], broken=["src/other.cpp"])
        index = answer([hit("src/use.cpp", 7), hit("src/use.cpp", 9, text="s.twice = 1;"), hit("src/other.cpp", 2),
                        hit("src/other.cpp", 3, text="twice")])
        got, notes = self.refine(index, popen=lsp)
        self.assertEqual(got.callers, [hit("src/other.cpp", 2), hit("src/other.cpp", 3, text="twice"), hit("src/use.cpp", 7)])
        self.assertEqual(got.left_out, Counter({where_clangd.UNCONFIRMED: 1}))
        self.assertEqual(lsp.asked, [{"line": 2, "character": 4}])
        self.assertIn(f"--compile-commands-dir={self.root}", lsp.argv)
        self.assertEqual(notes[1], "clangd: 1 files miss an include, so their lines are the index's: src/other.cpp")

    def test_the_index_answer_stands_with_a_note_whenever_clangd_is_not_read(self):
        class Gone:
            def __call__(self, argv, **kwargs):
                raise OSError("no such file")

        index = answer([hit("src/use.cpp", 7)])
        py = answer(definitions=[where.Hit("a.py", 1, "function", None, "def twice():")])
        self.assertEqual(self.refine(index, given=None), (index, []), "without --clangd, no note")
        for name, a, kwargs, want in (
                ("no C or C++ definition", py, {}, "clangd: no C or C++ definition to start from"),
                ("no database", index, {"given": "build-none"}, "clangd: no compile_commands.json at build-none"),
                ("not installed", index, {"exe": ""}, "clangd: not installed (or set CLANGD)"),
                ("another commit", index, {"head": lambda repo: "b" * 40}, f"clangd: reads the working tree, and {SHA[:12]} is not its HEAD"),
                ("a definition's file missing", answer(definitions=[where.Hit("src/gone.cpp", 1, "function", None, "")]), {},
                 "clangd: a definition's file is not in the working tree"),
                ("clangd does not start", index, {"popen": Gone()}, "clangd: clangd could not start: no such file")):
            with self.subTest(name), mock.patch.dict(os.environ, {"CLANGD": ""}), \
                    mock.patch.object(where_clangd.shutil, "which", return_value=None):
                got, notes = self.refine(a, **kwargs)
                self.assertIs(got, a)
                self.assertTrue(notes[0].startswith(want), notes)
                self.assertTrue(notes[0].endswith("the index's answer"), notes)

    def test_no_answer_in_time_is_the_index_answer(self):
        class Silent(FakeClangd):
            def _answer(self, message):
                if message.get("method") == "exit":
                    self._out.close()

        index = answer([hit("src/use.cpp", 7)])
        got, notes = self.refine(index, popen=Silent(self.root, []), timeout=0.3)
        self.assertIs(got, index)
        self.assertEqual(notes, ["clangd: clangd did not answer in time: the index's answer"])


class Parser(unittest.TestCase):
    def test_clangd_is_off_bare_for_the_checkouts_database_or_names_one(self):
        parser, _ = cli_parser.build_parser()
        for argv, want in ((["where", "twice"], None), (["where", "twice", "--clangd"], ""),
                           (["where", "twice", "--clangd=build"], "build")):
            with self.subTest(argv):
                self.assertEqual(parser.parse_args(argv).clangd, want)


@unittest.skipUnless(shutil.which("clangd"), "clangd is not installed")
class RealClangd(unittest.TestCase):
    def test_a_field_of_the_same_name_is_dropped_and_a_call_kept(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "src").mkdir()
            (root / "src" / "calc.h").write_text("int twice(int x);\nstruct S { int twice; };\n", encoding="utf-8")
            (root / "src" / "calc.cpp").write_text('#include "calc.h"\nint twice(int x) { return 2 * x; }\n', encoding="utf-8")
            (root / "src" / "use.cpp").write_text('#include "calc.h"\nint main() {\n  S s;\n  s.twice = twice(1);\n'
                                                  '  return s.twice;\n}\n', encoding="utf-8")
            entries = [{"directory": root.as_posix(), "file": f"src/{f}", "arguments": ["clang++", "-std=c++17", "-c", f"src/{f}"]}
                       for f in ("calc.cpp", "use.cpp")]
            (root / where_clangd.DATABASE).write_text(json.dumps(entries), encoding="utf-8")
            git = ["git", "-C", tmp, "-c", "user.email=t@example.invalid", "-c", "user.name=t"]
            subprocess.run(git + ["init", "-q"], check=True)
            subprocess.run(git + ["add", "-A"], check=True)
            subprocess.run(git + ["commit", "-qm", "c"], check=True)
            index = where.find(tmp, "twice", "HEAD")
            self.assertIn(("src/use.cpp", 5), {(h.path, h.line) for h in index.callers})
            got, notes = where_clangd.refine(tmp, index)
        self.assertEqual({(h.path, h.line) for h in got.callers if h.path == "src/use.cpp"}, {("src/use.cpp", 4)}, notes)
        self.assertGreaterEqual(got.left_out[where_clangd.UNCONFIRMED], 1)


if __name__ == "__main__":
    unittest.main()
