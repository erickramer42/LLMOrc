"""Tests of project profiles (ADR-0016): Havne's model-facing text, pinned byte for byte."""

import hashlib
import sys
import tempfile
import unittest
from pathlib import Path

TESTS = Path(__file__).resolve().parent
for p in (TESTS.parent, TESTS):
    if str(p) not in sys.path:
        sys.path.insert(0, str(p))

import config  # noqa: E402
import file_metadata  # noqa: E402
import profiles  # noqa: E402
import reviewer_prompt  # noqa: E402


def sha(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()[:16]


class HavneBytesTests(unittest.TestCase):
    """What Havne's debates send, as shipped with v11.1; a move into a
    profile must leave every value here as it is."""

    def test_the_prompts_are_unchanged(self):
        self.assertEqual(reviewer_prompt.PROMPT_VERSION, "v11.1-critiques-feedback")
        self.assertEqual({name: sha(text) for name, text in (
            ("impl", config.REVIEWER_IMPL_PROMPT),
            ("header", config.REVIEWER_HEADER_PROMPT),
            ("engineer", reviewer_prompt.AUTO_ENGINEER_PROMPT))},
            {"impl": "73b036503202f7d2", "header": "e8bafe94b3925d6c",
             "engineer": "e33a6173c587ba59"})

    def test_the_layer_notes_are_unchanged(self):
        self.assertEqual({layer: sha(file_metadata.get_layer_constraints(layer))
                          for layer in ("core", "bridge", "app", "unknown", "other")},
                         {"core": "716d6ebdc7e64d63", "bridge": "2866097d92a0474a",
                          "app": "d7e11eae0b0db467", "unknown": "93eb6a7db7b10c45",
                          "other": "93eb6a7db7b10c45"})

    def test_each_path_gets_its_layer(self):
        for path, layer in (
                ("core/src/x.cpp", "core"), ("// core/src/x.cpp", "core"),
                ("Core\\Src\\X.cpp", "core"), ("app/core/x.cpp", "core"),
                ("+++ b/app/foo.cpp", "bridge"), ("src/bridge/y.cpp", "bridge"),
                ("app/qml/Main.qml", "app"), ("app/ui/x.cpp", "app"), ("x.qml", "app"),
                ("gui/w.cpp", "app"), ("hardcore/x.cpp", "unknown"),
                ("docs/x.md", "unknown"), ("", "unknown"), (None, "unknown")):
            with self.subTest(path):
                self.assertEqual(file_metadata.identify_layer(path), layer)


class LoaderTests(unittest.TestCase):

    def test_a_text_loses_exactly_one_final_newline_and_needs_it(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "t.txt"
            for raw, text in ((b"a\r\nb\n\n", "a\r\nb\n"), (b"x\n", "x"), (b"\n", "")):
                path.write_bytes(raw)
                self.assertEqual(profiles.read_text(path), text)
            path.write_bytes(b"no newline")
            with self.assertRaisesRegex(profiles.ProfileError, "must end with one newline"):
                profiles.read_text(path)

    def test_a_broken_profile_names_what_is_wrong(self):
        with tempfile.TemporaryDirectory() as tmp:
            folder = Path(tmp)
            with self.assertRaisesRegex(profiles.ProfileError, "cannot read"):
                profiles.load(folder)
            (folder / "profile.json").write_text('{"name": "x"}', encoding="utf-8")
            with self.assertRaisesRegex(profiles.ProfileError, "lacks 'texts'"):
                profiles.load(folder)


if __name__ == "__main__":
    unittest.main()
