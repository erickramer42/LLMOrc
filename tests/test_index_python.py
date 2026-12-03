"""Tests of the repo index's Python harvest on the standard library's ast, chosen by the profile."""

import json
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

TESTS = Path(__file__).resolve().parent
if str(TESTS.parent) not in sys.path:
    sys.path.insert(0, str(TESTS.parent))

import index_python  # noqa: E402
import indexer  # noqa: E402
import profiles  # noqa: E402

MODULE = '''"""Settings and shapes.

Second paragraph."""
from enum import Enum
from typing import TypeAlias

LIMIT = 64
NEG = -1.5
NAME: str = "toy"
PAIR = ("a", "b")
LONG = "''' + "x" * 90 + '''"
COMPUTED = LIMIT * 2
lower = 3
_HIDDEN = 4
Path_ = str
Rows: TypeAlias = list[tuple[int, str]]


class Shape(Base, metaclass=Meta):
    """A shape on the grid.

    More detail."""
    width: int
    label: str = "s"

    def __init__(self, width: int):
        self.width = width

    def area(self, scale=2) -> int:
        return self.width * scale

    def _cache(self):
        pass


class Color(Enum):
    RED = 1
    BLUE = auto()
'''


def types_by_name(text):
    types, constants, sites = index_python.harvest(text, "pkg/mod.py")
    return {t["name"]: t for t in types}, {c["name"]: c["value"] for c in constants}, sites


class PythonHarvestTests(unittest.TestCase):
    def test_classes_enums_aliases_and_constants_at_the_top_level(self):
        types, constants, sites = types_by_name(MODULE)
        self.assertEqual(constants, {"LIMIT": "64", "NEG": "-1.5", "NAME": '"toy"',
                                     "PAIR": '("a", "b")'})
        self.assertEqual(sites, [])
        self.assertEqual(set(types), {"Shape", "Color", "Rows"})
        shape = types["Shape"]
        self.assertEqual(shape["decl"],
                         "class Shape(Base, metaclass=Meta): width: int; label: str; "
                         "def __init__(self, width: int); def area(self, scale=2) -> int")
        self.assertEqual((shape["kind"], shape["members"], shape["doc"]),
                         ("class", ["width", "label"], "A shape on the grid."))
        color = types["Color"]
        self.assertEqual((color["kind"], color["values"], color["decl"]),
                         ("enum", {"RED": "1", "BLUE": None},
                          "class Color(Enum): RED = 1; BLUE"))
        self.assertEqual((types["Rows"]["kind"], types["Rows"]["decl"]),
                         ("alias", "Rows: TypeAlias = list[tuple[int, str]]"))
        self.assertEqual(index_python.module_purpose(MODULE), "Settings and shapes.")

    @unittest.skipUnless(sys.version_info >= (3, 12), "type statements need Python 3.12")
    def test_a_type_statement_is_an_alias(self):
        types, _, _ = types_by_name("type Grid = dict[int, list[int]]\n")
        self.assertEqual(types["Grid"]["decl"], "type Grid = dict[int, list[int]]")

    def test_a_module_that_does_not_parse_has_no_harvest(self):
        self.assertIsNone(index_python.harvest("def broken(:\n", "x.py"))
        self.assertIsNone(index_python.module_purpose("def broken(:\n"))


def python_profile(tmp: Path) -> profiles.Profile:
    """The toy's profile with a Python index."""
    folder = tmp / "pyprofile"
    shutil.copytree(profiles.DEFAULT.parent / "toy", folder)
    spec = json.loads((folder / "profile.json").read_text(encoding="utf-8"))
    spec.update(index="python")
    (folder / "profile.json").write_text(json.dumps(spec), encoding="utf-8")
    return profiles.load(folder)


class PythonIndexTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.tmp = Path(self._tmp.name)

    @unittest.skipUnless(shutil.which("git"), "git not installed")
    def test_the_profile_picks_the_language_layers_and_files_git_keeps(self):
        repo = self.tmp / "repo"
        for rel, text in (("proj/lib/stats.py", '"""Pure math."""\nLIMIT = 3\n'),
                          ("proj/cli/main.py", "def main(:\n"),
                          ("proj/core/x.h", "#define GEN 1\n"),
                          ("proj/venv/lib/site.py", '"""Installed."""\n'),
                          (".gitignore", "venv/\n")):
            (repo / rel).parent.mkdir(parents=True, exist_ok=True)
            (repo / rel).write_text(text, encoding="utf-8")
        subprocess.run(["git", "init", "-q", str(repo)], check=True)
        git = ["git", "-C", str(repo), "-c", "user.name=t", "-c", "user.email=t@t"]
        subprocess.run(git + ["add", "proj/lib"], check=True)
        subprocess.run(git + ["commit", "-q", "-m", "c"], check=True)
        blob = subprocess.run(git + ["rev-parse", "HEAD:proj/lib/stats.py"], capture_output=True,
                              text=True, check=True).stdout.strip()
        idx = indexer.build_index(str(repo / "proj"), use_llm=False,
                                  profile=python_profile(self.tmp))
        self.assertEqual([(f["path"], f["layer"], f["purpose"]) for f in idx["files"]],
                         [("cli/main.py", "cli", ""), ("lib/stats.py", "lib", "Pure math.")])
        self.assertEqual((idx["language"], idx["parse_errors"]), ("python", ["cli/main.py"]))
        self.assertEqual(idx["constants"], [{"name": "LIMIT", "value": "3", "kind": "const",
                                             "file": "lib/stats.py"}])
        self.assertEqual(idx["files"][1]["blob"], blob)

    def test_a_profile_without_an_index_builds_none(self):
        toy = profiles.load(profiles.DEFAULT.parent / "toy")
        with self.assertRaisesRegex(ValueError, "uses no repo index"):
            indexer.build_index(str(self.tmp), use_llm=False, profile=toy)

    def test_every_profile_language_has_a_harvest(self):
        self.assertEqual(set(indexer.LANGUAGES), set(profiles.INDEX_LANGUAGES))

    def test_index_must_name_a_known_language(self):
        for value in (True, "rust"):
            folder = self.tmp / f"bad-{value}"
            shutil.copytree(profiles.DEFAULT.parent / "toy", folder)
            spec = json.loads((folder / "profile.json").read_text(encoding="utf-8"))
            spec.update(index=value)
            (folder / "profile.json").write_text(json.dumps(spec), encoding="utf-8")
            with self.subTest(value), self.assertRaisesRegex(profiles.ProfileError,
                                                             "index must be false or one of"):
                profiles.load(folder)


if __name__ == "__main__":
    unittest.main()
