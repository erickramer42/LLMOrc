"""agent_tools moves on temp git repositories: a split that only moves lines, and ones that do not."""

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

BRIDGE = ("#include <QString>\n\nnamespace havne {\n\nint relay(int x)\n{\n    return x + 1;\n}\n\n"
          "int hold(int y)\n{\n    return y - 1;\n}\n\n}\n")
KEPT = "#include <QString>\n\nnamespace havne {\n\nint relay(int x)\n{\n    return x + 1;\n}\n}\n"
SPLIT = ("#pragma once\n#include <QString>\n\nnamespace havne {\nint hold(int y)\n{\n"
         "    return y - 1;\n}\n}\n")


def git(root: Path, *args: str, data: bytes = None) -> str:
    return subprocess.run(["git", "-C", str(root), "-c", "user.name=t", "-c",
                           "user.email=t@example.invalid", "-c", "core.autocrlf=false", *args],
                          input=data, capture_output=True, check=True).stdout.decode().strip()


def commit(root: Path, files: dict, gone=()) -> str:
    """A commit that writes the files (bytes or text) and deletes the gone paths; its id."""
    for path, body in files.items():
        (root / path).parent.mkdir(parents=True, exist_ok=True)
        (root / path).write_bytes(body if isinstance(body, bytes) else body.encode())
    for path in gone:
        (root / path).unlink()
    git(root, "add", "-A")
    git(root, "commit", "-qm", "c")
    return git(root, "rev-parse", "HEAD")


def call(*argv: str) -> tuple:
    out, err = io.StringIO(), io.StringIO()
    with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
        status = cli.main(list(argv))
    return status, out.getvalue(), err.getvalue()


class MovesTest(unittest.TestCase):
    def setUp(self):
        self.root = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.root, ignore_errors=True)
        git(self.root, "init", "-q")
        self.base = commit(self.root, {"app/bridge.cpp": BRIDGE, "logo.png": b"\x89PNG\0\x01"})

    def moves(self, head: str, *flags: str) -> tuple:
        return call("moves", f"{self.base}..{head}", "--repo", str(self.root), *flags)

    def test_a_split_that_only_moves_lists_its_new_lines_by_file(self):
        head = commit(self.root, {"app/bridge.cpp": KEPT, "app/hold.cpp": SPLIT})
        status, out, _ = self.moves(head)
        self.assertEqual(status, 0, out)
        self.assertEqual(out.splitlines(), [
            f"moves {self.base[:12]}..{head[:12]}: 2 files, 4 removed lines all reappear, "
            "4 added lines new",
            "app/hold.cpp (4 new)", "  1: #pragma once", "  2: #include <QString>",
            "  4: namespace havne {", "  9: }"])

    def test_a_removed_line_not_added_back_is_named_at_its_base_line(self):
        head = commit(self.root, {"app/bridge.cpp": KEPT,
                                  "app/hold.cpp": SPLIT.replace("y - 1", "y - 2")})
        status, out, _ = self.moves(head)
        self.assertEqual(status, 1)
        self.assertIn("1 of 4 removed lines do not reappear", out.splitlines()[0])
        self.assertEqual(out.splitlines()[1:3], ["removed, not added back:",
                                                 "  app/bridge.cpp:12:     return y - 1;"])

    def test_whitespace_counts_unless_ignored(self):
        cases = [("        return y - 1;", (), 1), ("\treturn  y - 1;  \r", (), 1),
                 ("        return y - 1;", ("--ignore-whitespace",), 0),
                 ("\treturn  y - 1;  \r", ("--ignore-whitespace",), 0),
                 ("    return y -1;", ("--ignore-whitespace",), 1)]
        for text, flags, want in cases:
            with self.subTest(text=text, flags=flags):
                git(self.root, "reset", "-q", "--hard", self.base)
                head = commit(self.root, {"app/bridge.cpp": KEPT, "app/hold.cpp": SPLIT.replace(
                    "    return y - 1;", text)})
                self.assertEqual(self.moves(head, *flags)[0], want)

    def test_blank_only_lines_are_not_counted(self):
        head = commit(self.root, {"app/bridge.cpp": BRIDGE.replace("\n\n", "\n").replace(
            "{\n", "{\n  \n")})
        status, out, _ = self.moves(head)
        self.assertEqual(status, 0, out)
        self.assertIn("0 removed lines all reappear, 0 added lines new", out)

    def test_a_duplicate_is_matched_in_its_own_file_first(self):
        self.base = commit(self.root, {"app/bridge.cpp": "a\n}\nb\nc\nd\n"})
        head = commit(self.root, {"app/a.cpp": "int a() {\n}\n", "app/bridge.cpp": "a\nb\nc\nd\n}\n"})
        status, out, _ = self.moves(head, "--json")
        self.assertEqual(status, 0, out)
        self.assertEqual([(n["file"], n["text"]) for n in json.loads(out)["new_lines"]],
                         [("app/a.cpp", "int a() {"), ("app/a.cpp", "}")])

    def test_a_binary_blob_must_be_added_back(self):
        cases = [({"assets/logo.png": b"\x89PNG\0\x01"}, 0), ({"assets/logo.png": b"\x89PNG\0\x02"}, 1)]
        for files, want in cases:
            with self.subTest(want=want):
                git(self.root, "reset", "-q", "--hard", self.base)
                head = commit(self.root, files, gone=["logo.png"])
                status, out, _ = self.moves(head)
                self.assertEqual(status, want, out)
                if want:
                    self.assertIn("  logo.png: binary blob ", out)

    def test_max_new_and_the_json_counts_first(self):
        head = commit(self.root, {"app/bridge.cpp": KEPT, "app/hold.cpp": SPLIT})
        self.assertEqual(self.moves(head, "--max-new", "4")[0], 0)
        status, out, _ = self.moves(head, "--max-new", "3", "--json")
        answer = json.loads(out)
        self.assertEqual(status, 1)
        self.assertEqual(list(answer)[:4], ["removed", "reappeared", "missing", "new"])
        self.assertEqual([answer[k] for k in list(answer)[:4]], [4, 4, 0, 4])
        self.assertIn("more than --max-new 3", answer["digest"][0])
        self.assertEqual(answer["version"], cli.VERSION)

    def test_a_mode_change_and_a_type_change_are_read(self):
        link = git(self.root, "hash-object", "-w", "--stdin", data=b"app/bridge.cpp")
        git(self.root, "update-index", "--chmod=+x", "app/bridge.cpp")
        git(self.root, "update-index", "--cacheinfo", f"120000,{link},logo.png")
        git(self.root, "commit", "-qm", "c")
        status, out, _ = self.moves(git(self.root, "rev-parse", "HEAD"))
        self.assertEqual(status, 1, out)
        self.assertIn("mode app/bridge.cpp: 100644 -> 100755", out)
        self.assertIn("  logo.png: binary blob ", out)
        self.assertIn("logo.png (1 new)", out)

    def test_an_unreadable_range_exits_2(self):
        for argv in (("moves", "nope..HEAD", "--repo", str(self.root)),
                     ("moves", "HEAD", "--repo", str(self.root)),
                     ("moves", "HEAD..HEAD", "--repo", str(self.root), "--max-new", "-1")):
            with self.subTest(argv=argv):
                status, out, err = call(*argv)
                self.assertEqual((status, out), (2, ""))
                self.assertTrue(err)


if __name__ == "__main__":
    unittest.main()
