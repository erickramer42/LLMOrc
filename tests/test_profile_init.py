"""Tests of profile-init (ADR-0051): a drafted profile, its index and projects.json entry, or nothing."""

import clean_env  # noqa: F401  # isort: skip
import contextlib
import io
import json
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

TESTS = Path(__file__).resolve().parent
if str(TESTS.parent) not in sys.path:
    sys.path.insert(0, str(TESTS.parent))

from llmorch import indexer, profiles  # noqa: E402
from tasks import profile_init  # noqa: E402
from tasks.__main__ import main  # noqa: E402
from tasks.projects import load_project  # noqa: E402

TOY = TESTS.parent / "examples" / "toy"
TOY_PROFILE = TESTS.parent / "profiles" / "toy"


def tree(root: Path) -> dict:
    return {p.relative_to(root).as_posix(): p.read_bytes()
            for p in sorted(root.rglob("*")) if p.is_file()}


class ProfileInitTests(unittest.TestCase):

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.tmp = Path(tmp.name)
        self.profiles = self.tmp / "profiles"
        self.profiles.mkdir()
        self.projects = self.tmp / "projects.json"

    def cli(self, *argv: str) -> int:
        env = {"LLMORCH_PROJECTS_FILE": str(self.projects)}
        with mock.patch.dict(os.environ, env), \
                mock.patch.object(profile_init, "PROFILES_DIR", self.profiles), \
                contextlib.redirect_stdout(io.StringIO()):
            return main(["profile-init", *argv])

    def test_the_toy_draft_has_the_hand_written_layers_index_and_entry(self):
        self.assertEqual(self.cli(str(TOY), "--name", "probe"), 0)
        folder = self.profiles / "probe"
        spec = json.loads((folder / "profile.json").read_text(encoding="utf-8"))
        toy = json.loads((TOY_PROFILE / "profile.json").read_text(encoding="utf-8"))
        self.assertEqual(sorted((x["layer"], x["patterns"]) for x in spec["layers"]),
                         sorted((x["layer"], x["patterns"]) for x in toy["layers"]))
        index = json.loads((folder / "repo_context.json").read_text(encoding="utf-8"))
        hand = json.loads((TOY_PROFILE / "repo_context.json").read_text(encoding="utf-8"))
        self.assertEqual([(f["path"], f["layer"]) for f in index["files"]],
                         [(f["path"], f["layer"]) for f in hand["files"]])
        project = load_project("probe", self.projects)
        self.assertEqual((project.root, project.profile), (TOY.resolve(), folder.resolve()))
        taxonomy = (TOY_PROFILE / "reviewer.txt").read_text(encoding="utf-8")
        self.assertTrue((folder / "reviewer.txt").read_text(encoding="utf-8").endswith(
            taxonomy[taxonomy.index("OUTPUT TAXONOMY"):]))
        header = (folder / "transcript_header.txt").read_bytes()
        self.assertTrue(header.endswith(b"=\n") and not header.endswith(b"\n\n"))

    def test_a_draft_line_refuses_to_load_until_edited(self):
        self.assertEqual(self.cli(str(TOY), "--name", "probe"), 0)
        folder = self.profiles / "probe"
        with self.assertRaisesRegex(profiles.ProfileError, r"reviewer\.txt, engineer\.txt"):
            profiles.load(folder)
        self.assertEqual(profiles.load(folder, drafts=True).name, "probe")
        for name in ("reviewer.txt", "engineer.txt"):
            path = folder / name
            path.write_bytes(path.read_bytes().replace(b"[DRAFT: edit this line and "
                                                       b"delete this mark] ", b""))
        self.assertEqual(profiles.load(folder).index, "python")

    def test_a_taken_or_bad_name_exits_2_and_writes_nothing(self):
        (self.profiles / "taken").mkdir()
        self.projects.write_text(json.dumps({"projects": {"listed": {"root": "."}}}),
                                 encoding="utf-8")
        before = tree(self.tmp)
        for name in ("taken", "listed", "Bad name"):
            with self.subTest(name=name):
                self.assertEqual(self.cli(str(TOY), "--name", name), 2)
                self.assertEqual(tree(self.tmp), before)
        self.assertEqual(self.cli(str(self.tmp / "absent"), "--name", "fresh"), 2)
        self.assertEqual(tree(self.tmp), before)

    def test_a_failure_after_staging_writes_nothing(self):
        self.projects.write_text(json.dumps({"projects": {"other": {"root": "."}}}),
                                 encoding="utf-8")
        before = tree(self.tmp)
        for target, error in ((indexer, "build_index"), (profile_init, "_write_atomic")):
            with self.subTest(fails=error), \
                    mock.patch.object(target, error, side_effect=OSError("disk full")):
                self.assertEqual(self.cli(str(TOY), "--name", "probe"), 1)
                self.assertEqual(tree(self.tmp), before)
                self.assertEqual(list(self.profiles.iterdir()), [])

    def test_the_domain_line_is_the_readmes_first_prose_paragraph(self):
        cases = (
            ("README.md", "# Title\n\n[![ci](x.svg)](y)\n\nA tool that\nsorts files.\n\nMore.\n",
             "A tool that sorts files."),
            ("README.rst", "Title\n=====\n\n.. image:: x.svg\n\nParses logs.\n", "Parses logs."),
            ("NOTES.md", "Not a README.\n", None),
        )
        for file, text, paragraph in cases:
            with self.subTest(file=file):
                repo = self.tmp / file.replace(".", "_")
                repo.mkdir()
                (repo / file).write_text(text, encoding="utf-8")
                self.assertEqual(profile_init.readme_paragraph(repo), paragraph)


if __name__ == "__main__":
    unittest.main()
