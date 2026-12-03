"""Tests of project profiles (ADR-0016): Havne's model-facing text, pinned byte for byte."""

import hashlib
import sys
import unittest
from pathlib import Path

TESTS = Path(__file__).resolve().parent
for p in (TESTS.parent, TESTS):
    if str(p) not in sys.path:
        sys.path.insert(0, str(p))

import config  # noqa: E402
import file_metadata  # noqa: E402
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


if __name__ == "__main__":
    unittest.main()
